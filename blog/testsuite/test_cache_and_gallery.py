from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from blog.cache_utils import SITE_CONFIG_KEY, cache_version
from blog.models import ArticleDraft, ArticleModel, EditorImage, EmbedProvider, MenuLink, SiteConfiguration
from blog.services.media_migration import rewrite_database


class CacheTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_scoped_refresh(self):
        post = ArticleModel.objects.create(
            title="Shared", content="![image](/resources/banner/first.png)", is_published=True,
        )
        cache.set("another-app", "kept")
        cache.set("auth:login:ip:test", 7)
        for source in ("command", "migration"):
            versions = {key: cache_version(key) for key in ("content", "search", "recommendations", "markdown")}
            cache.set(SITE_CONFIG_KEY, "old")
            with patch.object(cache, "clear", side_effect=AssertionError), self.captureOnCommitCallbacks(execute=True):
                if source == "command":
                    call_command("clear_blog_cache")
                else:
                    rewrite_database({}, {"banner/first.png": "https://cdn.example.org/first.png"})
            for key, old in versions.items():
                self.assertNotEqual(cache_version(key), old)
            self.assertIsNone(cache.get(SITE_CONFIG_KEY))
            self.assertEqual(cache.get("another-app"), "kept")
            self.assertEqual(cache.get("auth:login:ip:test"), 7)
        post.refresh_from_db()
        self.assertIn("cdn.example.org", post.content)

    def test_delete_commit(self):
        post = ArticleModel.objects.create(title="Before", content="Body", is_published=True)
        with self.captureOnCommitCallbacks(execute=True):
            post.delete()
            # A second connection can still see the old row while the delete is pending.
            pending = cache_version("content")
            cache.set("site_stats_counts", {"articles_count": 1})
        self.assertNotEqual(cache_version("content"), pending)
        self.assertIsNone(cache.get("site_stats_counts"))


class HomeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.site = SiteConfiguration.objects.create(config_name="Blog", is_active=True)

    def test_provider_queries(self):
        for i in range(4):
            ArticleModel.objects.create(title=f"Entry {i}", content="Some text", is_published=True)
        table = EmbedProvider._meta.db_table
        for _ in range(2):
            with CaptureQueriesContext(connection) as queries:
                self.assertContains(self.client.get("/"), "Entry 3")
            self.assertEqual(sum(table in q["sql"] for q in queries), 1)
        ArticleModel.objects.update(show_excerpt=False)
        with CaptureQueriesContext(connection) as queries:
            self.assertContains(self.client.get("/"), "Entry 0")
        self.assertFalse(any(table in q["sql"] for q in queries))

    def test_menu_queries(self):
        for location in ("navbar", "sidebar"):
            MenuLink.objects.create(config=self.site, name="Home", url="/", link_location=location)
        list(self.site.navbar_links)
        list(self.site.sidebar_links)
        with self.assertNumQueries(0):
            self.assertEqual(list(self.site.mobile_sidebar_links), [])
            self.assertEqual(len(self.site.navbar_links), 1)


class StaticTests(SimpleTestCase):
    def test_asset_revalidation(self):
        root = Path(__file__).resolve().parents[2]
        for filename in ("nginx.conf.example", "nginx.docker.conf"):
            config = (root / "deploy" / filename).read_text(encoding="utf-8")
            block = config.split("location /static/ {", 1)[1].split("}", 1)[0]
            self.assertIn("must-revalidate", block)
            self.assertNotIn("immutable", block)


class GalleryTests(TestCase):
    def test_protected_images(self):
        owner = get_user_model().objects.create_superuser("owner")
        self.client.force_login(owner)
        images = []
        for digit in "abc":
            digest = digit * 64
            images.append(EditorImage.objects.create(
                image=f"content-images/{digest}.png", digest=digest, original_name=f"{digit}.png",
            ))
        past, draft, free = images
        article = ArticleModel.objects.create(
            title="Example", content=f"![image]({past.image.url})", is_published=True,
        )
        article.content = "No image"
        article.save()
        ArticleDraft.objects.create(
            owner=owner, key=uuid4(), fields={"excerpt": f"![image]({draft.image.url})"},
        )
        url = reverse("admin:blog_editorimage_changelist")
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        for image in (past, draft):
            self.assertNotContains(page, reverse("admin:blog_editorimage_delete", args=[image.pk]))
        self.assertContains(page, reverse("admin:blog_editorimage_delete", args=[free.pk]))

        gallery = admin.site.get_model_admin(EditorImage)
        request = RequestFactory().get(url)
        request.user = owner
        rows = gallery.get_queryset(request).in_bulk()
        with self.assertNumQueries(0):
            self.assertEqual(gallery.usage_count(rows[free.pk]), 0)
            self.assertTrue(gallery.usage_count(rows[past.pk]))
            self.assertTrue(gallery.usage_count(rows[draft.pk]))
        request.user = get_user_model().objects.create_user("reader", is_staff=True)
        self.assertNotIn("delete_button", gallery.get_list_display(request))
