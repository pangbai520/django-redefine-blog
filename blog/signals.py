from uuid import uuid4

from django.db.models import Q
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.dispatch import receiver
from django.conf import settings
from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.utils import OperationalError, ProgrammingError
from django.utils import timezone

from .cache_utils import SITE_CONFIG_KEY
from .models import (
    ArticleModel,
    AudioTrack,
    Category,
    CommentImage,
    CommentEmoji,
    CommentEmojiPack,
    CommentBadge,
    CommentBadgeTranslation,
    CommentBadgeAssignment,
    Font,
    EditorImage,
    EditorImageRef,
    EmbedProvider,
    MenuLink,
    MenuLinkTranslation,
    PendingRegistration,
    SiteConfiguration,
    StandalonePage,
    StandalonePageTranslation,
    Tag,
    TrafficModel,
    UserProfile,
)
from .services.archive_media import restoring
from .services.images import clean_field
from .services.owner import OWNER_CACHE_KEY
from .services.traffic import TRAFFIC_CACHE_KEY

OWNER_BADGE_TRANSLATIONS = {
    "en": "Blogger",
    "es": "Bloguero",
    "fr": "Blogueur",
    "ja": "ブロガー",
    "zh-hans": "博主",
    "zh-hk": "部落客",
    "zh-tw": "部落客",
}


@receiver(pre_save, sender=ArticleModel)
@receiver(pre_save, sender=SiteConfiguration)
@receiver(pre_save, sender=AudioTrack)
@receiver(pre_save, sender=UserProfile)
def normalize_model_images(sender, instance, **kwargs):
    """Correct misleading suffixes and remove metadata before public storage."""
    fields = {
        ArticleModel: ("writer_avatar", "thumbnail", "cover", "banner"),
        SiteConfiguration: (
            "site_avatar",
            "site_logo",
            "site_favicon",
            "og_image",
            "light_image",
            "dark_image",
            "recommendation_placeholder",
        ),
        AudioTrack: ("cover_image",),
        UserProfile: ("avatar", "pending_avatar"),
    }[sender]
    profile_image = sender is UserProfile
    if profile_image:
        max_bytes = getattr(settings, "PROFILE_AVATAR_MAX_BYTES", 2 * 1024 * 1024)
        max_dimension = getattr(settings, "PROFILE_AVATAR_MAX_DIMENSION", 4096)
        max_pixels = getattr(settings, "PROFILE_AVATAR_MAX_PIXELS", 16_000_000)
    else:
        max_bytes = getattr(settings, "THEME_IMAGE_MAX_BYTES", 5 * 1024 * 1024)
        max_dimension = getattr(settings, "THEME_IMAGE_MAX_DIMENSION", 8192)
        max_pixels = getattr(settings, "THEME_IMAGE_MAX_PIXELS", 24_000_000)
    for name in fields:
        clean_field(
            getattr(instance, name),
            max_bytes=max_bytes,
            max_dimension=max_dimension,
            max_pixels=max_pixels,
        )


@receiver(pre_save, sender=UserProfile)
def remember_avatars(sender, instance, using, raw, update_fields, **kwargs):
    if raw or not instance.pk or (
        update_fields is not None and update_fields.isdisjoint({"avatar", "pending_avatar"})
    ):
        return
    instance._old_avatars = (
        sender.objects.using(using).filter(pk=instance.pk)
        .values_list("avatar", "pending_avatar").first()
    )


@receiver([post_save, post_delete], sender=UserProfile)
def remove_unused_avatars(sender, instance, signal, using, **kwargs):
    """A pending avatar can share the live file or become the live avatar."""
    if restoring.get() or kwargs.get("raw"):
        return
    old = instance.__dict__.pop("_old_avatars", None)
    if signal is post_save and not old:
        return
    current = {instance.avatar.name, instance.pending_avatar.name}
    unused = (current if signal is post_delete else set(old) - current) - {None, ""}
    if not unused:
        return
    storage = instance.avatar.storage

    def cleanup():
        profiles = sender.objects.using(using)
        for name in unused:
            if not profiles.filter(Q(avatar=name) | Q(pending_avatar=name)).exists():
                storage.delete(name)

    transaction.on_commit(cleanup, using=using)


@receiver(post_delete, sender=CommentImage)
def delete_image(sender, instance, **kwargs):
    """Remove storage objects after explicit, queryset, or cascade deletion."""
    if restoring.get():
        return
    if not instance.image or not instance.image.name:
        return
    storage = instance.image.storage
    name = instance.image.name
    from django.db import transaction

    def delete_if_unreferenced():
        if not CommentImage.objects.filter(image=name).exists():
            storage.delete(name)

    transaction.on_commit(delete_if_unreferenced)


