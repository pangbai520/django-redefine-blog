import json
from datetime import datetime, timezone as utc
from uuid import UUID

from django.core.paginator import Paginator
from django.http import Http404, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone

from blog.entities.articles import ARTICLE_DRAFT_AGE
from blog.models import ArticleDraft


TEXT_FIELDS = frozenset("""
    _edit_stamp title writer excerpt content expires_at_0 expires_at_1 created_at_0
    created_at_1 updated_at_0 updated_at_1 updated_at_auto_value sticky copyright_override_type
""".split())
CHECKBOX_FIELDS = frozenset("""
    is_published show_excerpt copyright_override_enabled show_comment show_reaction
    writer_avatar-clear thumbnail-clear cover-clear banner-clear
""".split())
CHOICE_FIELDS = ("category", "tags")
MAX_BYTES = 1024 * 1024


def draft_key(value):
    try:
        return UUID(hex=value) if len(value) == 32 else None
    except ValueError:
        return None


def draft_fields(values):
    if not isinstance(values, dict):
        raise ValueError
    result = {}
    for name in TEXT_FIELDS:
        if name in values and isinstance(values[name], str):
            result[name] = values[name]
    for name in CHECKBOX_FIELDS:
        if name in values and isinstance(values[name], bool):
            result[name] = values[name]
    for name in CHOICE_FIELDS:
        if isinstance(values.get(name), list):
            result[name] = [
                {"value": row["value"], "label": row["label"]}
                for row in values[name][:500]
                if isinstance(row, dict)
                and isinstance(row.get("value"), str) and row["value"].isdigit()
                and isinstance(row.get("label"), str) and "\x00" not in row["label"]
            ]
    return result


class ArticleDraftAdminMixin:
    def can_draft(self, request, article):
        if article is None:
            return self.has_add_permission(request)
        return self.has_change_permission(request, article)

    def drafts_view(self, request):
        owner = request.user
        if not (self.has_add_permission(request) or self.has_change_permission(request)):
            raise Http404
        if request.method == "GET":
            drafts = ArticleDraft.current().filter(owner=owner).select_related("article")
            if not self.has_add_permission(request):
                drafts = drafts.filter(article__isnull=False)
            if not self.has_change_permission(request):
                drafts = drafts.filter(article__isnull=True)
            page = Paginator(drafts.order_by("-updated_at", "-pk"), 25).get_page(request.GET.get("page"))
            rows = []
            for draft in page:
                if not self.can_draft(request, draft.article):
                    continue
                fields = draft.fields
                name = "change" if draft.article_id else "add"
                args = [draft.article_id] if draft.article_id else None
                rows.append({
                    "id": draft.key.hex,
                    "title": fields.get("title", ""),
                    "summary": (fields.get("excerpt") or fields.get("content", ""))[:300],
                    "updatedAt": draft.updated_at.isoformat(),
                    "url": reverse(f"admin:blog_articlemodel_{name}", args=args, current_app=self.admin_site.name),
                })
            return JsonResponse({"drafts": rows, "next": page.next_page_number() if page.has_next() else None})
        if request.method != "POST":
            return HttpResponse(status=405, headers={"Allow": "GET, POST"})

        key = draft_key(request.POST.get("key", ""))
        if key is None:
            return HttpResponse(status=400)
        action = request.POST.get("action")
        records = ArticleDraft.current().filter(owner=owner, key=key)
        if action in {"save", "import"}:
            return self.save_draft(request, key, action == "import")
        draft = records.select_related("article").first()
        if not draft or not self.can_draft(request, draft.article):
            raise Http404
        if action == "delete":
            records.delete()
            return HttpResponse(status=204)
        if action == "restore" and request.POST.get("article", "") == str(draft.article_id or ""):
            return JsonResponse({"fields": draft.fields, "revision": draft.revision})
        return HttpResponse(status=400)

    def save_draft(self, request, key, importing):
        article_id = request.POST.get("article")
        article = self.get_object(request, article_id) if article_id else None
        if (article_id and article is None) or not self.can_draft(request, article):
            raise Http404
        payload = request.POST.get("fields", "")
        if len(payload.encode()) > MAX_BYTES:
            return HttpResponse(status=413)
        try:
            fields = draft_fields(json.loads(payload))
            if any("\x00" in value for value in fields.values() if isinstance(value, str)):
                raise ValueError
            revision = int(request.POST.get("revision", ""))
            if not 0 < revision <= 2147483647 or not fields:
                raise ValueError
            now = timezone.now()
            updated_at = now
            if importing:
                updated_at = datetime.fromtimestamp(int(request.POST.get("updatedAt", "")) / 1000, utc.utc)
                if not now - ARTICLE_DRAFT_AGE < updated_at <= now:
                    raise ValueError
        except (ValueError, OSError, OverflowError, RecursionError):
            return HttpResponse(status=400)

        draft, created = ArticleDraft.objects.get_or_create(
            owner=request.user, key=key,
            defaults={"article": article, "fields": fields, "revision": revision, "updated_at": updated_at},
        )
        if draft.article_id != getattr(article, "pk", None):
            return HttpResponse(status=409)
        if not created and importing and draft.fields != fields:
            return HttpResponse(status=409)
        if not created and not importing:
            ArticleDraft.objects.filter(pk=draft.pk, revision__lt=revision).update(
                fields=fields, revision=revision, updated_at=updated_at
            )
        return HttpResponse(status=204)

    def clear_draft(self, request, article):
        drafts = ArticleDraft.objects.filter(owner=request.user, article=article)
        for prefix in ("_article_draft", "restored_draft"):
            for key, revision in self.submitted_drafts(request, prefix):
                # Delete only the version the editor actually saw.
                drafts.filter(key=key, revision=revision).delete()

    @staticmethod
    def submitted_drafts(request, prefix):
        keys = request.POST.getlist(f"{prefix}_key")
        revisions = request.POST.getlist(f"{prefix}_revision")
        for raw_key, revision in zip(keys, revisions):
            key = draft_key(raw_key)
            if key and revision.isascii() and revision.isdecimal() and len(revision) <= 10:
                yield key.hex, revision
