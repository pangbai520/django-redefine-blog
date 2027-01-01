import re
import tempfile
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from PIL import Image
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from ..cache_utils import cache_version
from ..models import ArticleModel, Comment, CommentImage, SiteConfiguration, UserProfile

User = get_user_model()


def avatar_upload(name="avatar.png", size=(32, 32), image_format="PNG"):
    payload = BytesIO()
    Image.new("RGB", size, "#a31f34").save(payload, format=image_format)
    return SimpleUploadedFile(name, payload.getvalue(), content_type="image/png")


class UserProfileTests(TestCase):
    password = "profile-password-for-tests"

    def setUp(self):
        cache.clear()
        self.site = SiteConfiguration.objects.create(
            config_name="Profile tests",
            site_name="Profile Blog",
            is_active=True,
            comment_enabled=True,
            comment_system="internal",
        )
        self.user = User.objects.create_user(
            "reader",
            email="reader@example.com",
            password=self.password,
        )

    def test_profile_user(self):
        self.assertTrue(UserProfile.objects.filter(user=self.user).exists())
        self.assertEqual(self.user.profile.resolved_display_name, "reader")

    def test_email_language(self):
        self.client.force_login(self.user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"

        self.client.get(reverse("comment_profile"))

        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.language_code, "zh-hans")

    def test_profile_sign(self):
        response = self.client.get(reverse("comment_profile"))

        self.assertRedirects(
            response,
            f"{reverse('comment_login')}?next={reverse('comment_profile')}",
            fetch_redirect_response=False,
        )

    def test_display_comments(self):
        article = ArticleModel.objects.create(
            title="Profile comment",
            slug="profile-comment",
            content="Content",
            is_published=True,
        )
        Comment.objects.create(article=article, author=self.user, content="Hello")
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "profile",
                "display_name": "Redefine Reader",
            },
        )

        self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
        payload = self.client.get(reverse("comment_list", args=[article.slug])).json()
        self.assertEqual(payload["comments"][0]["author"], "Redefine Reader")

    def test_personal_comments(self):
        article = ArticleModel.objects.create(
            title="Profile website",
            slug="profile-website",
            content="Content",
            is_published=True,
        )
        old_comment = Comment.objects.create(
            article=article,
            author=self.user,
            content="Before profile edit",
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "profile",
                "display_name": "Reader",
                "website": "https://reader.example.com/about",
            },
        )
        self.assertRedirects(response, reverse("comment_profile") + "?updated=1")

        payload = self.client.get(reverse("comment_list", args=[article.slug])).json()
        self.assertEqual(
            payload["comments"][0]["website"],
            "https://reader.example.com/about",
        )
        created = self.client.post(
            reverse("comment_create", args=[article.slug]),
            {"content": "After profile edit"},
        ).json()["comment"]
        self.assertEqual(created["website"], "https://reader.example.com/about")
        old_comment.refresh_from_db()
        self.assertEqual(old_comment.website, "")

    def test_avatar_comments(self):
        article = ArticleModel.objects.create(
            title="Avatar comment",
            slug="avatar-comment",
            content="Content",
            is_published=True,
        )
        Comment.objects.create(article=article, author=self.user, content="Hello")
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "",
                    "avatar": avatar_upload(),
                },
            )
            self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
            self.user.profile.refresh_from_db()
            self.assertTrue(Path(self.user.profile.avatar.path).exists())

            payload = self.client.get(
                reverse("comment_list", args=[article.slug])
            ).json()
            self.assertIn("/user-avatars/", payload["comments"][0]["avatar"])

    def test_avatar_server(self):
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "",
                    "avatar": avatar_upload(size=(80, 40)),
                    "avatar_crop_x": "20",
                    "avatar_crop_y": "0",
                    "avatar_crop_size": "40",
                },
            )

            self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
            self.user.profile.refresh_from_db()
            with Image.open(self.user.profile.avatar.path) as cropped:
                self.assertEqual(cropped.size, (512, 512))
                self.assertEqual(cropped.format, "WEBP")

    def test_avatar_transparency(self):
        payload = BytesIO()
        transparent = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
        transparent.paste((255, 255, 255, 255), (8, 8, 24, 24))
        transparent.save(payload, format="PNG")
        upload = SimpleUploadedFile(
            "transparent.png",
            payload.getvalue(),
            content_type="image/png",
        )
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "",
                    "avatar": upload,
                    "avatar_crop_x": "0",
                    "avatar_crop_y": "0",
                    "avatar_crop_size": "32",
                },
            )
            self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
            self.user.profile.refresh_from_db()
            with Image.open(self.user.profile.avatar.path) as cropped:
                self.assertIn("A", cropped.getbands())
                self.assertEqual(cropped.getpixel((0, 0))[3], 0)

    def test_invalid_rejected(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "profile",
                "display_name": "",
                "avatar": SimpleUploadedFile(
                    "avatar.png",
                    b"not an image",
                    content_type="image/png",
                ),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Upload a valid image.")
        self.user.profile.refresh_from_db()
        self.assertFalse(self.user.profile.avatar)

    def test_avatar_bounded(self):
        self.client.force_login(self.user)

        with override_settings(PROFILE_AVATAR_MAX_DIMENSION=16):
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "",
                    "avatar": avatar_upload(size=(32, 32)),
                },
            )

        self.assertContains(response, "Avatar dimensions are too large.")
        self.user.profile.refresh_from_db()
        self.assertFalse(self.user.profile.avatar)

    def test_current_removed(self):
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            self.user.profile.avatar = avatar_upload()
            self.user.profile.save(update_fields=("avatar",))
            avatar_path = Path(self.user.profile.avatar.path)
            self.assertTrue(avatar_path.exists())

            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    reverse("comment_profile"),
                    {
                        "action": "profile",
                        "display_name": "",
                        "remove_avatar": "on",
                    },
                )

            self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
            self.user.profile.refresh_from_db()
            self.assertFalse(self.user.profile.avatar)
            self.assertFalse(avatar_path.exists())

    def test_profile_approval(self):
        article = ArticleModel.objects.create(
            title="Profile moderation",
            slug="profile-moderation",
            content="Content",
            is_published=True,
        )
        Comment.objects.create(article=article, author=self.user, content="Hello")
        self.user.profile.display_name = "Current name"
        self.user.profile.save(update_fields=("display_name",))
        self.site.comment_profile_review_enabled = True
        self.site.save(update_fields=("comment_profile_review_enabled",))
        self.assertTrue(SiteConfiguration.get_config().comment_profile_review_enabled)
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {"action": "profile", "display_name": "Pending name"},
        )

        self.assertRedirects(response, reverse("comment_profile") + "?review=pending")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.display_name, "Current name")
        self.assertEqual(self.user.profile.pending_display_name, "Pending name")
        self.assertTrue(self.user.profile.profile_review_pending)
        payload = self.client.get(reverse("comment_list", args=[article.slug])).json()
        self.assertEqual(payload["comments"][0]["author"], "Current name")

        self.assertTrue(self.user.profile.approve_pending())
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.display_name, "Pending name")
        self.assertFalse(self.user.profile.profile_review_pending)

    def test_profile_one(self):
        self.site.comment_profile_review_enabled = True
        self.site.save(update_fields=("comment_profile_review_enabled",))
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            self.user.profile.avatar = avatar_upload("current.png")
            self.user.profile.save(update_fields=("avatar",))
            current_name = self.user.profile.avatar.name
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "reader",
                    "avatar": avatar_upload("pending.png"),
                },
            )
            self.assertRedirects(
                response, reverse("comment_profile") + "?review=pending"
            )
            self.user.profile.refresh_from_db()
            self.assertEqual(self.user.profile.avatar.name, current_name)
            self.assertTrue(self.user.profile.pending_avatar)

            with self.captureOnCommitCallbacks(execute=True):
                self.user.profile.clear_pending()
            self.user.profile.refresh_from_db()
            self.assertEqual(self.user.profile.avatar.name, current_name)
            self.assertFalse(self.user.profile.pending_avatar)
            self.assertFalse(self.user.profile.profile_review_pending)

    def test_shared_avatar(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(MEDIA_ROOT=folder):
            profile = self.user.profile
            profile.avatar = avatar_upload()
            profile.save()
            profile.stage_profile_changes(display_name="reader", avatar=avatar_upload())
            self.assertEqual(profile.avatar.name, profile.pending_avatar.name)
            with self.captureOnCommitCallbacks(execute=True):
                profile.clear_pending()
            self.assertTrue(Path(profile.avatar.path).exists())

    def test_approved_profile(self):
        self.site.comment_profile_review_enabled = True
        self.site.save(update_fields=("comment_profile_review_enabled",))
        self.client.force_login(self.user)

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse("comment_profile"),
                {
                    "action": "profile",
                    "display_name": "Reviewed reader",
                    "avatar": avatar_upload("reviewed.png"),
                },
            )
            self.assertRedirects(
                response, reverse("comment_profile") + "?review=pending"
            )
            self.user.profile.refresh_from_db()
            pending_path = Path(self.user.profile.pending_avatar.path)
            self.assertTrue(pending_path.exists())

            with self.captureOnCommitCallbacks(execute=True):
                self.assertTrue(self.user.profile.approve_pending())
            self.user.profile.refresh_from_db()
            self.assertEqual(self.user.profile.display_name, "Reviewed reader")
            self.assertTrue(Path(self.user.profile.avatar.path).exists())
            self.assertNotEqual(Path(self.user.profile.avatar.path), pending_path)
            self.assertFalse(pending_path.exists())

    def test_staff_review(self):
        self.site.comment_profile_review_enabled = True
        self.site.save(update_fields=("comment_profile_review_enabled",))
        self.user.is_staff = True
        self.user.save(update_fields=("is_staff",))
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {"action": "profile", "display_name": "Staff name"},
        )

        self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.display_name, "Staff name")
        self.assertFalse(self.user.profile.profile_review_pending)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_confirmation(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "email",
                "email": "new-reader@example.com",
                "current_password": self.password,
            },
        )

        self.assertRedirects(response, reverse("comment_profile") + "?email=pending")
        self.user.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")
        self.assertEqual(self.user.profile.pending_email, "new-reader@example.com")
        self.assertEqual(len(mail.outbox), 1)

        confirm_path = re.search(
            r"https?://[^/]+(/comments/profile/email/[^\s]+/)",
            mail.outbox[0].body,
        ).group(1)
        self.assertEqual(self.client.get(confirm_path).status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")
        confirmation = self.client.post(confirm_path)
        self.assertEqual(self.client.post(confirm_path).status_code, 400)

        self.assertEqual(confirmation.status_code, 200)
        self.user.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.email, "new-reader@example.com")
        self.assertEqual(self.user.profile.pending_email, "")

    def test_email_password(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "email",
                "email": "new-reader@example.com",
                "current_password": "wrong-password",
            },
        )

        self.assertContains(
            response,
            "Enter your current password to change your email address.",
        )
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.pending_email, "")

    @patch(
        "blog.services.mail.EmailMultiAlternatives.send",
        side_effect=ValueError("Invalid sender address"),
    )
    def test_email_error(self, send):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "email",
                "email": "new-reader@example.com",
                "current_password": self.password,
            },
        )

        self.assertEqual(response.status_code, 502)
        self.assertContains(
            response,
            "We could not send the confirmation email. Your email address was not changed.",
            status_code=502,
        )
        self.user.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")
        self.assertEqual(self.user.profile.pending_email, "")
        send.assert_called_once()

    def test_email_account(self):
        User.objects.create_user(
            "other", email="other@example.com", password=self.password
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "email",
                "email": "other@example.com",
                "current_password": self.password,
            },
        )

        self.assertContains(response, "This email address is already registered.")

    @patch("blog.account_views.send_email_change")
    def test_profile_fields(self, send_confirmation):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "profile",
                "display_name": "Avatar only",
                "email": "browser-autofill@example.com",
                "current_password": self.password,
            },
        )

        self.assertRedirects(response, reverse("comment_profile") + "?updated=1")
        self.user.refresh_from_db()
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")
        self.assertEqual(self.user.profile.pending_email, "")
        self.assertEqual(self.user.profile.display_name, "Avatar only")
        send_confirmation.assert_not_called()

    def test_superuser_author(self):
        owner = User.objects.create_superuser(
            "owner",
            email="owner@example.com",
            password=self.password,
        )
        article = ArticleModel.objects.create(
            title="Owner article",
            slug="owner-article",
            content="Content",
            is_published=True,
        )

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            owner.profile.display_name = "Blog Owner"
            owner.profile.avatar = avatar_upload("owner.png")
            owner.profile.save(update_fields=("display_name", "avatar"))

            response = self.client.get(reverse("article", args=[article.slug]))

            self.assertContains(response, "Blog Owner")
            self.assertContains(response, owner.profile.avatar.url)

    def test_owner_author(self):
        owner = User.objects.create_superuser(
            "license-owner",
            email="owner@example.com",
            password=self.password,
        )
        article = ArticleModel.objects.create(
            title="Reserved article",
            slug="reserved-article",
            content="Content",
            is_published=True,
        )
        self.site.copyright_type = "all_rights_reserved"
        self.site.save(update_fields=("copyright_type",))
        before = cache_version("content")

        owner.profile.display_name = "Named Blog Owner"
        owner.profile.save(update_fields=("display_name",))

        self.assertGreater(cache_version("content"), before)
        self.assertIn("Named Blog Owner", str(article.licence_label))

    def test_article_profile(self):
        owner = User.objects.create_superuser(
            "owner",
            email="owner@example.com",
            password=self.password,
        )
        owner.profile.display_name = "Blog Owner"
        owner.profile.save(update_fields=("display_name",))
        article = ArticleModel.objects.create(
            title="Guest article",
            slug="guest-article",
            writer="Guest Writer",
            content="Content",
            is_published=True,
        )

        response = self.client.get(reverse("article", args=[article.slug]))

        self.assertContains(response, "Guest Writer")
        self.assertContains(response, "Blog Owner")

    def test_invalid_rejected2(self):
        response = self.client.get(
            reverse("comment_profile_email_confirm", args=["not-a-valid-token"])
        )

        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")

    def test_profile_form(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("comment_profile"))

        self.assertContains(response, 'class="page-title-header profile-heading-title"')
        self.assertNotContains(response, "fa-solid fa-user-pen")
        self.assertContains(response, 'name="action" value="password"')
        self.assertContains(response, "Change password")
        self.assertContains(response, "Username cannot be changed.")
        self.assertContains(response, "Settings")
        self.assertContains(response, "Delete account")
        self.assertNotContains(response, 'name="username_confirmation"')

    def test_profile_head(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("comment_profile"))
        html = response.content.decode()

        self.assertLess(html.index("css/profile.css"), html.index("</head>"))
        self.assertNotIn(
            '<link rel="stylesheet" href="/static/css/profile.css">\n<div', html
        )

        index_html = self.client.get(reverse("index")).content.decode()
        self.assertLess(index_html.index("css/profile.css"), index_html.index("</head>"))

    def test_profile_fields2(self):
        stylesheet = (
            Path(__file__).parent.parent / "static" / "css" / "profile.css"
        ).read_text(encoding="utf-8")
        self.assertIn('.profile-field input[type="url"]', stylesheet)

    def test_password_component(self):
        template = (
            Path(__file__).parent.parent
            / "templates"
            / "comments"
            / "password_reset_confirm.html"
        ).read_text(encoding="utf-8")
        stylesheet = (
            Path(__file__).parent.parent / "static" / "css" / "internal-comments.css"
        ).read_text(encoding="utf-8")
        self.assertIn("internal-password-error", template)
        self.assertIn(".internal-password-error", stylesheet)
        self.assertIn('li::marker { content: ""; }', stylesheet)

    def test_password_session(self):
        self.client.force_login(self.user)
        return_to = "/article/source-article/#comments"
        new_password = "new-profile-password-for-tests"

        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "password",
                "next": return_to,
                "old_password": self.password,
                "new_password1": new_password,
                "new_password2": new_password,
            },
        )

        parsed = urlparse(response.url)
        self.assertEqual(parsed.path, reverse("comment_profile"))
        self.assertEqual(parse_qs(parsed.query)["password"], ["updated"])
        self.assertEqual(parse_qs(parsed.query)["next"], [return_to])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new_password))
        follow_up = self.client.get(response.url)
        self.assertTrue(follow_up.wsgi_request.user.is_authenticated)
        self.assertContains(follow_up, "Password updated")

    def test_oauth_password(self):
        self.user.set_unusable_password()
        self.user.save(update_fields=("password",))
        self.client.force_login(self.user)
        new_password = "first-local-password-for-tests"

        page = self.client.get(reverse("comment_profile"))
        response = self.client.post(
            reverse("comment_profile"),
            {
                "action": "password",
                "new_password1": new_password,
                "new_password2": new_password,
            },
        )

        self.assertContains(page, "Set password")
        self.assertNotContains(page, 'class="profile-form profile-email-form"')
        self.assertRedirects(response, reverse("comment_profile") + "?password=updated")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new_password))
        self.assertTrue(
            self.client.get(
                reverse("comment_profile")
            ).wsgi_request.user.is_authenticated
        )

    def test_oauth_password2(self):
        self.user.set_unusable_password()
        self.user.save(update_fields=("password",))
        self.client.force_login(self.user)

        response = self.client.post(
            reverse("comment_profile"),
            {"action": "email", "email": "new-reader@example.com"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "Set a password before changing your email address.",
            status_code=400,
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "reader@example.com")

    def test_profile_section(self):
        self.client.force_login(self.user)
        return_to = "/article/source-article/#comments"

        response = self.client.get(
            reverse("comment_profile"),
            {"next": return_to},
        )

        self.assertContains(response, f'href="{return_to}"')
        self.assertContains(
            response, 'name="next" value="/article/source-article/#comments"', count=4
        )
        self.assertContains(response, reverse("comment_delete_account"))

    def test_profile_url(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("comment_profile"),
            {"next": "https://example.net/phishing"},
        )

        self.assertContains(response, 'href="/"')

    def test_comment_comments(self):
        article = ArticleModel.objects.create(
            title="Profile return",
            slug="profile-return",
            content="Content",
            is_published=True,
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("article", args=[article.slug]))

        self.assertContains(response, 'id="comments"')
        self.assertContains(
            response,
            f'{reverse("comment_profile")}?next=/article/{article.slug}/%23comments',
        )
        self.assertNotContains(response, f'href="{reverse("password_change")}"')

    def test_legacy_section(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("password_change"),
            {"next": "/article/source-article/#comments"},
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("comment_profile") + "?"))
        self.assertTrue(response.url.endswith("#profile-password"))

    def test_profile_translated(self):
        self.client.force_login(self.user)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"

        response = self.client.get(reverse("comment_profile"))

        self.assertContains(response, "设置")
        self.assertContains(response, "用户名不能修改。")
        self.assertContains(response, "裁剪头像")
        self.assertNotContains(response, "点击头像即可选择并裁剪新图片。")
        self.assertContains(response, 'class="page-title-header profile-heading-title"')

    def test_account_images(self):
        article = ArticleModel.objects.create(
            title="Account deletion",
            slug="account-deletion",
            content="Body",
            is_published=True,
        )
        comment = Comment.objects.create(
            article=article, author=self.user, content="Keep me"
        )
        image = CommentImage.objects.create(
            uploader=self.user, comment=comment, image="comment-images/kept.png"
        )
        self.client.force_login(self.user)

        confirmation = self.client.get(reverse("comment_delete_account"))
        response = self.client.post(
            reverse("comment_delete_account"),
            {
                "current_password": self.password,
                "username_confirmation": self.user.username,
            },
        )

        self.assertContains(confirmation, "This permanently removes your account")
        self.assertContains(confirmation, "data-skip-preloader")
        self.assertRedirects(response, reverse("comment_account_deleted"))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        comment.refresh_from_db()
        image.refresh_from_db()
        self.assertIsNone(comment.author_id)
        self.assertTrue(comment.author_deleted)
        self.assertEqual(comment.display_name, "Deleted user")
        self.assertIsNone(image.uploader_id)
        self.assertEqual(image.comment_id, comment.pk)

    def test_oauth_username(self):
        self.user.set_unusable_password()
        self.user.save(update_fields=("password",))
        self.client.force_login(self.user)

        page = self.client.get(reverse("comment_delete_account"))
        response = self.client.post(
            reverse("comment_delete_account"),
            {
                "username_confirmation": self.user.username,
            },
        )

        self.assertNotContains(page, 'name="current_password"', html=False)
        self.assertRedirects(response, reverse("comment_account_deleted"))
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_deleted_preloader(self):
        response = self.client.get(reverse("comment_account_deleted"))

        self.assertContains(response, "Your account has been deleted")
        self.assertContains(response, "data-skip-preloader")
