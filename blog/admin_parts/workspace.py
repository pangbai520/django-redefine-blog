"""Article editing and a non-persistent preview using the public post template."""
import hashlib
import json
from base64 import b64encode
from copy import copy
from types import SimpleNamespace

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from blog.models import ArticleModel, SiteConfiguration
from blog.services.articles import publication_feedback
from blog.services.images import ImageUploadError, clean_image
from blog.utils.word_counter import reading_time_counter, word_counter


def edit_stamp(article):
    """Compare editable state, including relationships but excluding view counters."""
    state = {field.name: field.value_to_string(article)
             for field in article._meta.concrete_fields if field.editable}
    for field in article._meta.many_to_many:
        state[field.name] = list(getattr(article, field.name).order_by("pk").values_list("pk", flat=True))
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def preview_image(field):
    if not field or field._committed:
        return field
    image = clean_image(
        field.file,
        max_bytes=getattr(settings, "THEME_IMAGE_MAX_BYTES", 5 * 1024 * 1024),
        max_dimension=getattr(settings, "THEME_IMAGE_MAX_DIMENSION", 8192),
        max_pixels=getattr(settings, "THEME_IMAGE_MAX_PIXELS", 24_000_000),
    )
    mime = "jpeg" if image.extension == "jpg" else image.extension
    data = b64encode(image.file.read()).decode("ascii")
    return SimpleNamespace(url=f"data:image/{mime};base64,{data}")


class PreviewPost:
    """Use bound form choices even when the article has no database ID yet."""
    show_comment = False
    show_reaction = False

    def __init__(self, form, site):
        self.post = form.instance
        self.post._preview = True
        self.category = form.cleaned_data["category"]
        self.tags = form.cleaned_data["tags"]
        self.detail_meta = {
            "categories": ArticleModel._categories_meta(self, site, limited=False),
            "tags": ArticleModel._tags_meta(self, site, limited=False),
        }
        self.word_counter = word_counter(self.post.content)
        self.reading_time = reading_time_counter(self.post.content)
        self.writer_avatar = preview_image(self.post.writer_avatar)
        cover = preview_image(self.post.cover or self.post.banner or self.post.thumbnail)
        self.article_cover_url = cover.url if cover else None

    def __getattr__(self, key):
        return getattr(self.post, key)


class ArticleWorkspaceMixin:
    change_form_template = "admin/blog/articlemodel/editor.html"
    fieldsets = (
        (None, {"classes": ("writing",), "fields": ("title", "content")}),
        (_("Publishing"), {
            "classes": ("publishing",), "fields": ("is_published", "created_at"),
        }),
        (_("Categories and tags"), {"fields": ("category", "tags")}),
        (_("Cover"), {"fields": ("cover",)}),
        (_("Excerpt"), {"classes": ("collapse",), "fields": ("show_excerpt", "excerpt")}),
        (_("Article settings"), {
            "classes": ("collapse",),
            "fields": ("sticky", "show_comment", "show_reaction", "expires_at",
                       "copyright_override_enabled", "copyright_override_type"),
        }),
        (_("Advanced settings"), {
            "classes": ("collapse",),
            "fields": ("writer", "writer_avatar", "thumbnail", "banner", "updated_at",
                       "updated_at_auto_value", "slug", "word_counter", "reading_time", "view_count"),
        }),
    )

    def get_form(self, request, obj=None, change=False, **kwargs):
        form = super().get_form(request, obj, change=change, **kwargs)
        form.check_version = change and request.method == "POST"
        return form

    def changeform_view(self, request, *args, **kwargs):
        with publication_feedback(lambda: messages.warning(request, _("Saved, but a publication notification failed."))):
            return super().changeform_view(request, *args, **kwargs)

    def changelist_view(self, request, extra_context=None):
        with publication_feedback(lambda: messages.warning(request, _("Saved, but a publication notification failed."))):
            return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        preview = self.admin_site.admin_view(self.preview)
        return [
            path("preview/", preview, name="blog_articlemodel_preview"),
            path("<int:object_id>/preview/", preview, name="blog_articlemodel_preview"),
        ] + super().get_urls()

    def view_on_site(self, obj):
        if getattr(settings, "DEMO_RESET_MINUTES", None) or obj.publication_state() != "published":
            return None
        return obj.get_absolute_url()

    def preview(self, request, object_id=None):
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        obj = None
        if object_id is not None:
            obj = self.get_object(request, str(object_id))
            if obj is None:
                raise Http404
            if not self.has_change_permission(request, obj):
                raise PermissionDenied
        elif not self.has_add_permission(request):
            raise PermissionDenied

        form = self.get_form(request, obj, change=obj is not None)(
            request.POST, request.FILES, instance=obj
        )
        form.check_version = False  # Preview never persists an edit.
        if form.is_valid():
            # Never mutate the cached configuration or store an uploaded cover.
            site = copy(SiteConfiguration.get_config())
            site.google_analytics_enabled = site.inject_enabled = False
            site.aplayer_enabled = site.swup_enabled = False
            site.comment_enabled = site.article_reaction_enabled = False
            if obj and not form.updated_at_overridden:
                obj.updated_at = timezone.now()
            try:
                post = PreviewPost(form, site)
            except ImageUploadError:
                form.add_error(None, _("The selected file is not a supported image."))
            else:
                url = request.build_absolute_uri(obj.get_absolute_url()) if obj else "—"
                response = render(request, "admin/blog/articlemodel/preview.html", {
                    "site": site, "site_configuration": site,
                    "page_title": post.title, "article": post,
                    "article_pv": post.view_count, "full_url": url,
                    "post_count": ArticleModel.objects.published().count(),
                    "is_homepage": False, "is_postpage": True,
                    "comment_system_configured": False,
                })
                response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
                response["Referrer-Policy"] = "no-referrer"
                return response
        return render(request, "admin/blog/articlemodel/preview_errors.html", {
            **self.admin_site.each_context(request), "form": form, "title": _("Page preview"),
        }, status=400)
