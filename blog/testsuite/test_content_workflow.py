import tempfile
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from blog.cache_utils import cache_version
from blog.models import (
    ArticleModel, ArticleSearchDocument, CommentBadge, CommentBadgeAssignment,
    CommentBadgeTranslation, EditorImage, EditorImageLease, SiteConfiguration,
    UserProfile,
)


def upload(client, key):
    data = BytesIO()
    Image.new("RGB", (5, 4), "#4582c7").save(data, format="PNG")
    response = client.post(reverse("mdeditor_upload"), {
        "draft_id": key,
        "editormd-image-file": SimpleUploadedFile("draft.png", data.getvalue(), "image/png"),
    })
    return response.json()["url"]


class PublicationTests(TestCase):
    def setUp(self):
        SiteConfiguration.objects.create(is_active=True)
        self.client.force_login(get_user_model().objects.create_superuser("editor"))
        self.posts = [
            ArticleModel.objects.create(title=title, content="Body")
            for title in ("First", "Second")
        ]

    def submit(self, publish):
        # Exercise the actual filtered admin selection, including its status filter.
        url = reverse("admin:blog_articlemodel_changelist")
        return self.client.post(f"{url}?is_published__exact={int(not publish)}", {
            "action": "publish_articles" if publish else "unpublish_articles",
            "_selected_action": [post.pk for post in self.posts],
            "index": "0",
        })

    def test_bulk_visibility(self):
        for publish in (True, False):
            ArticleSearchDocument.objects.all().delete()
            before = cache_version("search")
            self.assertEqual(self.submit(publish).status_code, 302)
            self.assertEqual(ArticleModel.objects.published().count(), 2 if publish else 0)
            self.assertEqual(ArticleSearchDocument.objects.count(), 2)
            self.assertNotEqual(cache_version("search"), before)

    def test_bulk_rollback(self):
        save = ArticleSearchDocument.objects.update_or_create

        def index(article, defaults):
            if article.pk == self.posts[1].pk:
                raise RuntimeError("index offline")
            return save(article=article, defaults=defaults)

        ArticleSearchDocument.objects.all().delete()
        with patch.object(ArticleSearchDocument.objects, "update_or_create", index):
            with self.assertRaisesMessage(RuntimeError, "index offline"):
                self.submit(True)
        self.assertFalse(ArticleModel.objects.filter(is_published=True).exists())
        self.assertFalse(ArticleSearchDocument.objects.exists())


class DraftImageTests(TestCase):
    def test_reuse_image(self):
        self.client.force_login(get_user_model().objects.create_superuser("writer"))
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            url = upload(self.client, uuid4())
            image = EditorImage.objects.get()
            EditorImage.objects.update(created_at=timezone.now() - timedelta(days=5))
            EditorImageLease.objects.all().delete()
            item = self.client.get(reverse("mdeditor_image_list")).json()["images"][0]
            self.assertTrue(item["deletable"])
            for session in (uuid4(), uuid4()):
                data = {"draft_id": session, "keep": "1", "digest": item["digest"]}
                for _ in range(2):
                    response = self.client.post(reverse("mdeditor_image_abandon"), data)
                    self.assertEqual(response.status_code, 200)
            self.assertEqual(image.leases.count(), 2)
            call_command("cleanup_orphan_uploads", stdout=StringIO())
            self.assertTrue(Path(image.image.path).exists())
            post = ArticleModel.objects.create(title="Photo", content=f"![image]({url})", is_published=True)
            post.content = "No image"
            post.save()
            EditorImageLease.objects.all().delete()
            item = self.client.get(reverse("mdeditor_image_list")).json()["images"][0]
            self.assertFalse(item["deletable"])
            self.assertEqual(self.client.post(item["delete_url"]).status_code, 409)


    def test_leave_editor(self):
        self.client.force_login(get_user_model().objects.create_superuser("writer"))
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            key = uuid4()
            url = upload(self.client, key)
            image = EditorImage.objects.get()
            path = Path(image.image.path)
            old = timezone.now() - timedelta(days=4)
            EditorImage.objects.update(created_at=old)
            EditorImageLease.objects.update(created_at=old)
            # A restored browser draft can be edited again under a new session ID.
            for session in (key, uuid4()):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(reverse("mdeditor_image_abandon"), {
                        "draft_id": session, "keep": "1", "digest": image.digest,
                    })
                self.assertEqual(response.json()["deleted"], 0)
                call_command("cleanup_orphan_uploads", stdout=StringIO())
                self.assertTrue(path.exists())
                self.assertEqual(EditorImage.objects.get().image.url, url)
                EditorImageLease.objects.update(created_at=old)
            with self.captureOnCommitCallbacks(execute=True):
                call_command("cleanup_orphan_uploads", stdout=StringIO())
            self.assertFalse(EditorImage.objects.exists())
            self.assertFalse(path.exists())


class ArchiveTests(TransactionTestCase):
    def test_repeat_restore(self):
        with tempfile.TemporaryDirectory() as root, override_settings(MEDIA_ROOT=Path(root) / "media"):
            site = SiteConfiguration.objects.create(is_active=True)
            owner = get_user_model().objects.create_superuser("owner")
            self.client.force_login(owner)
            UserProfile.objects.filter(user=owner).update(display_name="Custom owner")
            badge = CommentBadge.objects.create(config=site, name="Owner", is_owner_badge=True)
            CommentBadgeTranslation.objects.filter(badge=badge, language_code="en").update(name="Editor")
            url = upload(self.client, uuid4())
            article = ArticleModel.objects.create(title="Backup", content=f"![image]({url})", is_published=True)
            article.content = "Earlier version"
            article.save()
            article.content = f"![image]({url})"
            article.save()
            data = Path(EditorImage.objects.get().image.path).read_bytes()
            # Simulate a legacy archive with some missing derived records.
            reader = get_user_model().objects.create_user("reader")
            UserProfile.objects.filter(user=reader).delete()
            ArticleSearchDocument.objects.all().delete()
            archive = str(Path(root) / "blog.zip")
            call_command("export_blog", archive, stdout=StringIO())
            for _ in range(2):
                UserProfile.objects.update(display_name="Changed")
                call_command("import_blog", archive, replace=True, stdout=StringIO())
                self.assertTrue(UserProfile.objects.filter(user=reader).exists())
                self.assertEqual(UserProfile.objects.get(user=owner).display_name, "Custom owner")
                self.assertEqual(CommentBadgeAssignment.objects.get(user=owner).badge_id, badge.pk)
                self.assertEqual(CommentBadgeTranslation.objects.get(badge=badge, language_code="en").name, "Editor")
                self.assertEqual(article.revisions.first().content, "Earlier version")
                image = EditorImage.objects.get()
                self.assertEqual(image.refs.get().target_id, article.pk)
                self.assertEqual(Path(image.image.path).read_bytes(), data)
                self.assertEqual(ArticleSearchDocument.objects.get().title, "Backup")
