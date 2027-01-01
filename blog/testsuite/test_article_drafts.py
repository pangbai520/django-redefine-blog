import json
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from blog.models import ArticleDraft, ArticleModel, EditorImage
from blog.services.editor_images import image_used
from blog.services.media_migration import rewrite_database


class ArticleDraftTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_superuser("draft-owner")
        self.client.force_login(self.owner)
        self.article = ArticleModel.objects.create(title="Article", content="Published text")
        self.endpoint = reverse("admin:blog_articlemodel_drafts")

    def autosave(self, key, text, revision=1):
        return self.client.post(self.endpoint, {
            "action": "save", "key": key.hex, "revision": revision,
            "article": self.article.pk, "fields": json.dumps({"title": "Article", "content": text}),
        })

    def test_migrate_draft(self):
        key = uuid4()
        path = "content-images/photo.png"
        link = f"![image](/resources/{path})"
        fields = {"content": link, "excerpt": link, "title": "Title", "sticky": "3"}
        draft = ArticleDraft.objects.create(
            owner=self.owner, key=key, article=self.article, fields=fields, revision=7,
        )
        target = f"https://cdn.example.com/{path}"
        self.assertEqual(rewrite_database({}, {path: target}, dry_run=True), (0, 1, 2))
        draft.refresh_from_db()
        self.assertEqual(draft.fields, fields)
        self.assertEqual(rewrite_database({}, {path: target}, delete_local=True), (0, 1, 2))
        response = self.client.post(self.endpoint, {
            "action": "restore", "key": key.hex, "article": self.article.pk,
        })
        updated = f"![image]({target})"
        self.assertEqual(response.json()["fields"], {**fields, "content": updated, "excerpt": updated})
        draft.refresh_from_db()
        self.assertEqual(draft.revision, 7)

    def test_owner_scope(self):
        first, second = uuid4(), uuid4()
        self.assertEqual(self.autosave(first, "A").status_code, 204)
        self.assertEqual(self.autosave(first, "A newest", 3).status_code, 204)
        self.assertEqual(self.autosave(first, "A stale", 2).status_code, 204)
        self.assertEqual(self.autosave(second, "B").status_code, 204)
        self.article.refresh_from_db()
        self.assertEqual(self.article.content, "Published text")

        remote = Client()
        remote.force_login(self.owner)
        self.assertEqual({row["summary"] for row in remote.get(self.endpoint).json()["drafts"]}, {"A newest", "B"})
        restore = {"action": "restore", "key": first.hex, "article": self.article.pk}
        self.assertEqual(remote.post(self.endpoint, restore).json()["fields"]["content"], "A newest")
        remote.force_login(get_user_model().objects.create_superuser("other-owner"))
        self.assertEqual(remote.get(self.endpoint).json()["drafts"], [])
        self.assertEqual(remote.post(self.endpoint, restore).status_code, 404)
        self.assertEqual(remote.post(self.endpoint, {"action": "delete", "key": first.hex}).status_code, 404)

    def test_valid_submit(self):
        first, second = uuid4(), uuid4()
        self.autosave(first, "A")
        self.autosave(second, "B")
        url = reverse("admin:blog_articlemodel_change", args=[self.article.pk])
        payload = {
            "_article_draft_key": second.hex, "_article_draft_revision": 1, "_save": "Save",
            "_edit_stamp": self.client.get(url).context["edit_stamp"],
            "content": "B", "sticky": 0, "created_at_0": "2026-01-01", "created_at_1": "12:00:00",
        }
        self.assertEqual(self.client.post(url, payload).status_code, 200)
        self.assertEqual(ArticleDraft.objects.count(), 2)
        self.assertEqual(self.client.post(url, {"title": "New title", **payload}).status_code, 302)
        self.assertEqual(list(ArticleDraft.objects.values_list("key", flat=True)), [first])

    def test_retry_autosaves(self):
        first, retry, other = uuid4(), uuid4(), uuid4()
        for key in (first, other):
            self.autosave(key, "Before validation")
        url = reverse("admin:blog_articlemodel_change", args=[self.article.pk])
        payload = {
            "_article_draft_key": first.hex, "_article_draft_revision": 1,
            "_edit_stamp": self.client.get(url).context["edit_stamp"],
            "_save": "publish", "content": "Body", "sticky": 0,
            "created_at_0": "2026-01-01", "created_at_1": "12:00:00",
        }
        invalid = self.client.post(url, payload)
        self.assertContains(invalid, f'data-previous-autosave name="_article_draft_key" value="{first.hex}"')
        self.assertContains(invalid, 'data-previous-autosave name="_article_draft_revision" value="1"')
        self.assertEqual(ArticleDraft.objects.count(), 2)
        self.autosave(retry, "After validation")
        payload.update(title="Fixed", _article_draft_key=[first.hex, retry.hex], _article_draft_revision=[1, 1])
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(ArticleDraft.objects.get().key, other)

    def test_restored_draft(self):
        source, current = uuid4(), uuid4()
        url = reverse("admin:blog_articlemodel_add")
        for key in (source, current):
            response = self.client.post(self.endpoint, {
                "action": "save", "key": key.hex, "revision": 1,
                "article": "", "fields": json.dumps({"title": "Recovered"}),
            })
            self.assertEqual(response.status_code, 204)
        fields = {
            "_article_draft_key": current.hex, "_article_draft_revision": 1,
            "restored_draft_key": source.hex, "restored_draft_revision": 1,
            "content": "Edited", "sticky": 0, "_continue": "draft",
            "created_at_0": "2026-01-01", "created_at_1": "12:00:00",
        }
        invalid = self.client.post(url, fields)
        self.assertContains(invalid, f'name="restored_draft_key" value="{source.hex}"')
        self.assertEqual(ArticleDraft.objects.count(), 2)
        self.assertEqual(self.client.post(url, dict(fields, title="Final")).status_code, 302)
        self.assertFalse(ArticleDraft.objects.exists())
        self.assertFalse(ArticleModel.objects.get(title="Final").is_published)

    def test_restored_revision(self):
        source, current = uuid4(), uuid4()
        self.autosave(source, "On this device")
        self.autosave(current, "Edited here")
        url = reverse("admin:blog_articlemodel_change", args=[self.article.pk])
        stamp = self.client.get(url).context["edit_stamp"]
        self.autosave(source, "Updated on another device", 2)
        response = self.client.post(url, {
            "restored_draft_key": source.hex, "restored_draft_revision": 1,
            "_article_draft_key": current.hex, "_article_draft_revision": 1,
            "title": "Saved", "content": "Edited here", "sticky": 0,
            "created_at_0": "2026-01-01", "created_at_1": "12:00:00",
            "_edit_stamp": stamp, "_save": "publish",
        })
        self.assertEqual(response.status_code, 302)
        remaining = ArticleDraft.objects.get()
        self.assertEqual(remaining.key, source)
        self.assertEqual(remaining.fields["content"], "Updated on another device")

    def test_draft_images(self):
        image = EditorImage.objects.create(digest="a" * 64, image="content-images/" + "a" * 64 + ".png")
        key = uuid4()
        self.autosave(key, f"![cover](/resources/{image.image.name})")
        self.assertTrue(image_used(image))
        ArticleDraft.objects.filter(key=key).update(updated_at=timezone.now() - timedelta(days=4))
        self.assertFalse(image_used(image))
        self.assertEqual(self.client.get(self.endpoint).json()["drafts"], [])

    def test_chinese_entry(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"
        url = reverse("admin:blog_articlemodel_changelist")
        response = self.client.get(url)
        self.assertContains(response, "草稿")
        self.assertContains(response, "data-open-drafts", count=1)
        toolbar = response.content.decode().split('<ul class="object-tools">', 1)[1].split("</ul>", 1)[0]
        self.assertIn("草稿箱", toolbar)
        self.assertIn("addlink", toolbar)

    def test_preview_autosave(self):
        key = uuid4()
        self.autosave(key, "Original draft")
        for page in [reverse("admin:blog_articlemodel_add"),
                     reverse("admin:blog_articlemodel_change", args=[self.article.pk])]:
            response = self.client.get(page)
            self.assertContains(response, "data-open-drafts", count=1)
            self.assertContains(response, "data-draft-status", count=1)
            self.assertNotContains(response, "data-local-draft")
        response = self.client.post(reverse("admin:blog_articlemodel_preview", args=[self.article.pk]), {
            "_article_draft_key": key.hex, "_article_draft_revision": 1, "title": "Preview",
            "content": "Preview body", "sticky": 0, "created_at_0": "2026-01-01", "created_at_1": "12:00:00",
        })
        self.assertContains(response, "Preview body")
        self.assertEqual(ArticleDraft.objects.get().key, key)
        self.assertEqual(self.client.get(self.endpoint).json()["drafts"][0]["summary"], "Original draft")