@receiver(post_delete, sender=EditorImage)
def delete_editor_image(sender, instance, **kwargs):
    if restoring.get():
        return
    if not instance.image or not instance.image.name:
        return
    storage = instance.image.storage
    name = instance.image.name
    from django.db import transaction

    def delete_file():
        if not EditorImage.objects.filter(image=name).exists():
            storage.delete(name)

    transaction.on_commit(delete_file)


@receiver(pre_save, sender=ArticleModel)
@receiver(pre_save, sender=Category)
@receiver(pre_save, sender=Tag)
def restore_missing_slug(sender, instance, raw, **kwargs):
    # loaddata bypasses AutoSlugField. Old backups may contain empty slugs.
    if raw and not instance.slug:
        instance.slug = f"item-{uuid4().hex}"


@receiver(pre_save, sender=ArticleModel)
def remember_state(sender, instance, using, raw, **kwargs):
    if not raw and instance.pk:
        instance._previous_article = (
            sender.objects.using(using).select_for_update().filter(pk=instance.pk).first()
        )


@receiver(post_save, sender=ArticleModel)
def refresh_article_derivatives(sender, instance, using, raw, created, update_fields, **kwargs):
    if raw:
        return
    from .services.articles import article_saved

    previous = instance.__dict__.pop("_previous_article", None)
    article_saved(instance, previous, using, created, update_fields)


@receiver(post_delete, sender=ArticleModel)
def remove_article_derivatives(sender, instance, **kwargs):
    from .extension_signals import article_deleted
    from .cache_utils import invalidate_content_caches
    from .services.search import remove_article
    from .services.editor_images import drop_refs

    remove_article(instance.pk)
    drop_refs(EditorImageRef.ARTICLE, instance.pk)
    invalidate_content_caches()
    transaction.on_commit(invalidate_content_caches, using=kwargs["using"])
    article_deleted.send(sender=sender, instance=instance)


@receiver(m2m_changed, sender=ArticleModel.category.through)
@receiver(m2m_changed, sender=ArticleModel.tags.through)
def refresh_article_taxonomy(sender, instance, action, using, **kwargs):
    if action not in {"post_add", "post_remove", "post_clear"}:
        return
    from .cache_utils import invalidate_content_caches

    # Search documents contain no taxonomy fields. Reverse edits can also
    # deliver a Category or Tag instance here instead of an article.
    invalidate_content_caches()
    transaction.on_commit(invalidate_content_caches, using=using)


@receiver([post_save, post_delete], sender=Category)
@receiver([post_save, post_delete], sender=Tag)
def invalidate_taxonomy_content(sender, instance, **kwargs):
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()


@receiver([post_save, post_delete], sender=SiteConfiguration)
def invalidate_site_content(sender, instance, **kwargs):
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()


@receiver([post_save, post_delete], sender=EmbedProvider)
def invalidate_embed_providers(sender, instance, **kwargs):
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()


@receiver(post_save, sender=SiteConfiguration)
def create_pages(sender, instance, created, **kwargs):
    if not created or kwargs.get("raw"):
        return
    try:
        StandalonePage.objects.bulk_create(
            [
                StandalonePage(config=instance, page_type=page_type, **defaults)
                for page_type, defaults in StandalonePage.BUILTIN_DEFAULTS.items()
            ],
            ignore_conflicts=True,
        )
    except (OperationalError, ProgrammingError):
        # SiteConfiguration is created while migrations and test databases are
        # still bringing the page table online.
        pass


@receiver([post_save, post_delete], sender=StandalonePage)
@receiver([post_save, post_delete], sender=StandalonePageTranslation)
def invalidate_pages(sender, instance, **kwargs):
    from .cache_utils import invalidate_content_caches

    if isinstance(instance, StandalonePage):
        config_id = instance.config_id
    else:
        config_id = instance.page.config_id
    cache.delete(f"standalone-page-types:{config_id}")
    invalidate_content_caches()


