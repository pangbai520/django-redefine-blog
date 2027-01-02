from django import forms
from django.conf import settings
from django.contrib import admin
from django.contrib.admin.widgets import AdminSplitDateTime
from django.db import models, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _, ngettext

from blog.models import (
    ArticleModel,
    ArticleReactionVote,
    AudioTrack,
    Bookmark,
    BookmarkCategory,
    Category,
    Essay,
    EditorImage,
    EditorImageFolder,
    FriendCategory,
    FriendLink,
    MasonryImage,
    SiteConfiguration,
    Tag,
    TrafficModel,
)
from blog.services.articles import set_publication
from blog.services.editor_images import image_used, reference_flag
from blog.services.geo import get_ip_location

from .article_drafts import ArticleDraftAdminMixin
from .forms import SafeImageUploadAdminMixin
from .workspace import ArticleWorkspaceMixin, edit_stamp


class OptionalColorWidget(forms.HiddenInput):
    template_name = "admin/widgets/optional-color.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        colour = str(value or "").strip()
        context["widget"].update(
            {
                "picker_value": colour
                if len(colour) == 7 and colour.startswith("#")
                else "#b7daff",
                "picker_label": _("Player theme colour"),
                "clear_label": _("Use default colour"),
            }
        )
        return context


class AudioTrackForm(forms.ModelForm):
    class Meta:
        model = AudioTrack
        fields = "__all__"
        widgets = {"theme": OptionalColorWidget()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        max_bytes = getattr(settings, "AUDIO_UPLOAD_MAX_BYTES", 100 * 1024 * 1024)
        size_mb = max_bytes // (1024 * 1024)
        audio = self.fields["audio_file"]
        audio.label = _("Audio file")
        audio.help_text = _(
            "Upload an MP3, FLAC, M4A, AAC, OGG, OPUS or WAV file up to "
            "%(size)s MB."
        ) % {"size": size_mb}
        audio.widget.attrs.update(
            {
                "data-max-bytes": str(max_bytes),
                "data-size-error": _(
                    "The selected audio file exceeds the %(size)s MB upload limit."
                )
                % {"size": size_mb},
            }
        )
        theme = self.fields["theme"]
        theme.label = _("Player theme colour")
        theme.help_text = _("Leave unset to use the player default colour.")
        theme.widget.attrs["data-player-colour"] = "true"


class ArticleAdminForm(forms.ModelForm):
    updated_at = forms.SplitDateTimeField(
        label=ArticleModel._meta.get_field("updated_at").verbose_name,
        required=False,
        widget=AdminSplitDateTime(),
    )
    updated_at_auto_value = forms.DateTimeField(
        required=False,
        widget=forms.HiddenInput(),
    )

    class Meta:
        model = ArticleModel
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.editor_state = self.instance.publication_state() if self.instance.pk else "draft"
        if "created_at" in self.fields:
            self.fields["created_at"].label = _("Publication date")
        if "expires_at" in self.fields:
            self.fields["expires_at"].label = _("Outdated content reminder")
        if not self.is_bound:
            automatic = timezone.localtime(timezone.now()).replace(microsecond=0)
            self.initial["updated_at"] = automatic
            self.initial["updated_at_auto_value"] = automatic

    def clean(self):
        cleaned_data = super().clean()
        if self.instance.pk and getattr(self, "check_version", False):
            # Django wraps the change form POST in an atomic transaction.
            current = ArticleModel.objects.select_for_update().get(pk=self.instance.pk)
            if self.data.get("_edit_stamp") != edit_stamp(current):
                self.conflict = True
                raise forms.ValidationError(_(
                    "This article changed elsewhere. Your edits are still here. Open the latest version before saving."
                ))
        action = self.data.get("_save") or self.data.get("_continue")
        if action in {"publish", "withdraw", "draft"}:
            cleaned_data["is_published"] = action == "publish"
        updated_at = cleaned_data.get("updated_at")
        automatic = cleaned_data.get("updated_at_auto_value")
        if updated_at is None:
            cleaned_data["updated_at"] = self.instance.updated_at or timezone.now()
            self.updated_at_overridden = False
        else:
            self.updated_at_overridden = automatic is None or updated_at != automatic
        return cleaned_data


PUBLICATION_LABELS = {
    "published": _("Published"),
    "scheduled": _("Scheduled"),
    "draft": _("Draft"),
}


class PublicationFilter(admin.SimpleListFilter):
    title = _("Publication status")
    parameter_name = "publication"

    def lookups(self, request, model_admin):
        return tuple(PUBLICATION_LABELS.items())

    def queryset(self, request, queryset):
        if self.value() in PUBLICATION_LABELS:
            return queryset.in_state(self.value())
        return queryset


@admin.register(ArticleModel)
class ArticleAdmin(ArticleDraftAdminMixin, ArticleWorkspaceMixin, SafeImageUploadAdminMixin, admin.ModelAdmin):
    form = ArticleAdminForm
    change_form_template = "admin/blog/articlemodel/draft_change_form.html"
    change_list_template = "admin/blog/articlemodel/draft_change_list.html"
    list_display = (
        "title",
        "publication_state",
        "writer",
        "created_at",
        "updated_at",
        "sticky",
        "word_counter",
        "reading_time",
        "view_count",
        "show_comment",
        "show_reaction",
    )
    list_filter = (PublicationFilter, "created_at", "category", "tags")
    search_fields = ("title", "slug", "writer", "excerpt", "content")
    autocomplete_fields = ("category", "tags")
    readonly_fields = (
        "slug",
        "word_counter",
        "reading_time",
        "view_count",
    )
    date_hierarchy = "created_at"
    ordering = ("-sticky", "-created_at")
    list_per_page = 40
    save_on_top = True
    actions = (
        "publish_articles",
        "unpublish_articles",
        "enable_comments",
        "disable_comments",
        "enable_reactions",
        "disable_reactions",
    )

    def changelist_view(self, request, extra_context=None):
        context = {"can_open_drafts": self.has_add_permission(request) or self.has_change_permission(request)}
        context.update(extra_context or {})
        return super().changelist_view(request, extra_context=context)

    def get_urls(self):
        return [
            path("drafts/", self.admin_site.admin_view(self.drafts_view), name="blog_articlemodel_drafts"),
        ] + super().get_urls()

    def save_model(self, request, obj, form, change):
        overridden = getattr(form, "updated_at_overridden", None)
        if overridden is None:
            overridden = "updated_at" in form.changed_data
        if change and not overridden:
            obj.updated_at = timezone.now()
        super().save_model(request, obj, form, change)

    def response_add(self, request, obj, **kwargs):
        self.clear_draft(request, None)
        return super().response_add(request, obj, **kwargs)

    def response_change(self, request, obj):
        self.clear_draft(request, obj)
        return super().response_change(request, obj)

    object_history_template = "admin/blog/articlemodel/versions.html"

    def history_view(self, request, object_id, extra_context=None):
        article = self.get_object(request, object_id)
        context = dict(extra_context or {})
        if article and self.has_change_permission(request, article):
            context["revisions"] = article.revisions.only("title", "saved_at")[:10]
        return super().history_view(request, object_id, extra_context=context)

    def render_change_form(self, request, context, add=False, change=False, form_url="", obj=None):
        if change and obj is not None:
            # Keep the original stamp on validation errors, including conflicts.
            context["edit_stamp"] = (
                request.POST.get("_edit_stamp", "") if request.method == "POST" else edit_stamp(obj)
            )
        state = context["adminform"].form.editor_state
        context.update(
            previous_autosaves=self.submitted_drafts(request, "_article_draft"),
            editor_state=state,
            editor_status=PUBLICATION_LABELS[state],
            editor_enabled=self.has_add_permission(request) if add else self.has_change_permission(request, obj),
        )
        key = request.GET.get("revision")
        if request.method == "GET" and change and key and self.has_change_permission(request, obj):
            if not key.isascii() or not key.isdecimal() or len(key) > 18:
                raise Http404
            revision = get_object_or_404(obj.revisions, pk=int(key))
            context["adminform"].form.initial.update(
                title=revision.title, excerpt=revision.excerpt, content=revision.content,
            )
            self.message_user(request, _("Previous version loaded. Review it before saving."))
        return super().render_change_form(request, context, add, change, form_url, obj)

    @admin.display(description=_("Publication status"))
    def publication_state(self, obj):
        state = obj.publication_state()
        css_class = "admin-status admin-status-active" if state == "published" else "admin-status"
        return format_html(
            '<span class="{}" data-state="{}">{}</span>', css_class, state, PUBLICATION_LABELS[state],
        )

    @admin.action(permissions=["change"], description=_("Publish selected articles"))
    def publish_articles(self, request, queryset):
        changed = set_publication(queryset, True)
        scheduled = sum(post.publication_state() == "scheduled" for post in changed)
        if scheduled:
            self.message_user(request, _("Scheduled") + f" · {scheduled}")
        updated = len(changed) - scheduled
        if not updated and scheduled:
            return
        self.message_user(
            request,
            ngettext(
                "Published %(count)d article.",
                "Published %(count)d articles.",
                updated,
            )
            % {"count": updated},
        )

    @admin.action(permissions=["change"], description=_("Move selected articles to drafts"))
    def unpublish_articles(self, request, queryset):
        updated = len(set_publication(queryset, False))
        self.message_user(
            request,
            ngettext(
                "Moved %(count)d article to drafts.",
                "Moved %(count)d articles to drafts.",
                updated,
            )
            % {"count": updated},
        )

    @admin.action(permissions=["change"], description=_("Enable comments on selected articles"))
    def enable_comments(self, request, queryset):
        updated = queryset.update(show_comment=True)
        self.message_user(
            request,
            ngettext(
                "Enabled comments on %(count)d article.",
                "Enabled comments on %(count)d articles.",
                updated,
            )
            % {"count": updated},
        )

    @admin.action(permissions=["change"], description=_("Disable comments on selected articles"))
    def disable_comments(self, request, queryset):
        updated = queryset.update(show_comment=False)
        self.message_user(
            request,
            ngettext(
                "Disabled comments on %(count)d article.",
                "Disabled comments on %(count)d articles.",
                updated,
            )
            % {"count": updated},
        )

    @admin.action(permissions=["change"], description=_("Enable ratings on selected articles"))
    def enable_reactions(self, request, queryset):
        queryset.update(show_reaction=True)
        self.message_user(request, _("Enabled"))

    @admin.action(permissions=["change"], description=_("Disable ratings on selected articles"))
    def disable_reactions(self, request, queryset):
        queryset.update(show_reaction=False)
        self.message_user(request, _("Disabled"))


@admin.register(EditorImage)
class EditorImageAdmin(admin.ModelAdmin):
    list_display = (
        "preview",
        "original_name",
        "uploader",
        "folder",
        "dimensions",
        "file_size",
        "usage_count",
        "created_at",
        "delete_button",
    )
    search_fields = ("original_name", "digest", "uploader__username")
    list_filter = ("folder", "created_at")
    list_editable = ("folder",)
    readonly_fields = (
        "preview",
        "digest",
        "original_name",
        "uploader",
        "size",
        "width",
        "height",
        "usage_count",
        "created_at",
    )
    fields = (
        "preview",
        "digest",
        "original_name",
        "uploader",
        "folder",
        "size",
        "width",
        "height",
        "usage_count",
        "created_at",
    )
    ordering = ("-created_at",)
    list_per_page = 48
    actions = None

    def get_list_display(self, request):
        if not super().has_delete_permission(request):
            return tuple(field for field in self.list_display if field != "delete_button")
        return self.list_display

    def get_queryset(self, request):
        return super().get_queryset(request).select_related(
            "uploader", "folder"
        ).annotate(
            admin_referenced=reference_flag(),
            admin_ref_count=models.Count("refs", distinct=True),
            admin_lease_count=models.Count("leases", distinct=True),
        )

    @admin.display(description=_("preview"))
    def preview(self, obj):
        if not obj or not obj.image:
            return "—"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener" title="{}">'
            '<img src="{}" alt="" style="width:72px;height:54px;object-fit:cover;'
            'border-radius:6px"></a>',
            obj.image.url,
            _("Preview"),
            obj.image.url,
        )

    @admin.display(description=_("dimensions"))
    def dimensions(self, obj):
        return f"{obj.width} × {obj.height}" if obj.width and obj.height else "—"

    @admin.display(description=_("file size"))
    def file_size(self, obj):
        if not obj.size:
            return "—"
        return f"{obj.size / 1024:.1f} KB"

    @admin.display(description=_("references"), ordering="admin_ref_count")
    def usage_count(self, obj):
        if not obj.admin_ref_count and obj.admin_referenced:
            return _("In use")
        return obj.admin_ref_count

    @admin.display(description=_("Delete"))
    def delete_button(self, obj):
        if obj.admin_ref_count or obj.admin_referenced or obj.admin_lease_count:
            return _("In use")
        return format_html(
            '<a class="button deletelink" href="{}">{}</a>',
            reverse("admin:blog_editorimage_delete", args=(obj.pk,)),
            _("Delete"),
        )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        if obj is None:
            return False
        return super().has_delete_permission(request, obj) and not image_used(obj)

    def delete_model(self, request, obj):
        from django.core.exceptions import PermissionDenied

        with transaction.atomic():
            locked = EditorImage.objects.select_for_update().get(pk=obj.pk)
            if not self.has_delete_permission(request, locked):
                raise PermissionDenied
            super().delete_model(request, locked)


