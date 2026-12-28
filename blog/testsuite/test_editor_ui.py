from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from PIL import Image

from blog.models import ArticleModel, Category, SiteConfiguration, Tag


class EditorTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.site = SiteConfiguration.load()
        self.owner = get_user_model().objects.create_superuser("editor")
        self.client.force_login(self.owner)
        self.add = reverse("admin:blog_articlemodel_add")
        self.preview = reverse("admin:blog_articlemodel_preview")
        self.fields = {
            "title": "Unpublished title", "content": "**Private draft**", "sticky": 0,
            "created_at_0": "2020-02-02", "created_at_1": "12:00:00",
        }

    def test_editor_actions(self):
        form = self.client.get(self.add)
        self.assertContains(form, "data-page-preview", count=1)
        self.assertContains(form, 'value="draft"')
        self.assertContains(form, 'name="content"', count=1)
        saved = self.client.post(self.add, dict(self.fields, is_published="on", _continue="draft"))
        post = ArticleModel.objects.get()
        change = reverse("admin:blog_articlemodel_change", args=[post.pk])
        self.assertRedirects(saved, change)
        self.assertFalse(post.is_published)
        self.assertNotContains(self.client.get(change), 'class="viewsitelink"')
        for action, date, state in [
            ("publish", "2099-01-01", "scheduled"),
            ("publish", "2020-02-02", "published"),
            ("withdraw", "2020-02-02", "draft"),
        ]:
            stamp = self.client.get(change).context["edit_stamp"]
            response = self.client.post(change, dict(self.fields, _save=action, created_at_0=date, _edit_stamp=stamp))
            self.assertEqual(response.status_code, 302)
            post.refresh_from_db()
            self.assertEqual(post.publication_state(), state)
            self.assertContains(self.client.get(change), f'data-state="{state}"')
        self.assertNotContains(self.client.get(self.add + "?_popup=1"), "data-page-preview")

    def test_preview_form(self):
        category = Category.objects.create(name="Selected topic")
        tag = Tag.objects.create(name="Selected tag")
        data = BytesIO()
        Image.new("RGB", (3, 3)).save(data, format="PNG")
        fields = dict(
            self.fields, category=[category.pk], tags=[tag.pk],
            cover=SimpleUploadedFile("cover.png", data.getvalue(), content_type="image/png"),
        )
        with patch("django.core.files.storage.default_storage.save") as store:
            response = self.client.post(self.preview, fields)
            store.assert_not_called()
        self.assertTemplateUsed(response, "pages/post/article.html")
        for fragment in ("data-article-preview", "Selected topic", "Selected tag",
                         "<strong>Private draft</strong>", "data:image/png;base64,"):
            self.assertContains(response, fragment)
        self.assertIn("noindex", response["X-Robots-Tag"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(ArticleModel.objects.exists())
        self.assertFalse(response.context["site"].comment_enabled)
        self.assertFalse(response.context["site"].article_reaction_enabled)
        self.assertEqual(SiteConfiguration.get_config().comment_enabled, self.site.comment_enabled)

    def test_preview_existing(self):
        post = ArticleModel.objects.create(title="Live", content="Live body", is_published=True)
        url = reverse("admin:blog_articlemodel_preview", args=[post.pk])
        before = (post.updated_at, post.view_count, post.revisions.count())
        with patch("blog.entities.articles.cache.set", wraps=cache.set) as write:
            response = self.client.post(url, self.fields)
        self.assertFalse(any(str(call.args[0]).startswith("article-markdown:") for call in write.call_args_list))
        self.assertContains(response, "Unpublished title")
        post.refresh_from_db()
        self.assertEqual((post.updated_at, post.view_count, post.revisions.count()), before)
        self.assertEqual((post.title, post.content, post.is_published), ("Live", "Live body", True))
        invalid = self.client.post(url, dict(self.fields, title=""))
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("title", invalid.context["form"].errors)
        failed = self.client.post(reverse("admin:blog_articlemodel_change", args=[post.pk]),
                                  dict(self.fields, title="", _save="withdraw"))
        self.assertContains(failed, 'data-state="published"')

    def test_preview_permissions(self):
        self.assertEqual(self.client.get(self.preview).status_code, 405)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post(self.preview, self.fields).status_code, 403)
        post = ArticleModel.objects.create(title="Private", content="Private body")
        change = reverse("admin:blog_articlemodel_change", args=[post.pk])
        preview = reverse("admin:blog_articlemodel_preview", args=[post.pk])
        viewer = get_user_model().objects.create_user("viewer", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_articlemodel"))
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get(change), "data-page-preview")
        for url in (self.preview, preview):
            self.assertEqual(self.client.post(url, self.fields).status_code, 403)

    def test_config_groups(self):
        response = self.client.get(reverse("admin:blog_siteconfiguration_change", args=[self.site.pk]))
        for group in ("general", "appearance", "articles", "comments", "more"):
            self.assertContains(response, f'data-group="{group}"', count=1)
            self.assertContains(response, f"config-{group}")
        self.assertContains(response, 'href="#fieldset-0-2-heading"')
        self.assertContains(response, 'id="redefine-config-filter"')

    def test_stale_edits(self):
        from blog.services.articles import set_publication

        post = ArticleModel.objects.create(title="Live", content="Public", is_published=True)
        url = reverse("admin:blog_articlemodel_change", args=[post.pk])
        page = self.client.get(url)
        self.assertContains(page, 'name="_edit_stamp"')
        self.assertContains(page, "data-warning=")
        stale = dict(self.fields, _save="publish", _edit_stamp=page.context["edit_stamp"])
        current = dict(stale, content="Private changes", _save="withdraw")
        self.assertEqual(self.client.post(url, current).status_code, 302)
        for _ in range(2):
            blocked = self.client.post(url, stale)
            self.assertEqual(blocked.status_code, 200)
            self.assertTrue(blocked.context["adminform"].form.conflict)
            self.assertContains(blocked, f'href="{url}#latest"')
            self.assertEqual(blocked.context["edit_stamp"], stale["_edit_stamp"])
            self.assertContains(blocked, "Private draft")
        post.refresh_from_db()
        self.assertFalse(post.is_published)
        self.assertEqual(post.content, "Private changes")
        draft = dict(self.fields, _continue="draft", _edit_stamp=self.client.get(url).context["edit_stamp"])
        set_publication(ArticleModel.objects.filter(pk=post.pk), True)
        self.assertEqual(self.client.post(url, draft).status_code, 200)
        self.assertTrue(ArticleModel.objects.published().filter(pk=post.pk).exists())
        old = self.client.get(url).context["edit_stamp"]
        post.tags.add(Tag.objects.create(name="Another tag"))
        self.assertEqual(self.client.post(url, dict(stale, _edit_stamp=old)).status_code, 200)
        self.assertTrue(post.tags.exists())
        fresh = self.client.get(url).context["edit_stamp"]
        ArticleModel.objects.filter(pk=post.pk).update(view_count=9)
        self.assertEqual(self.client.post(url, dict(stale, _edit_stamp=fresh)).status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.view_count, 9)

    def test_notification_failure(self):
        from unittest.mock import Mock
        from blog.extension_signals import article_published

        def broken(**kwargs):
            raise RuntimeError("extension offline")

        healthy = Mock()
        for listener in (broken, healthy):
            article_published.connect(listener, weak=False)
            self.addCleanup(article_published.disconnect, listener)
        with self.assertLogs("blog.services.articles", level="WARNING"), self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(self.add, dict(self.fields, _save="publish"))
        self.assertEqual(result.status_code, 302)
        self.assertTrue(ArticleModel.objects.published().exists())
        healthy.assert_called_once()