@receiver(post_save, sender=StandalonePage)
@receiver(post_save, sender=StandalonePageTranslation)
def sync_page_images(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    from .services.editor_images import sync_refs

    target = (
        EditorImageRef.PAGE
        if isinstance(instance, StandalonePage)
        else EditorImageRef.TRANSLATION
    )
    sync_refs(target, instance.pk, instance.content)


@receiver(post_delete, sender=StandalonePage)
@receiver(post_delete, sender=StandalonePageTranslation)
def drop_page_images(sender, instance, **kwargs):
    from .services.editor_images import drop_refs

    target = (
        EditorImageRef.PAGE
        if isinstance(instance, StandalonePage)
        else EditorImageRef.TRANSLATION
    )
    drop_refs(target, instance.pk)


@receiver([post_save, post_delete], sender=MenuLink)
@receiver([post_save, post_delete], sender=Font)
def touch_site(sender, instance, **kwargs):
    SiteConfiguration.objects.filter(pk=instance.config_id).update(
        updated_at=timezone.now()
    )
    cache.delete(SITE_CONFIG_KEY)
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()


@receiver([post_save, post_delete], sender=CommentEmojiPack)
@receiver([post_save, post_delete], sender=CommentEmoji)
def touch_emoji(sender, instance, **kwargs):
    if isinstance(instance, CommentEmojiPack):
        config_id = instance.config_id
    else:
        config_id = (
            CommentEmojiPack.objects.filter(pk=instance.pack_id)
            .values_list("config_id", flat=True)
            .first()
        )
    if config_id:
        SiteConfiguration.objects.filter(pk=config_id).update(
            updated_at=timezone.now()
        )
    cache.delete(SITE_CONFIG_KEY)
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()


@receiver([post_save, post_delete], sender=MenuLinkTranslation)
def touch_menu(sender, instance, **kwargs):
    config_id = (
        MenuLink.objects.filter(pk=instance.menu_link_id)
        .values_list("config_id", flat=True)
        .first()
    )
    if config_id:
        SiteConfiguration.objects.filter(pk=config_id).update(updated_at=timezone.now())
        cache.delete(SITE_CONFIG_KEY)
        from .cache_utils import invalidate_content_caches

        invalidate_content_caches()


@receiver(post_save, sender=TrafficModel)
def clear_traffic_cache(sender, instance, **kwargs):
    # Invalidate immediately for callers in this transaction and again at commit.
    cache.delete(TRAFFIC_CACHE_KEY)
    transaction.on_commit(lambda: cache.delete(TRAFFIC_CACHE_KEY), using=kwargs["using"])


def grant_owner_badge(user, config=None):
    """Grant the active site's owner badge without coupling it to a username."""
    if not user.is_superuser:
        return
    config = config or SiteConfiguration.objects.filter(is_active=True).first()
    if not config:
        return
    badge = CommentBadge.objects.filter(
        config=config,
        is_owner_badge=True,
        enabled=True,
    ).first()
    if badge:
        CommentBadgeAssignment.objects.get_or_create(user=user, badge=badge)


def sync_owner_badges():
    """Backfill the owner badge for superusers created before this feature."""
    for user in get_user_model().objects.filter(is_superuser=True).iterator():
        grant_owner_badge(user)


@receiver(post_save, sender=get_user_model())
def sync_user(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    # Saving an existing inactive account is an administrative suspension (or
    # another explicit account update), not a new registration. Revoke any
    # outstanding public activation grant, including for an unverified user.
    if not kwargs.get("created") and not instance.is_active:
        PendingRegistration.objects.filter(user=instance).delete()
    if instance.is_active:
        try:
            UserProfile.objects.get_or_create(user=instance)
        except (OperationalError, ProgrammingError):
            # auth users can be saved while the profile migration is still running
            pass
    grant_owner_badge(instance)
    if instance.is_superuser:
        from .cache_utils import invalidate_content_caches

        invalidate_content_caches()


@receiver([post_save, post_delete], sender=get_user_model())
@receiver([post_save, post_delete], sender=UserProfile)
def invalidate_owner(sender, instance, **kwargs):
    from .cache_utils import bump_cache_version

    fields = kwargs.get("update_fields")
    relevant = (
        {"display_name", "avatar", "user", "user_id"}
        if sender is UserProfile
        else {"is_active", "is_superuser", "date_joined"}
    )
    if fields is not None and relevant.isdisjoint(fields):
        return

    def clear_owner():
        cache.delete(OWNER_CACHE_KEY)
        bump_cache_version("content")

    if sender is UserProfile and not kwargs.get("raw"):
        bump_cache_version("content")
    transaction.on_commit(clear_owner, using=kwargs["using"])


@receiver(post_save, sender=CommentBadge)
def sync_badge(sender, instance, **kwargs):
    if kwargs.get("raw"):
        return
    ensure_badge(instance)


def ensure_badge(instance):
    if not instance.is_owner_badge or not instance.enabled:
        return
    CommentBadgeTranslation.objects.bulk_create(
        [
            CommentBadgeTranslation(
                badge=instance, language_code=language_code, name=name
            )
            for language_code, name in OWNER_BADGE_TRANSLATIONS.items()
        ],
        ignore_conflicts=True,
    )
    for user in get_user_model().objects.filter(is_superuser=True).iterator():
        grant_owner_badge(user, config=instance.config)


@receiver([post_save, post_delete], sender=CommentBadgeTranslation)
def invalidate_badges(sender, instance, **kwargs):
    from .cache_utils import invalidate_content_caches

    invalidate_content_caches()