@admin.register(EditorImageFolder)
class EditorImageFolderAdmin(admin.ModelAdmin):
    list_display = ("name", "image_count", "created_by", "created_at")
    search_fields = ("name",)
    readonly_fields = ("created_by", "created_at")
    ordering = ("name",)

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("created_by").annotate(
            admin_image_count=models.Count("images")
        )

    @admin.display(description=_("images"), ordering="admin_image_count")
    def image_count(self, obj):
        return obj.admin_image_count

    def save_model(self, request, obj, form, change):
        if not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(ArticleReactionVote)
class ArticleReactionVoteAdmin(admin.ModelAdmin):
    change_list_template = "admin/blog/articlereactionvote/change_list.html"
    list_display = (
        "article",
        "reaction_preview",
        "viewer",
        "source",
        "updated_at",
    )
    list_filter = ("reaction", "updated_at")
    search_fields = (
        "article__title",
        "user__username",
        "ip_address",
        "visitor",
        "user_agent",
    )
    readonly_fields = (
        "article",
        "reaction",
        "user",
        "ip_address",
        "user_agent",
        "visitor",
        "updated_at",
    )
    ordering = ("-updated_at",)
    date_hierarchy = "updated_at"
    list_select_related = ("article", "user")

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context)
        context = getattr(response, "context_data", None)
        if not context or "cl" not in context or context["cl"].is_popup:
            return response

        # Count the entire filtered result, independently of the detail page.
        votes = (
            context["cl"].queryset.values("article_id", "article__title", "reaction")
            .annotate(count=models.Count("pk", distinct=True))
            .order_by("article__title", "article_id", "reaction")
        )
        options = SiteConfiguration.get_config().article_reaction_options
        rows = {}
        for vote in votes:
            row = rows.setdefault(vote["article_id"], {
                "title": vote["article__title"], "ratings": [], "total": 0,
            })
            index = vote["reaction"]
            option = options[index] if index < len(options) else {}
            row["ratings"].append({
                "name": option.get("name") or f"#{index + 1}",
                "image": option.get("image_url"),
                "count": vote["count"],
            })
            row["total"] += vote["count"]
        context["rating_summaries"] = list(rows.values())
        return response


    @admin.display(description=_("Rating"), ordering="reaction")
    def reaction_preview(self, obj):
        options = SiteConfiguration.get_config().article_reaction_options
        if obj.reaction >= len(options):
            return f"#{obj.reaction + 1}"
        option = options[obj.reaction]
        return format_html(
            '<span class="admin-reaction-preview"><img src="{}" alt="" referrerpolicy="no-referrer" loading="lazy"> {}</span>',
            option["image_url"],
            option["name"] or f"#{obj.reaction + 1}",
        )

    @admin.display(description=_("Visitor"), ordering="user__username")
    def viewer(self, obj):
        if obj.user_id:
            return obj.user.get_username()
        return _("Anonymous browser %(identifier)s") % {
            "identifier": obj.visitor[:10]
        }

    @admin.display(description=_("IP address / location"), ordering="ip_address")
    def source(self, obj):
        if not obj.ip_address:
            return "-"
        location = get_ip_location(obj.ip_address)
        if location:
            return f"{location} ({obj.ip_address})"
        return obj.ip_address

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(AudioTrack)
class AudioTrackAdmin(SafeImageUploadAdminMixin, admin.ModelAdmin):
    form = AudioTrackForm
    list_display = ("name", "artist", "enabled", "order")
    list_filter = ("enabled",)
    search_fields = ("name", "artist")
    ordering = ("order", "id")

    class Media:
        css = {"all": ("css/admin/audio-track.css",)}
        js = ("js/admin/audio-track.js",)


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "parent")
    search_fields = ("name", "slug")
    autocomplete_fields = ("parent",)


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("name", "slug")
    search_fields = ("name", "slug")
    ordering = ("name",)


