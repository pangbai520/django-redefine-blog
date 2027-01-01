import hashlib
import json
import os
import re
import tempfile
import zipfile
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from django.conf import settings
from django.contrib.staticfiles import finders
from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ..models import ArticleModel, Comment, CommentImage, SiteConfiguration
from ..services.backup import export_archive, import_archive

User = get_user_model()


def make_png():
    payload = BytesIO()
    Image.new("RGB", (2, 2), "white").save(payload, format="PNG")
    return payload.getvalue()


class LaunchReadinessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.site = SiteConfiguration.objects.create(
            config_name="Launch",
            site_name="Launch Blog",
            is_active=True,
            comment_system="internal",
            comment_enabled=True,
        )

    def test_vendor_override(self):
        vendor_root = (settings.BASE_DIR / "vendor_static").resolve()
        assets = {
            "mdeditor/js/jquery.min.js": "jQuery v3.7.1",
            "mdeditor/js/lib/codemirror/codemirror.min.js": "CodeMirror v5.65.21",
            "mdeditor/js/lib/codemirror/modes.min.js": "CodeMirror modes v5.65.21",
            "mdeditor/js/lib/codemirror/addons.min.js": "CodeMirror addons v5.65.21",
            "mdeditor/js/lib/jquery.flowchart.min.js": "window.django&&window.django.jQuery",
            "mdeditor/js/lib/sequence-diagram.min.js": "window.django&&window.django.jQuery",
        }

        for asset, marker in assets.items():
            with self.subTest(asset=asset):
                found = Path(finders.find(asset)).resolve()
                self.assertTrue(found.is_relative_to(vendor_root))
                self.assertIn(marker, found.read_text(encoding="utf-8"))

    def test_health_caching(self):
        response = self.client.get(reverse("health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})
        self.assertIn("no-cache", response.headers["Cache-Control"])

    @override_settings(
        DEBUG=False, ALLOWED_HOSTS=["example.com"], SECURE_SSL_REDIRECT=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    )
    def test_health_probes(self):
        headers = {"HTTP_HOST": "example.com", "HTTP_X_FORWARDED_PROTO": "https"}
        for method in (self.client.get, self.client.head):
            self.assertEqual(method(reverse("health"), **headers).status_code, 200)
        self.assertEqual(self.client.post(reverse("health"), **headers).status_code, 405)
        with self.assertLogs("django.security.DisallowedHost", level="ERROR"):
            headers["HTTP_HOST"] = "unlisted.example"
            self.assertEqual(self.client.get(reverse("health"), **headers).status_code, 400)

    def test_systemd_paths(self):
        root = settings.BASE_DIR
        doc = (root / "DEPLOYMENT.md").read_text(encoding="utf-8")
        venv = re.search(r"python3 -m venv (\S+)", doc)[1]
        for unit in ("django-redefine-blog.service", "django-redefine-blog-backup.service"):
            text = (root / "deploy" / unit).read_text(encoding="utf-8")
            directory = re.search(r"^WorkingDirectory=(.+)$", text, re.M)[1]
            executables = re.findall(r"^ExecStart=(\S+)", text, re.M)
            self.assertTrue(executables)
            for executable in executables:
                self.assertTrue(executable.startswith(f"{directory}/{venv}/bin/"), executable)

    def test_demo_filter(self):
        patterns = apps.get_app_config("staticfiles").ignore_patterns
        self.assertIn(
            "mdeditor/js/lib/codemirror/mode/*/*.html",
            patterns,
        )

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_password_addresses(self):
        user = User.objects.create_user(
            "reader", email="reader@example.com", password="old-password-for-tests"
        )
        known = self.client.post(reverse("password_reset"), {"email": user.email})
        unknown = self.client.post(
            reverse("password_reset"), {"email": "missing@example.com"}
        )
        self.assertRedirects(known, reverse("password_reset_done"))
        self.assertRedirects(unknown, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        reset_path = re.search(
            r"https?://[^/]+(/comments/password-reset/[^\s]+)", mail.outbox[0].body
        ).group(1)
        confirm = self.client.get(reset_path, follow=True)
        changed = self.client.post(
            confirm.redirect_chain[-1][0] if confirm.redirect_chain else reset_path,
            {
                "new_password1": "new-password-for-tests",
                "new_password2": "new-password-for-tests",
            },
        )
        self.assertRedirects(changed, reverse("password_reset_complete"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("new-password-for-tests"))

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_password_limited(self):
        for _ in range(5):
            self.assertEqual(
                self.client.post(
                    reverse("password_reset"), {"email": "nobody@example.com"}
                ).status_code,
                302,
            )
        self.assertEqual(
            self.client.post(
                reverse("password_reset"), {"email": "nobody@example.com"}
            ).status_code,
            429,
        )

    def test_image_storage(self):
        user = User.objects.create_user("uploader", password="password-for-tests")
        self.client.force_login(user)
        image_bytes = BytesIO()
        Image.new("RGB", (2, 2), "white").save(image_bytes, format="PNG")
        upload = SimpleUploadedFile(
            "large.png", image_bytes.getvalue(), content_type="image/png"
        )
        with override_settings(COMMENT_UPLOAD_MAX_DIMENSION=1):
            response = self.client.post(reverse("comment_upload"), {"image": upload})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(CommentImage.objects.count(), 0)

    def test_orphan_deletion(self):
        user = User.objects.create_user("cleanup", password="password-for-tests")
        with (
            tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as media_root,
            override_settings(MEDIA_ROOT=media_root),
        ):
            upload = CommentImage.objects.create(uploader=user)
            upload.image.save("orphan.png", ContentFile(b"orphan"), save=True)
            CommentImage.objects.filter(pk=upload.pk).update(
                created_at=timezone.now() - timedelta(days=2)
            )
            output = StringIO()
            call_command("cleanup_orphan_uploads", dry_run=True, stdout=output)
            self.assertTrue(CommentImage.objects.filter(pk=upload.pk).exists())
            with self.captureOnCommitCallbacks(execute=True):
                call_command("cleanup_orphan_uploads", stdout=output)
            self.assertFalse(CommentImage.objects.filter(pk=upload.pk).exists())
            self.assertFalse(Path(media_root, "comment-images", "orphan.png").exists())

    def test_deleting_file(self):
        user = User.objects.create_user("image-author", password="password-for-tests")
        article = ArticleModel.objects.create(
            title="Image cleanup", content="Body", is_published=True
        )
        comment = Comment.objects.create(article=article, author=user, content="Image")
        with (
            tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as media_root,
            override_settings(MEDIA_ROOT=media_root),
        ):
            upload = CommentImage.objects.create(uploader=user, comment=comment)
            upload.image.save("attached.png", ContentFile(b"attached"), save=True)
            path = Path(upload.image.path)
            self.assertTrue(path.exists())
            with self.captureOnCommitCallbacks(execute=True):
                comment.delete()
            self.assertFalse(path.exists())

    def test_backup_archive(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as backup_dir:
            call_command("backup_blog", directory=backup_dir, keep=2, stdout=StringIO())
            backups = list(Path(backup_dir).glob("blog-backup-*.zip"))
            self.assertEqual(len(backups), 1)
            self.assertGreater(backups[0].stat().st_size, 0)


class PortableRestoreTests(TransactionTestCase):
    def test_guest_archive(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=Path(folder, "media")):
            combinations = [(False, True), (False, False), (True, True), (True, False)]
            for n, (_, allowed) in enumerate(combinations):
                SiteConfiguration.objects.create(config_name=f"Site {n}", comment_allow_guest=allowed)
            path = Path(folder, "legacy.zip")
            manifest = export_archive(path)
            with zipfile.ZipFile(path) as backup:
                rows = json.loads(backup.read("data.json"))
            for row in rows:
                if row["model"] == "blog.siteconfiguration":
                    fields = row["fields"]
                    index = int(fields["config_name"].split()[-1])
                    fields["comment_require_login"] = combinations[index][0]
            payload = json.dumps(rows).encode()
            manifest["data_sha256"] = hashlib.sha256(payload).hexdigest()
            with zipfile.ZipFile(path, "w") as backup:
                backup.writestr("manifest.json", json.dumps(manifest))
                backup.writestr("data.json", payload)

            import_archive(path, replace=True)
            allowed = SiteConfiguration.objects.filter(comment_allow_guest=True)
            self.assertEqual(list(allowed.values_list("config_name", flat=True)), ["Site 0"])

    def test_legacy_slug(self):
        # Django loads archive records with raw=True and skips AutoSlugField.
        article = ArticleModel(title="🎉", content="Body", slug="")
        article.save_base(raw=True)
        article.refresh_from_db()
        self.assertTrue(article.slug)
        self.assertIn(article.slug, article.get_absolute_url())

    def test_shared_images(self):
        def photo(color):
            data = BytesIO()
            Image.new("RGB", (3, 3), color).save(data, "PNG")
            return SimpleUploadedFile("photo.png", data.getvalue(), "image/png")

        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=Path(folder, "media")):
            site = SiteConfiguration.objects.create(light_image=photo("red"))
            first = ArticleModel.objects.create(title="First", cover=photo("red"), banner=photo("red"))
            second = ArticleModel.objects.create(title="Second", cover=photo("red"))
            self.assertEqual(first.cover.name, second.cover.name)
            self.assertEqual(first.banner.name, site.light_image.name)
            cover, banner = Path(second.cover.path), Path(site.light_image.path)
            for path in (cover, banner):
                os.utime(path, (1_600_000_000, 1_600_000_000))

            first.cover = photo("blue")
            first.save()
            self.assertTrue(cover.is_file())
            first.cover = photo("red")
            first.save()
            first.delete()
            call_command("cleanup_orphan_uploads", stdout=StringIO())
            self.assertTrue(cover.is_file())
            self.assertTrue(banner.is_file())
            export_archive(Path(folder, "shared.zip"))

            second.delete()
            call_command("cleanup_orphan_uploads", stdout=StringIO())
            self.assertFalse(cover.exists())
            self.assertTrue(banner.is_file())

    def test_replace_file(self):
        with (
            tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as temporary,
            override_settings(MEDIA_ROOT=Path(temporary, "media")),
        ):
            media_root = Path(settings.MEDIA_ROOT)
            site = SiteConfiguration.objects.create(
                config_name="Portable",
                site_name="Before backup",
                is_active=True,
            )
            original = make_png()
            site.site_logo.save("same-name.png", ContentFile(original), save=True)
            archive = Path(temporary, "backup.zip")
            export_archive(archive)

            site.site_name = "Changed after backup"
            site.save(update_fields=["site_name"])
            logo_path = media_root / site.site_logo.name
            logo_path.write_bytes(b"changed")

            import_archive(archive, replace=True)

            restored = SiteConfiguration.objects.get(config_name="Portable")
            self.assertEqual(restored.site_name, "Before backup")
            self.assertEqual(
                (media_root / restored.site_logo.name).read_bytes(),
                original,
            )

    def test_media_database(self):
        with (
            tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as temporary,
            override_settings(MEDIA_ROOT=Path(temporary, "media")),
        ):
            site = SiteConfiguration.objects.create(
                config_name="Portable",
                site_name="Before backup",
                is_active=True,
            )
            archive = Path(temporary, "backup.zip")
            export_archive(archive)
            site.site_name = "Must survive failed restore"
            site.save(update_fields=["site_name"])

            with (
                patch(
                    "blog.services.backup._extract_media",
                    side_effect=OSError("disk full"),
                ),
                self.assertRaisesMessage(
                    CommandError, "The archive could not be read completely."
                ),
            ):
                import_archive(archive, replace=True)

            site.refresh_from_db()
            self.assertEqual(site.site_name, "Must survive failed restore")

    def test_media_database2(self):
        with (
            tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as temporary,
            override_settings(MEDIA_ROOT=Path(temporary, "media")),
        ):
            site = SiteConfiguration.objects.create(
                config_name="Portable",
                site_name="Before backup",
                is_active=True,
            )
            archive = Path(temporary, "backup.zip")
            export_archive(archive)
            site.site_name = "Must survive failed swap"
            site.save(update_fields=["site_name"])

            with (
                patch(
                    "blog.services.backup._swap_media",
                    side_effect=OSError("swap failed"),
                ),
                self.assertRaises(OSError),
            ):
                import_archive(archive, replace=True)

            site.refresh_from_db()
            self.assertEqual(site.site_name, "Must survive failed swap")

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        }
    )
    def test_remote_roundtrip(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as temporary:
            site = SiteConfiguration.objects.create(
                config_name="Remote portable",
                site_name="Before backup",
                is_active=True,
            )
            site.site_logo.save("remote.png", ContentFile(make_png()), save=True)
            stored_name = site.site_logo.name
            archive = Path(temporary, "remote-backup.zip")

            export_archive(archive)
            with zipfile.ZipFile(archive) as exported:
                self.assertIn("media/" + stored_name, exported.namelist())

            site.site_name = "Changed"
            site.save(update_fields=["site_name"])
            default_storage.delete(stored_name)
            default_storage.save(stored_name, ContentFile(b"changed"))

            import_archive(archive, replace=True)

            restored = SiteConfiguration.objects.get(config_name="Remote portable")
            self.assertEqual(restored.site_name, "Before backup")
            with default_storage.open(stored_name, "rb") as handle:
                self.assertEqual(handle.read(), make_png())


class MediaStorageCommandTests(TestCase):
    def test_migrate_versions(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder, "source")
            path = source / "audio" / "track.mp3"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"ID3 test audio")
            link = "[Audio](/resources/audio/track.mp3?v=1#start)"
            article = ArticleModel.objects.create(
                title="Audio", is_published=True, content=link, excerpt=link,
            )
            article.content = "Changed " + link
            article.save()
            base = "https://cdn.example.com"
            with override_settings(MEDIA_ROOT=Path(folder, "target"), MEDIA_URL=base + "/",
                                   MEDIA_PUBLIC_BASE_URL=base):
                args = {"source": str(source), "delete_local": True, "stdout": StringIO()}
                with self.assertRaisesMessage(CommandError, "local media URL"):
                    call_command("migrate_media_storage", skip_url_rewrite=True, **args)
                self.assertTrue(path.exists())
                call_command("migrate_media_storage", dry_run=True, **args)
                self.assertTrue(path.exists())
                self.assertEqual(article.revisions.get().excerpt, link)
                call_command("migrate_media_storage", **args)
                self.assertFalse(path.exists())
                article.refresh_from_db()
                new = link.replace("/resources", base)
                for row in (article, article.revisions.get()):
                    self.assertIn(new, row.content)
                    self.assertEqual(row.excerpt, new)
                self.assertEqual(article.search_document.excerpt, new)

    def test_unmapped_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder, "source")
            source.mkdir()
            path = source / "track.mp3"
            path.write_bytes(b"audio")
            link = "[Audio](/resources/track.mp3)"
            article = ArticleModel.objects.create(title="Audio", content=link)
            article.revisions.create(title="Old", excerpt="/resources/missing.mp3", content="")
            with override_settings(MEDIA_ROOT=Path(folder, "target"), MEDIA_URL="https://cdn.example/",
                                   MEDIA_PUBLIC_BASE_URL="https://cdn.example"):
                with self.assertRaisesMessage(CommandError, "ArticleRevision"):
                    call_command("migrate_media_storage", source=str(source), delete_local=True)
            article.refresh_from_db()
            self.assertEqual(article.content, link)
            self.assertTrue(path.exists())


    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        },
        MEDIA_PUBLIC_BASE_URL="https://media.example.com",
        MEDIA_URL="https://media.example.com/",
    )
    def test_media_migration(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as source:
            path = Path(source, "audio", "track.mp3")
            path.parent.mkdir()
            path.write_bytes(b"ID3 test audio")
            cover_data = make_png()
            old_cover = "cover/private-original-name.png"
            cover_path = Path(source, old_cover)
            cover_path.parent.mkdir()
            cover_path.write_bytes(cover_data)
            new_cover = (
                "cover/" + hashlib.sha256(cover_data).hexdigest() + ".png"
            )

            article = ArticleModel.objects.create(
                title="Legacy media",
                cover=old_cover,
                content=(
                    "[Local](/resources/audio/track.mp3) "
                    "[Missing](/resources/audio/missing.mp3) "
                    "[External](https://other.example/resources/audio/track.mp3)"
                ),
            )
            comment = Comment.objects.create(
                article=article,
                content="[Audio](/resources/audio/track.mp3)",
            )
            call_command(
                "migrate_media_storage",
                source=source,
                stdout=StringIO(),
            )

            self.assertTrue(default_storage.exists("audio/track.mp3"))
            self.assertTrue(default_storage.exists(new_cover))
            self.assertFalse(default_storage.exists(old_cover))
            self.assertTrue(Path(source, new_cover).exists())
            with default_storage.open("audio/track.mp3", "rb") as handle:
                self.assertEqual(handle.read(), b"ID3 test audio")
            article.refresh_from_db()
            self.assertEqual(article.cover.name, new_cover)
            self.assertIn(
                "https://media.example.com/audio/track.mp3",
                article.content,
            )
            self.assertIn(
                "https://other.example/resources/audio/track.mp3",
                article.content,
            )
            self.assertIn("/resources/audio/missing.mp3", article.content)
            comment.refresh_from_db()
            self.assertIn(
                "https://media.example.com/audio/track.mp3",
                comment.content,
            )

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        },
        MEDIA_PUBLIC_BASE_URL="https://media.example.com",
        MEDIA_URL="https://media.example.com/",
    )
    def test_dry_run(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as source:
            path = Path(source, "content-images", "draft-original.png")
            path.parent.mkdir()
            draft_data = make_png()
            path.write_bytes(draft_data)
            hashed_name = (
                "content-images/"
                + hashlib.sha256(draft_data).hexdigest()
                + ".png"
            )
            article = ArticleModel.objects.create(
                title="Dry run",
                content="![](/resources/content-images/draft-original.png)",
            )
            call_command(
                "migrate_media_storage",
                source=source,
                dry_run=True,
                stdout=StringIO(),
            )
            article.refresh_from_db()
            self.assertIn(
                "/resources/content-images/draft-original.png",
                article.content,
            )
            self.assertFalse(default_storage.exists(hashed_name))

    def test_hashed_names(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                image_data = make_png()
                site = SiteConfiguration.objects.create(
                    config_name="Hashed upload",
                    site_name="Hashed upload",
                    site_logo=SimpleUploadedFile(
                        "private-original-name.png",
                        image_data,
                        content_type="image/png",
                    ),
                )
                self.assertRegex(
                    site.site_logo.name,
                    r"^logo/[0-9a-f]{64}\.png$",
                )
                article = ArticleModel.objects.create(
                    title="Hashed cover",
                    cover=SimpleUploadedFile(
                        "博客图片模板.png",
                        image_data,
                        content_type="image/png",
                    ),
                )
                duplicate = ArticleModel.objects.create(
                    title="Duplicate cover",
                    cover=SimpleUploadedFile(
                        "another-name.png",
                        image_data,
                        content_type="image/png",
                    ),
                )
                self.assertRegex(
                    article.cover.name,
                    r"^cover/[0-9a-f]{64}\.png$",
                )
                self.assertEqual(duplicate.cover.name, article.cover.name)
                user = User.objects.create_user(
                    "hashed-avatar",
                    password="password-for-tests",
                )
                user.profile.avatar = SimpleUploadedFile(
                    "private-avatar-name.png",
                    make_png(),
                    content_type="image/png",
                )
                user.profile.save(update_fields=("avatar",))
                self.assertRegex(
                    user.profile.avatar.name,
                    rf"^user-avatars/{user.pk}/[0-9a-f]{{64}}\.png$",
                )

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            },
        },
        MEDIA_MANAGED_PREFIXES=["content-images"],
    )
    def test_storage_cleanup(self):
        default_storage.save("content-images/untracked.png", ContentFile(b"old"))
        old_time = timezone.now() - timedelta(days=4)
        with patch.object(default_storage, "get_modified_time", return_value=old_time):
            call_command("cleanup_orphan_uploads", stdout=StringIO())
        self.assertFalse(default_storage.exists("content-images/untracked.png"))
