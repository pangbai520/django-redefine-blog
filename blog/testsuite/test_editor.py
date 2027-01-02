import importlib
import tempfile
import uuid
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.templatetags.static import static
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from blog.models import (
    ArticleModel,
    EditorImage,
    EditorImageFolder,
    EditorImageLease,
    EditorImageRef,
)

User = get_user_model()


def valid_png():
    payload = BytesIO()
    Image.new("RGB", (8, 8), "#a31f34").save(payload, format="PNG")
    return SimpleUploadedFile(
        "article.png", payload.getvalue(), content_type="image/png"
    )


def renamed_jpeg():
    payload = BytesIO()
    exif = Image.Exif()
    exif[0x010E] = "private camera note"
    Image.new("RGB", (8, 8), "#a31f34").save(
        payload,
        format="JPEG",
        exif=exif,
    )
    return SimpleUploadedFile(
        "renamed.png",
        payload.getvalue(),
        content_type="image/png",
    )


class EditorUploadSecurityTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)

    def _csrf_token(self):
        response = self.client.get(reverse("admin:index"))
        self.assertEqual(response.status_code, 200)
        return self.client.cookies[settings.CSRF_COOKIE_NAME].value

    def test_anonymous_file(self):
        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
            )

        self.assertEqual(response.status_code, 403)

    def test_staff_rejected(self):
        user = User.objects.create_user(
            "limited-staff",
            password="A-strong-password-123",
            is_staff=True,
        )
        self.client.force_login(user)
        token = self._csrf_token()

        response = self.client.post(
            reverse("mdeditor_upload"),
            {"editormd-image-file": valid_png()},
            HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["success"], 0)

    def test_superuser_image(self):
        user = User.objects.create_superuser(
            "editor-owner",
            email="owner@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
                HTTP_X_CSRFTOKEN=token,
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["success"], 1)
        self.assertIn("/content-images/", response.json()["url"])
        self.assertTrue(response.json()["url"].endswith(".png"))
        self.assertTrue(response.json()["id"])
        self.assertEqual(EditorImage.objects.count(), 1)
        self.assertEqual(response.headers["X-Frame-Options"], "SAMEORIGIN")

    def test_image_normalize(self):
        user = User.objects.create_superuser(
            "format-editor",
            email="format@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": renamed_jpeg()},
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()["url"].endswith(".jpg"))
            stored = EditorImage.objects.get()
            with Image.open(Path(media_root, stored.image.name)) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertFalse(image.getexif())

    def test_storage_log(self):
        user = User.objects.create_superuser(
            "storage-error-editor",
            email="storage-error@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with patch(
            "blog.editor_views.store_image",
            side_effect=PermissionError("media is read-only"),
        ), self.assertLogs("blog.editor_views", level="ERROR") as logs:
            response = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
                HTTP_X_CSRFTOKEN=token,
            )

        self.assertEqual(response.status_code, 500)
        self.assertIn("Failed to store editor image", logs.output[0])

    def test_image_folders(self):
        user = User.objects.create_superuser(
            "folder-editor",
            email="folder-editor@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        created = self.client.post(
            reverse("mdeditor_image_folder_create"),
            {"name": "Article covers"},
            HTTP_X_CSRFTOKEN=token,
        )
        self.assertEqual(created.status_code, 201)
        folder_id = created.json()["id"]

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            uploaded = self.client.post(
                reverse("mdeditor_upload"),
                {
                    "editormd-image-file": valid_png(),
                    "folder_id": str(folder_id),
                },
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(uploaded.status_code, 200)
            image = EditorImage.objects.get()
            self.assertEqual(image.folder_id, folder_id)

            listed = self.client.get(
                reverse("mdeditor_image_list"),
                {"folder": folder_id},
            )
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(listed.json()["images"][0]["id"], image.pk)

            renamed = self.client.post(
                reverse("mdeditor_image_folder_rename", args=(folder_id,)),
                {"name": "Screenshots"},
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(renamed.status_code, 200)
            self.assertEqual(
                EditorImageFolder.objects.get(pk=folder_id).name,
                "Screenshots",
            )

            moved = self.client.post(
                reverse("mdeditor_image_move", args=(image.pk,)),
                {"folder_id": ""},
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(moved.status_code, 200)
            image.refresh_from_db()
            self.assertIsNone(image.folder_id)

            deleted = self.client.post(
                reverse("mdeditor_image_folder_delete", args=(folder_id,)),
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(deleted.status_code, 200)
            self.assertTrue(EditorImage.objects.filter(pk=image.pk).exists())

    def test_fake_rejected(self):
        user = User.objects.create_superuser(
            "editor-owner",
            email="owner@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        response = self.client.post(
            reverse("mdeditor_upload"),
            {
                "editormd-image-file": SimpleUploadedFile(
                    "fake.png",
                    b"not-an-image",
                    content_type="image/png",
                )
            },
            HTTP_X_CSRFTOKEN=token,
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["success"], 0)

    def test_identical_file(self):
        user = User.objects.create_superuser(
            "dedupe-editor",
            email="editor@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            first = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
                HTTP_X_CSRFTOKEN=token,
            )
            second = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
                HTTP_X_CSRFTOKEN=token,
            )

            self.assertEqual(first.json()["url"], second.json()["url"])
            self.assertEqual(
                len(list(Path(media_root, "content-images").glob("*.png"))), 1
            )
            self.assertEqual(EditorImage.objects.count(), 1)

    def test_draft_cleanup(self):
        user = User.objects.create_superuser(
            "draft-editor",
            email="draft@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()
        first_draft = uuid.uuid4()
        second_draft = uuid.uuid4()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            for draft_id in (first_draft, second_draft):
                response = self.client.post(
                    reverse("mdeditor_upload"),
                    {
                        "editormd-image-file": valid_png(),
                        "draft_id": str(draft_id),
                    },
                    HTTP_X_CSRFTOKEN=token,
                )
                self.assertEqual(response.status_code, 200)

            image = EditorImage.objects.get()
            self.assertEqual(EditorImageLease.objects.filter(image=image).count(), 2)
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    reverse("mdeditor_image_abandon"),
                    {"draft_id": str(first_draft)},
                    HTTP_X_CSRFTOKEN=token,
                )
            self.assertTrue(EditorImage.objects.filter(pk=image.pk).exists())

            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("mdeditor_image_abandon"),
                    {"draft_id": str(second_draft)},
                    HTTP_X_CSRFTOKEN=token,
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["deleted"], 1)
            self.assertFalse(EditorImage.objects.filter(pk=image.pk).exists())
            self.assertFalse(Path(media_root, image.image.name).exists())

    def test_saved_image(self):
        user = User.objects.create_superuser(
            "saved-draft-editor",
            email="saved-draft@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()
        draft_id = uuid.uuid4()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            uploaded = self.client.post(
                reverse("mdeditor_upload"),
                {
                    "editormd-image-file": valid_png(),
                    "draft_id": str(draft_id),
                },
                HTTP_X_CSRFTOKEN=token,
            )
            image = EditorImage.objects.get()
            ArticleModel.objects.create(
                title="Saved article image",
                content=f"![Saved]({uploaded.json()['url']})",
            )
            response = self.client.post(
                reverse("mdeditor_image_abandon"),
                {"draft_id": str(draft_id)},
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["deleted"], 0)
            self.assertTrue(EditorImage.objects.filter(pk=image.pk).exists())
            self.assertFalse(EditorImageLease.objects.filter(image=image).exists())

    def test_library_reuse(self):
        user = User.objects.create_superuser(
            "library-editor",
            email="library@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            uploaded = self.client.post(
                reverse("mdeditor_upload"),
                {"editormd-image-file": valid_png()},
                HTTP_X_CSRFTOKEN=token,
            )
            image_url = uploaded.json()["url"]
            image = EditorImage.objects.get()
            article = ArticleModel.objects.create(
                title="Image reference",
                content=f"![Article image]({image_url})",
            )
            self.assertTrue(
                EditorImageRef.objects.filter(
                    image=image,
                    target_type=EditorImageRef.ARTICLE,
                    target_id=article.pk,
                ).exists()
            )

            library = self.client.get(reverse("mdeditor_image_list"))
            self.assertEqual(library.status_code, 200)
            self.assertEqual(library.json()["images"][0]["ref_count"], 1)
            self.assertFalse(library.json()["images"][0]["deletable"])
            blocked = self.client.post(
                reverse("mdeditor_image_delete", args=(image.pk,)),
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(blocked.status_code, 409)

            article.content = "No image"
            article.save(update_fields=("content",))
            self.assertFalse(EditorImageRef.objects.filter(image=image).exists())
            with self.captureOnCommitCallbacks(execute=True):
                deleted = self.client.post(
                    reverse("mdeditor_image_delete", args=(image.pk,)),
                    HTTP_X_CSRFTOKEN=token,
                )
            self.assertEqual(deleted.status_code, 200)
            self.assertFalse(EditorImage.objects.filter(pk=image.pk).exists())
            self.assertFalse(Path(media_root, image.image.name).exists())

    def test_library_delete(self):
        user = User.objects.create_superuser(
            "draft-delete-editor",
            email="draft-delete@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()
        draft_id = uuid.uuid4()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            uploaded = self.client.post(
                reverse("mdeditor_upload"),
                {
                    "editormd-image-file": valid_png(),
                    "draft_id": str(draft_id),
                },
                HTTP_X_CSRFTOKEN=token,
            )
            self.assertEqual(uploaded.status_code, 200)
            image = EditorImage.objects.get()
            image_path = Path(media_root, image.image.name)
            self.assertTrue(EditorImageLease.objects.filter(image=image).exists())

            library = self.client.get(reverse("mdeditor_image_list"))
            self.assertFalse(library.json()["images"][0]["deletable"])
            blocked = self.client.post(reverse("mdeditor_image_delete", args=(image.pk,)), HTTP_X_CSRFTOKEN=token)
            self.assertEqual(blocked.status_code, 409)
            self.assertTrue(image_path.exists())
            EditorImageLease.objects.filter(image=image).delete()

            with self.captureOnCommitCallbacks(execute=True):
                deleted = self.client.post(
                    reverse("mdeditor_image_delete", args=(image.pk,)),
                    HTTP_X_CSRFTOKEN=token,
                )
            self.assertEqual(deleted.status_code, 200)
            self.assertFalse(EditorImage.objects.filter(pk=image.pk).exists())
            self.assertFalse(EditorImageLease.objects.filter(image_id=image.pk).exists())
            self.assertFalse(image_path.exists())

    def test_orphan_cleanup(self):
        user = User.objects.create_superuser(
            "cleanup-editor",
            email="cleanup@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(user)
        token = self._csrf_token()

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            draft_id = uuid.uuid4()
            self.client.post(
                reverse("mdeditor_upload"),
                {
                    "editormd-image-file": valid_png(),
                    "draft_id": str(draft_id),
                },
                HTTP_X_CSRFTOKEN=token,
            )
            image = EditorImage.objects.get()
            path = Path(media_root, image.image.name)
            two_days_ago = timezone.now() - timedelta(days=2)
            EditorImage.objects.filter(pk=image.pk).update(created_at=two_days_ago)
            EditorImageLease.objects.filter(image=image).update(
                created_at=two_days_ago
            )
            call_command("cleanup_orphan_uploads")
            self.assertTrue(EditorImage.objects.filter(pk=image.pk).exists())

            four_days_ago = timezone.now() - timedelta(days=4)
            EditorImage.objects.filter(pk=image.pk).update(created_at=four_days_ago)
            EditorImageLease.objects.filter(image=image).update(
                created_at=four_days_ago
            )
            with self.captureOnCommitCallbacks(execute=True):
                call_command("cleanup_orphan_uploads")
            self.assertFalse(EditorImage.objects.filter(pk=image.pk).exists())
            self.assertFalse(path.exists())

    def test_library_permission(self):
        user = User.objects.create_user(
            "library-reader",
            password="A-strong-password-123",
            is_staff=True,
        )
        self.client.force_login(user)
        self.assertEqual(
            self.client.get(reverse("mdeditor_image_list")).status_code,
            403,
        )


class MarkdownPreviewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            "preview-editor",
            email="preview@example.com",
            password="A-strong-password-123",
        )
        self.client.force_login(self.user)

    @override_settings(ALLOWED_HOSTS=["testserver"])
    def test_renders_article(self):
        response = self.client.post(
            reverse("mdeditor_preview"),
            {
                "content": (
                    "# Preview\n\n"
                    "<font color=FF3030>red</font>\n\n"
                    "{% notel cyan fa-magnifying-glass Wiki %}\n"
                    "Note body\n"
                    "{% endnotel %}\n\n"
                    "[Link](https://example.com)\n\n"
                    "![Image](/resources/example.png)\n\n"
                    "<script>alert(1)</script>"
                ),
                "mode": "article",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<h1 id="preview">')
        self.assertContains(response, '<font color="FF3030">red</font>')
        self.assertContains(response, 'class="note-large cyan"')
        self.assertNotContains(response, "{% notel")
        self.assertContains(response, 'class="link"')
        self.assertContains(response, 'data-src="/resources/example.png"')
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertNotContains(response, "<!DOCTYPE html>")
        self.assertNotContains(response, "css/style.css")
        self.assertEqual(response.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertIn("no-cache", response.headers["Cache-Control"])

    def test_wires_preview(self):
        response = self.client.get(reverse("admin:blog_articlemodel_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, static("js/admin/markdown-preview.js"))
        self.assertContains(response, "redefineMarkdownPreviewConfig")
        self.assertContains(response, "redefine-markdown-preview-assets")
        self.assertContains(response, "css/style.css")
        self.assertContains(response, "fontawesome/solid.min.css")

    def test_live_preview(self):
        script = (
            Path(settings.BASE_DIR)
            / "blog/static/js/admin/markdown-preview.js"
        ).read_text(encoding="utf-8")
        stylesheet = (
            Path(settings.BASE_DIR)
            / "blog/static/css/admin/redefine-admin.css"
        ).read_text(encoding="utf-8")
        base_template = (
            Path(settings.BASE_DIR) / "blog/templates/admin/base_site.html"
        ).read_text(encoding="utf-8")
        head_template = (
            Path(settings.BASE_DIR)
            / "blog/templates/components/header/head.html"
        ).read_text(encoding="utf-8")
        font_template = (
            Path(settings.BASE_DIR)
            / "blog/templates/components/header/content-fonts.html"
        ).read_text(encoding="utf-8")

        self.assertIn("settings.syncScrolling = false", script)
        self.assertIn('editor.cm.on("scroll"', script)
        self.assertIn("function scrollRatio", script)
        self.assertIn("attachShadow", script)
        self.assertNotIn("function localMarkdown", script)
        self.assertIn("editorFactory.fn.save", script)
        self.assertIn("requestServerPreview", script)
        self.assertIn('querySelectorAll("img[data-src]")', script)
        self.assertIn('image.setAttribute("src", source)', script)
        self.assertIn('image.removeAttribute("lazyload")', script)
        self.assertIn('payload.set("fragment", "1")', script)
        self.assertNotIn("frame.srcdoc", script)
        self.assertIn("redefine-live-preview-ready", stylesheet)
        self.assertIn("redefine-markdown-preview-host", stylesheet)
        self.assertNotIn("@font-face", base_template)
        self.assertNotIn("@font-face", font_template)
        self.assertIn("components/header/content-fonts.html", base_template)
        self.assertIn("components/header/content-fonts.html", head_template)
        self.assertIn("site.enabled_fonts", font_template)

    def test_requires_permission(self):
        self.client.logout()
        response = self.client.post(
            reverse("mdeditor_preview"),
            {"content": "Preview"},
        )
        self.assertEqual(response.status_code, 403)

    def test_rejects_get(self):
        response = self.client.get(reverse("mdeditor_preview"))
        self.assertEqual(response.status_code, 405)

    @override_settings(MARKDOWN_PREVIEW_MAX_BYTES=5)
    def test_rejects_large(self):
        response = self.client.post(
            reverse("mdeditor_preview"),
            {"content": "123456"},
        )
        self.assertEqual(response.status_code, 400)


class ContentImageMigrationTests(TestCase):
    def test_path_migration(self):
        migration = importlib.import_module(
            "blog.migrations.0013_content_image_paths"
        )
        digest = "a" * 64
        old_name = f"editor/{digest}.png"
        new_name = f"content-images/{digest}.png"

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            default_storage.save(old_name, ContentFile(b"stored image"))
            image = EditorImage.objects.create(image=old_name, digest=digest)
            article = ArticleModel.objects.create(
                title="Legacy image path",
                content=f"![Legacy](/resources/{old_name})",
            )

            with self.captureOnCommitCallbacks(execute=True):
                migration.move_forward(apps, None)
            image.refresh_from_db()
            article.refresh_from_db()
            self.assertEqual(image.image.name, new_name)
            self.assertIn(f"/resources/{new_name}", article.content)
            self.assertTrue(default_storage.exists(new_name))
            self.assertFalse(default_storage.exists(old_name))

            with self.captureOnCommitCallbacks(execute=True):
                migration.move_backward(apps, None)
            image.refresh_from_db()
            article.refresh_from_db()
            self.assertEqual(image.image.name, old_name)
            self.assertIn(f"/resources/{old_name}", article.content)
            self.assertTrue(default_storage.exists(old_name))
            self.assertFalse(default_storage.exists(new_name))
