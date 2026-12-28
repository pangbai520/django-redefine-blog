"""Publication transitions, shared by the admin and ordinary model saves."""
from copy import copy
import logging
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.utils import timezone

from blog.cache_utils import invalidate_content_caches
from blog.extension_signals import article_published, article_unpublished
from blog.models import ArticleModel, ArticleRevision, EditorImageRef
from .editor_images import sync_refs
from .search import index_article


logger = logging.getLogger(__name__)
feedback = ContextVar("publication_feedback", default=None)


@contextmanager
def publication_feedback(warn):
    token = feedback.set(warn)
    try:
        yield
    finally:
        feedback.reset(token)


def set_publication(queryset, published):
    """Lock the filtered selection before changing any of its filter fields."""
    db = queryset.db
    with transaction.atomic(using=db):
        articles = list(
            ArticleModel.objects.using(db).select_for_update()
            .filter(pk__in=queryset.values("pk"))
            .exclude(is_published=published)
            .order_by("pk")
        )
        for article in articles:
            article.is_published = published
            article.save(using=db, update_fields=["is_published"])
    return articles


def snapshot(previous, article, using, *, leaving_public):
    fields = ("title", "excerpt", "content")
    text = tuple(getattr(previous, name) for name in fields)
    if not leaving_public and text == tuple(getattr(article, name) for name in fields):
        return
    versions = ArticleRevision.objects.using(using).filter(article=article)
    if versions.order_by("-pk").values_list(*fields).first() == text:
        return
    versions.create(
        article=article, title=previous.title,
        excerpt=previous.excerpt, content=previous.content,
    )
    obsolete = list(versions.order_by("-pk").values_list("pk", flat=True)[10:])
    if obsolete:
        versions.filter(pk__in=obsolete).delete()


def notify(article, visible, using, created=False):
    # A caller may edit the same object again before its transaction commits.
    event = article_published if visible else article_unpublished
    kwargs = {"created": created} if visible else {}
    instance = copy(article)
    warn = feedback.get()

    def deliver():
        results = event.send_robust(sender=ArticleModel, instance=instance, **kwargs)
        if any(isinstance(result, Exception) for _, result in results):
            logger.warning("Publication notification failed for article %s (visible=%s)", instance.pk, visible)
            if warn:
                warn()

    transaction.on_commit(deliver, using=using, robust=True)


def article_saved(instance, previous, using, created, update_fields):
    article = instance
    if update_fields:
        # Other in-memory edits may not have been included in this partial save.
        article = ArticleModel.objects.using(using).get(pk=instance.pk)
    now = timezone.now()
    was_visible = previous is not None and previous.publication_state(now) == "published"
    state = article.publication_state(now)
    pending = state == "scheduled"
    if article.publication_pending != pending:
        ArticleModel.objects.using(using).filter(pk=article.pk).update(publication_pending=pending)
    instance.publication_pending = article.publication_pending = pending
    if was_visible:
        snapshot(previous, article, using, leaving_public=state != "published")

    index_article(article)
    sync_refs(EditorImageRef.ARTICLE, article.pk, article.content)
    invalidate_content_caches()
    transaction.on_commit(invalidate_content_caches, using=using)

    # Scheduling does not publish. A due notice can also be consumed by an edit.
    if state == "published" and (not was_visible or previous.publication_pending):
        notify(article, True, using, created)
    elif was_visible and state != "published":
        notify(article, False, using)


def dispatch_due():
    """Claim notices once. Public visibility never depends on this command."""
    due = ArticleModel.objects.filter(
        publication_pending=True, is_published=True, created_at__lte=timezone.now()
    )
    ids = list(due.order_by("created_at", "pk").values_list("pk", flat=True))
    count = 0
    for pk in ids:
        with transaction.atomic():
            if not due.filter(pk=pk).update(publication_pending=False):
                continue
            article = ArticleModel.objects.get(pk=pk)
            transaction.on_commit(invalidate_content_caches)
            notify(article, True, article._state.db)
            count += 1
    return count
