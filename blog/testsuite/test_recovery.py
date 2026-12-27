import json
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TransactionTestCase, override_settings

from blog.models import ArticleModel, EditorImage, SiteConfiguration
from blog.services.backup import export_archive, import_archive
from .test_content_workflow import upload


class RecoveryTests(TransactionTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.media = self.root / "media"
        self.enterContext(override_settings(MEDIA_ROOT=self.media))
        SiteConfiguration.load()
        self.client.force_login(get_user_model().objects.create_superuser("writer"))
        url = upload(self.client, uuid4())
        self.image = Path(EditorImage.objects.get().image.path)
        self.post = ArticleModel.objects.create(title="Original", content=f"![Photo]({url})")
        self.archive = self.root / "full.zip"
        export_archive(self.archive)

    def test_missing_file(self):
        self.image.unlink()
        with self.assertRaisesMessage(CommandError, "Missing"):
            export_archive(self.archive)
        # The previous good archive was not overwritten.
        import_archive(self.archive, replace=True)
        self.assertTrue(self.image.exists())

    def test_missing_history(self):
        self.post.is_published = True
        self.post.save()
        self.post.content = "New body"
        self.post.save()
        EditorImage.objects.all().delete()
        with self.assertRaisesMessage(CommandError, "Missing"):
            export_archive(self.archive)
        self.post.revisions.all().delete()
        self.post.content = "![Remote](https://other.example/content-images/" + "c" * 64 + ".png)"
        self.post.save()
        export_archive(self.archive)

    def test_incomplete_archive(self):
        self.post.title = "Local"
        self.post.save()
        for mode in ("missing", "changed", "legacy"):
            altered = self.root / (mode + ".zip")
            with ZipFile(self.archive) as source, ZipFile(altered, "w") as target:
                manifest = json.loads(source.read("manifest.json"))
                if mode == "legacy":
                    del manifest["media_index"]
                    manifest["media_files"] = 0
                target.writestr("manifest.json", json.dumps(manifest))
                target.writestr("data.json", source.read("data.json"))
                if mode == "changed":
                    target.writestr("media/" + EditorImage.objects.get().image.name, b"different")
            with self.assertRaises(CommandError):
                import_archive(altered, replace=True)
            self.assertEqual(ArticleModel.objects.get().title, "Local")
            self.assertTrue(self.image.exists())

    def test_preflight(self):
        get_user_model().objects.create_superuser("later")
        self.post.delete()
        out = StringIO()
        call_command("import_blog", str(self.archive), "--check", stdout=out)
        self.assertIn("1 superusers", out.getvalue())
        self.assertFalse(ArticleModel.objects.exists())

    def test_commit_boundary(self):
        self.image.unlink()
        self.post.delete()
        original = transaction.on_commit

        def fail():
            raise OSError("cleanup failed")

        def register(callback, *args, **kwargs):
            original(callback, *args, **kwargs)
            if getattr(callback, "__name__", None) == "mark_committed":
                original(fail)

        with patch.object(transaction, "on_commit", register), self.assertLogs("blog.services.archive_media"):
            import_archive(self.archive, replace=True)
        self.assertEqual(ArticleModel.objects.get().title, "Original")
        self.assertTrue(self.image.exists())

    def test_restore_cleanup(self):
        self.image.unlink()
        with patch.object(default_storage, "delete", side_effect=OSError) as delete:
            import_archive(self.archive, replace=True)
        delete.assert_not_called()
        self.assertTrue(self.image.exists())