@admin.register(BookmarkCategory)
class BookmarkCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "config", "order")
    list_filter = ("config",)
    ordering = ("config", "order")
    search_fields = ("name", "icon", "config__config_name")
    list_select_related = ("config",)


@admin.register(Bookmark)
class BookmarkAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "order")
    list_filter = ("category__config", "category")
    ordering = ("category", "order")
    search_fields = ("name", "link", "description", "category__name")
    list_select_related = ("category",)


@admin.register(Essay)
class EssayAdmin(admin.ModelAdmin):
    list_display = ("created_at", "config", "published")
    list_filter = ("config", "published")
    ordering = ("-created_at",)
    search_fields = ("content", "config__config_name")
    date_hierarchy = "created_at"
    list_select_related = ("config",)


@admin.register(MasonryImage)
class MasonryImageAdmin(admin.ModelAdmin):
    list_display = ("title", "config", "order")
    list_filter = ("config",)
    ordering = ("config", "order")
    search_fields = ("title", "description", "image", "config__config_name")
    list_select_related = ("config",)


class FriendLinkInline(admin.TabularInline):
    model = FriendLink
    extra = 1
    fields = ("name", "link", "avatar", "thumbnail", "description", "order")


@admin.register(FriendCategory)
class FriendCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "has_thumbnail", "order")
    ordering = ("order", "id")
    inlines = (FriendLinkInline,)
    search_fields = ("name",)


@admin.register(FriendLink)
class FriendLinkAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "order")
    list_filter = ("category",)
    search_fields = ("name", "description")
    ordering = ("category", "order", "id")
    list_select_related = ("category",)


@admin.register(TrafficModel)
class TrafficAdmin(admin.ModelAdmin):
    list_display = ("path", "ip", "user_agent", "created_at")
    list_filter = ("created_at",)
    search_fields = ("path", "ip", "user_agent")
    date_hierarchy = "created_at"
    ordering = ("-created_at",)
    readonly_fields = ("path", "ip", "user_agent", "created_at")
    list_per_page = 100

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
