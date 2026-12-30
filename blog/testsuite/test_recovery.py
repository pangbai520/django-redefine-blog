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


class RestoreTargetTests(TransactionTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archive = self.root / "backup.zip"
        self.media = self.root / "target"
        self.media.mkdir()
        source = self.root / "source"
        source.mkdir()
        (source / "shared.jpg").write_bytes(b"backup")
        (source / "new.jpg").write_bytes(b"new")
        with override_settings(MEDIA_ROOT=source):
            post = ArticleModel.objects.create(title="Backed up", content="Original")
            export_archive(self.archive)
            post.delete()
        self.enterContext(override_settings(MEDIA_ROOT=self.media))

    def test_incomplete_listing(self):
        cover = self.media / "cover" / "photo.jpg"
        cover.parent.mkdir()
        cover.write_bytes(b"original")
        before = self.archive.read_bytes()
        with self.unreadable(cover.parent):
            with self.assertRaisesMessage(CommandError, "cover"):
                export_archive(self.archive)
            for options in ({"check": True}, {"replace": True}):
                with self.assertRaisesMessage(CommandError, "cover"):
                    import_archive(self.archive, **options)
        self.assertFalse(ArticleModel.objects.exists())
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(cover.read_bytes(), b"original")
        export_archive(self.archive)
        with ZipFile(self.archive) as archive:
            self.assertEqual(archive.read("media/cover/photo.jpg"), b"original")

    @staticmethod
    def unreadable(folder):
        import os

        scandir = os.scandir

        def listing(path):
            if isinstance(path, (str, os.PathLike)) and Path(path) == folder:
                raise PermissionError("cannot list directory")
            return scandir(path)

        return patch("os.scandir", side_effect=listing)

    @override_settings(
        MEDIA_MANAGED_PREFIXES=("cover",),
        STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}},
    )
    def test_remote_listing(self):
        before = self.archive.read_bytes()
        with patch.object(default_storage, "listdir", side_effect=OSError("offline")):
            with self.assertRaisesMessage(CommandError, "cover"):
                export_archive(self.archive)
        self.assertEqual(self.archive.read_bytes(), before)
        # A never-used prefix can be absent. A child previously listed cannot.
        with patch.object(default_storage, "listdir", side_effect=FileNotFoundError):
            self.assertEqual(export_archive(self.archive)["media_files"], 0)
        with patch.object(default_storage, "listdir", side_effect=[(["old"], []), FileNotFoundError()]):
            with self.assertRaisesMessage(CommandError, "cover/old"):
                export_archive(self.archive)

    def test_existing_media(self):
        original = self.media / "only-here.jpg"
        original.write_bytes(b"original")
        summary = import_archive(self.archive, check=True)
        self.assertIn("Removed: 1 (only-here.jpg)", summary)
        with self.assertRaisesMessage(CommandError, "--replace"):
            import_archive(self.archive)
        self.assertFalse(ArticleModel.objects.exists())
        self.assertEqual(original.read_bytes(), b"original")
        self.assertFalse((self.media / "new.jpg").exists())
        import_archive(self.archive, replace=True)
        self.assertTrue(ArticleModel.objects.filter(title="Backed up").exists())
        self.assertFalse(original.exists())
        self.assertEqual((self.media / "new.jpg").read_bytes(), b"new")

    def test_late_upload(self):
        late = self.media / "late.jpg"

        def load(*args, **kwargs):
            call_command(*args, **kwargs)
            late.write_bytes(b"arrived during import")

        with patch("blog.services.backup.call_command", side_effect=load):
            with self.assertRaisesMessage(CommandError, "Media changed"):
                import_archive(self.archive)
        self.assertEqual(late.read_bytes(), b"arrived during import")
        self.assertFalse(ArticleModel.objects.exists())

    def test_empty_target(self):
        self.assertIn("No media conflicts", import_archive(self.archive, check=True))
        import_archive(self.archive)
        self.assertTrue((self.media / "new.jpg").is_file())

    @override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}})
    def test_remote_conflicts(self):
        from django.core.files.base import ContentFile

        default_storage.save("shared.jpg", ContentFile(b"original"))
        default_storage.save("unrelated.jpg", ContentFile(b"keep"))
        with patch.object(default_storage, "save") as save, patch.object(default_storage, "delete") as delete:
            self.assertIn("Overwritten: 1 (shared.jpg)", import_archive(self.archive, check=True))
            with self.assertRaisesMessage(CommandError, "--replace"):
                import_archive(self.archive)
            save.assert_not_called()
            delete.assert_not_called()
        import_archive(self.archive, replace=True)
        self.assertEqual(default_storage.open("shared.jpg").read(), b"backup")
        self.assertEqual(default_storage.open("unrelated.jpg").read(), b"keep")


    def test_swap_failure(self):
        import os

        original = self.media / "original.jpg"
        original.write_bytes(b"original")
        move = os.replace

        def interrupted(src, dst):
            if Path(dst) == self.media and Path(src).name == "media":
                raise OSError("swap interrupted")
            return move(src, dst)

        with patch("os.replace", side_effect=interrupted), self.assertRaisesMessage(OSError, "interrupted"):
            import_archive(self.archive, replace=True)
        self.assertEqual(original.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob("blog-recovery-*")))
        self.assertFalse(ArticleModel.objects.exists())

    def test_local_rollback(self):
        import os

        (self.media / "original.jpg").write_bytes(b"original")
        move = os.replace

        def unavailable(src, dst):
            if Path(dst) == self.media:
                raise OSError("target busy")
            return move(src, dst)

        with patch("os.replace", side_effect=unavailable), self.assertRaisesMessage(CommandError, "target busy") as error:
            import_archive(self.archive, replace=True)
        recovery, = self.root.glob("blog-recovery-*")
        self.assertIn(str(recovery), str(error.exception))
        self.assertEqual((recovery / "previous-media/original.jpg").read_bytes(), b"original")
        self.assertFalse(ArticleModel.objects.exists())

    @override_settings(STORAGES={"default": {"BACKEND": "django.core.files.storage.InMemoryStorage"}})
    def test_remote_rollback(self):
        from django.core.files.base import ContentFile

        for name in ("new.jpg", "shared.jpg"):
            default_storage.save(name, ContentFile(b"before"))
        save = default_storage.save

        def unavailable(name, *args, **kwargs):
            if name == "shared.jpg":
                raise OSError("service unavailable")
            return save(name, *args, **kwargs)

        with patch.object(default_storage, "save", side_effect=unavailable):
            with self.assertRaisesMessage(CommandError, "shared.jpg") as error:
                import_archive(self.archive, replace=True)
        recovery, = self.root.glob("blog-recovery-*")
        self.assertIn(str(recovery), str(error.exception))
        self.assertEqual((recovery / "shared.jpg").read_bytes(), b"before")
        # Rollback must still try earlier keys after one write fails.
        self.assertEqual(default_storage.open("new.jpg").read(), b"before")
        self.assertFalse(ArticleModel.objects.exists())

    def test_mount_point(self):
        with patch.object(Path, "is_mount", return_value=True):
            for options in ({"check": True}, {"replace": True}):
                with self.assertRaisesMessage(CommandError, "mount point"):
                    import_archive(self.archive, **options)
        self.assertFalse(ArticleModel.objects.exists())

    def test_cache_retry(self):
        with patch("blog.services.backup.refresh_cache", side_effect=ConnectionError("offline")):
            with self.assertRaisesMessage(CommandError, "Restore committed") as error:
                call_command("import_blog", str(self.archive), replace=True, stdout=StringIO())
        self.assertEqual(error.exception.returncode, 2)
        self.assertIn("refresh_blog_cache", str(error.exception))
        self.assertEqual((self.media / "new.jpg").read_bytes(), b"new")
        article = ArticleModel.objects.get()
        article.title = "After restore"
        article.save()
        with patch("blog.services.archive_media.cache.delete_many", side_effect=ConnectionError("offline")):
            with self.assertRaisesMessage(CommandError, "Cache refresh failed"):
                call_command("refresh_blog_cache", stdout=StringIO())
        with patch("blog.cache_utils.invalidate_content_caches") as invalidate:
            call_command("refresh_blog_cache", stdout=StringIO())
            invalidate.assert_called_once()
        article.refresh_from_db()
        self.assertEqual(article.title, "After restore")


    def test_compose_paths(self):
        root = Path(__file__).resolve().parents[2]
        compose = (root / "compose.yaml").read_text(encoding="utf-8")
        nginx = (root / "deploy/nginx.docker.conf").read_text(encoding="utf-8")
        mount = "/srv/django-redefine-blog/media"
        self.assertIn(f"MEDIA_ROOT: {mount}/uploads", compose)
        self.assertIn(f"media_data:{mount}\n", compose)
        self.assertIn(f"media_data:{mount}:ro", compose)
        self.assertIn(f"alias {mount}/uploads/;", nginx)
