import os
import runpy
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from blog.extension_signals import article_published, article_unpublished
from blog.models import (
    ArticleModel, EditorImage, EditorImageLease, EditorImageRef, SiteConfiguration,
)
from blog.services.editor_images import image_used
from blog.services.recommend import related_articles
from blog.services.search import search_articles


class EditorialTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_superuser("author")
        self.client.force_login(self.user)
        SiteConfiguration.objects.create(is_active=True)
        self.article = ArticleModel.objects.create(
            title="Live", content="Original body", excerpt="Original intro", is_published=True
        )

    def scheduled(self):
        return ArticleModel.objects.create(
            title="Tomorrow", content="Scheduled body", is_published=True,
            created_at=timezone.now() + timedelta(hours=1),
        )

    def test_status_filter(self):
        other = self.scheduled()
        self.client.cookies["django_language"] = "zh-hans"
        url = reverse("admin:blog_articlemodel_changelist")
        self.assertContains(self.client.get(reverse("admin:index")), "publication=scheduled")
        for state, post in (("published", self.article), ("scheduled", other)):
            response = self.client.get(url, {"publication": state})
            self.assertEqual(list(response.context["cl"].result_list), [post])
        self.assertContains(response, "定时发布")

    def test_schedule_boundary(self):
        other = self.scheduled()
        self.assertEqual(related_articles(self.article, 3), [])
        self.assertEqual(search_articles("Tomorrow")[0], [])
        self.assertNotContains(self.client.get(reverse("archives")), "Tomorrow")
        with patch("django.utils.timezone.now", return_value=other.created_at):
            self.assertEqual(related_articles(self.article, 3), [other])
            self.assertEqual(len(search_articles("Tomorrow")[0]), 1)
            self.assertContains(self.client.get(reverse("archives")), "Tomorrow")
            ArticleModel.objects.filter(pk=other.pk).update(is_published=False)
            self.assertEqual(related_articles(self.article, 3), [])

    def test_cached_withdrawal(self):
        self.assertEqual(len(search_articles("Original")[0]), 1)
        # Simulate a write from a worker with a different cache.
        ArticleModel.objects.filter(pk=self.article.pk).update(is_published=False)
        self.assertEqual(search_articles("Original")[0], [])

    def test_scheduled_hooks(self):
        published, withdrawn = Mock(), Mock()
        for event, listener in ((article_published, published), (article_unpublished, withdrawn)):
            event.connect(listener, weak=False)
            self.addCleanup(event.disconnect, listener)
        with self.captureOnCommitCallbacks(execute=True):
            post = self.scheduled()
            cancelled = self.scheduled()
            cancelled.is_published = False
            cancelled.save()
            call_command("dispatch_publications", stdout=StringIO())
        published.assert_not_called()
        withdrawn.assert_not_called()
        with patch("django.utils.timezone.now", return_value=post.created_at + timedelta(days=1)):
            with self.captureOnCommitCallbacks(execute=True):
                for _ in range(2):
                    call_command("dispatch_publications", stdout=StringIO())
                published.assert_not_called()
        self.assertEqual(published.call_count, 1)
        self.assertEqual(published.call_args.kwargs["instance"], post)
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                post.is_published = False
                post.save()
                transaction.set_rollback(True)
        withdrawn.assert_not_called()

    def test_open_version(self):
        post = self.article
        post.title, post.content, post.excerpt = "Revised", "New body", "New intro"
        post.save()
        version = post.revisions.get()
        history = reverse("admin:blog_articlemodel_history", args=[post.pk])
        self.assertContains(self.client.get(history), f"?revision={version.pk}")
        url = reverse("admin:blog_articlemodel_change", args=[post.pk])
        response = self.client.get(url, {"revision": version.pk})
        form = response.context["adminform"].form
        self.assertEqual(form["content"].value(), "Original body")
        self.assertEqual(form["title"].value(), "Live")
        self.assertEqual(form["excerpt"].value(), "Original intro")
        post.refresh_from_db()
        self.assertEqual(post.content, "New body")
        other = reverse("admin:blog_articlemodel_change", args=[self.scheduled().pk])
        self.assertEqual(self.client.get(other, {"revision": version.pk}).status_code, 404)
        saved = self.client.post(url, {
            "title": version.title, "content": version.content, "excerpt": version.excerpt,
            "created_at_0": "2024-01-01", "created_at_1": "12:00:00", "sticky": 0,
            "is_published": "on", "_save": "Save", "_edit_stamp": response.context["edit_stamp"],
        })
        self.assertEqual(saved.status_code, 302)
        post.refresh_from_db()
        self.assertEqual(post.content, "Original body")
        self.assertEqual(post.revisions.first().content, "New body")

    def test_history_limit(self):
        post = self.article
        image = EditorImage.objects.create(digest="c" * 64, image="content-images/" + "c" * 64 + ".png")
        post.content = f"![prior]({image.image.url})"
        post.save()
        post.content = "Text only"
        post.save()
        self.assertTrue(image_used(image))
        for number in range(12):
            post.content = str(number)
            post.save(update_fields=["content"])
        self.assertEqual(post.revisions.count(), 10)
        self.assertFalse(image_used(image))
        post.is_published = False
        post.save()
        post.content = "Unpublished edit"
        post.save()
        self.assertEqual(post.revisions.first().content, "11")
        self.assertEqual(post.revisions.count(), 10)

    def test_republish_history(self):
        from blog.services.articles import set_publication

        post = self.article
        selected = ArticleModel.objects.filter(pk=post.pk)
        set_publication(selected, False)
        set_publication(selected, True)
        set_publication(selected, False)
        post.refresh_from_db()
        post.content = "Draft rewrite"
        post.save()
        set_publication(selected, True)
        self.assertEqual(post.revisions.get().content, "Original body")

    def test_rescheduled_image(self):
        post = self.article
        image = EditorImage.objects.create(digest="e" * 64, image="content-images/" + "e" * 64 + ".png")
        post.content = f"![Photo]({image.image.url})"
        post.save()
        post.created_at = timezone.now() + timedelta(days=1)
        post.save()
        post.content = "Scheduled rewrite"
        post.save()
        self.assertIn(image.image.url, post.revisions.first().content)
        self.assertTrue(image_used(image))

    def test_readonly_cleanup(self):
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=root):
            image = EditorImage.objects.create(digest="d" * 64, image="content-images/" + "d" * 64 + ".png")
            path = Path(image.image.path)
            path.parent.mkdir()
            path.write_bytes(b"untouched")
            stale = EditorImageRef.objects.create(image=image, target_type="article", target_id=self.article.pk)
            lease = EditorImageLease.objects.create(image=image, owner=self.user, draft_id=uuid4())
            old = timezone.now() - timedelta(days=5)
            EditorImageLease.objects.update(created_at=old)
            EditorImage.objects.update(created_at=old)
            output = StringIO()
            with CaptureQueriesContext(connection) as queries:
                call_command("cleanup_orphan_uploads", dry_run=True, stdout=output)
            self.assertFalse(any(q["sql"].lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE"))
                                 for q in queries))
            self.assertIn("1 article image", output.getvalue())
            self.assertTrue(EditorImageLease.objects.filter(pk=lease.pk).exists())
            self.assertTrue(EditorImageRef.objects.filter(pk=stale.pk).exists())
            self.assertEqual(path.read_bytes(), b"untouched")


class WorkerCacheTests(TestCase):
    def test_worker_limit(self):
        hook = runpy.run_path(str(Path(__file__).resolve().parents[2] / "gunicorn.conf.py"))["nworkers_changed"]
        server = Mock()
        server.cfg.env = {}
        with patch.dict(os.environ, CACHE_BACKEND="locmem"):
            for previous in (None, 1):
                server.num_workers = 3
                hook(server, 3, previous)
                self.assertEqual(server.num_workers, 1)
            server.num_workers = 0
            hook(server, 0, 1)
            self.assertEqual(server.num_workers, 0)
            server.cfg.env = {"CACHE_BACKEND": "redis"}
            server.num_workers = 3
            hook(server, 3, None)
            self.assertEqual(server.num_workers, 3)
