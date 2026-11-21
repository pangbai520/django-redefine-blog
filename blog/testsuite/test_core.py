import tempfile
import json
import zipfile
from datetime import timedelta
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib import admin
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.core.exceptions import ValidationError
from django.test import (
    RequestFactory,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from ..admin_parts.accounts import UserProfileAdmin
from ..admin_parts.content import ArticleAdmin, AudioTrackAdmin
from ..admin_parts.forms import SAFE_IMAGE_ACCEPT, SafeImageUploadAdminMixin
from ..admin_parts.site import SiteConfigurationAdmin
from ..models import (
    ArticleModel,
    AudioTrack,
    Comment,
    CommentBadge,
    CommentBadgeAssignment,
    CommentEmojiPack,
    MenuLink,
    SiteConfiguration,
    UserProfile,
)
from ..validators import validate_audio, validate_theme_image

User = get_user_model()


class OAuthResponse:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self, _limit):
        return json.dumps(
            {"access_token": "github-token", "token_type": "bearer"}
        ).encode("utf-8")


class PublicCoreFeatureTests(TestCase):
    def setUp(self):
        self.site = SiteConfiguration.objects.create(
            config_name="Core",
            site_name="Core Blog",
            site_author="Author",
            is_active=True,
        )

    def test_feed_articles(self):
        public = ArticleModel.objects.create(
            title="Public", content="Visible", is_published=True
        )
        ArticleModel.objects.create(title="Draft", content="Hidden", is_published=False)
        ArticleModel.objects.create(
            title="Scheduled",
            content="Hidden",
            is_published=True,
            created_at=timezone.now() + timedelta(days=1),
        )

        feed = self.client.get(reverse("article_feed"))
        sitemap = self.client.get(reverse("django.contrib.sitemaps.views.sitemap"))

        self.assertContains(feed, public.title)
        self.assertNotContains(feed, "Draft")
        self.assertNotContains(feed, "Scheduled")
        self.assertContains(sitemap, public.get_absolute_url())
        self.assertNotContains(sitemap, "/article/draft/")
        self.assertNotContains(sitemap, "/article/scheduled/")

    def test_menu_url(self):
        bad_link = MenuLink(
            config=self.site,
            link_location="navbar",
            name="Unsafe",
            url="javascript:alert(1)",
        )

        with self.assertRaises(ValidationError):
            bad_link.full_clean()

        # Rows created outside model validation must still render harmlessly.
        bad_link.url = "https://user:password@example.com/"
        self.assertEqual(bad_link.href, "#")

        email_link = MenuLink(
            config=self.site,
            link_location="social",
            name="fa-solid fa-at",
            url="mailto:owner@示例.测试",
        )
        email_link.full_clean()
        self.assertEqual(email_link.href, "mailto:owner@示例.测试")

    def test_comment_secrets(self):
        self.site.comment_system = "gitalk"
        self.site.comment_config = {
            "gitalk": {
                "clientID": "public-id",
                "clientSecret": "server-secret",
                "owner": "example",
                "repo": "comments",
                "proxy": "https://untrusted.example/proxy",
            }
        }

        browser_options = self.site.comment_options
        server_options = self.site.server_comment_options()

        self.assertNotIn("clientSecret", browser_options)
        self.assertNotIn("proxy", browser_options)
        self.assertEqual(server_options["clientSecret"], "server-secret")

    @patch("blog.comment_views.urlopen", return_value=OAuthResponse())
    def test_gitalk_proxy(self, mocked_urlopen):
        self.site.comment_enabled = True
        self.site.comment_system = "gitalk"
        self.site.comment_config = {
            "gitalk": {
                "clientID": "public-client-id",
                "clientSecret": "server-secret",
                "owner": "example",
                "repo": "comments",
            }
        }
        self.site.save()

        response = self.client.post(
            reverse("gitalk_oauth_proxy"),
            data=json.dumps(
                {"code": "0123456789abcdef", "client_id": "public-client-id"}
            ),
            content_type="application/json",
            HTTP_ORIGIN="http://testserver",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["access_token"], "github-token")
        self.assertEqual(response["Cache-Control"], "no-store")
        body = mocked_urlopen.call_args.args[0].data.decode("ascii")
        self.assertIn("client_secret=server-secret", body)

    def test_navigation_time(self):
        published_at = timezone.now() - timedelta(hours=1)
        first = ArticleModel.objects.create(
            title="First", content="One", is_published=True, created_at=published_at
        )
        second = ArticleModel.objects.create(
            title="Second", content="Two", is_published=True, created_at=published_at
        )

        response = self.client.get(second.get_absolute_url())

        self.assertEqual(response.context["prev_article"], first)

    def test_comment_flag(self):
        article = ArticleModel.objects.create(
            title="Post", content="Body", is_published=True
        )
        author = User.objects.create_user("author", password="password-for-tests")
        staff_without_permission = User.objects.create_user(
            "staff", password="password-for-tests", is_staff=True
        )
        moderator = User.objects.create_user("moderator", password="password-for-tests")
        moderator.user_permissions.add(
            Permission.objects.get(codename="change_comment"),
            Permission.objects.get(codename="delete_comment"),
        )
        comment = Comment.objects.create(
            article=article, author=author, content="Hello"
        )

        self.client.force_login(staff_without_permission)
        denied = self.client.post(reverse("comment_sticky", args=[comment.pk]))
        self.assertEqual(denied.status_code, 403)

        self.client.force_login(moderator)
        pinned = self.client.post(reverse("comment_sticky", args=[comment.pk]))
        self.assertEqual(pinned.status_code, 200)
        deleted = self.client.post(reverse("comment_delete", args=[comment.pk]))
        self.assertEqual(deleted.status_code, 200)

    def test_saving_one(self):
        article = ArticleModel.objects.create(
            title="Post", content="Body", is_published=True
        )
        first = Comment.objects.create(
            article=article,
            nickname="One",
            content="First",
            is_sticky=True,
        )
        second = Comment.objects.create(
            article=article,
            nickname="Two",
            content="Second",
            is_sticky=True,
        )

        first.refresh_from_db()
        self.assertFalse(first.is_sticky)
        self.assertTrue(second.is_sticky)
        self.assertEqual(
            Comment.objects.filter(article=article, is_sticky=True).count(), 1
        )

    def test_comment_rejected(self):
        article = ArticleModel.objects.create(
            title="Post", content="Body", is_published=True
        )
        first = Comment.objects.create(article=article, nickname="One", content="First")
        second = Comment.objects.create(
            article=article, nickname="Two", content="Second", parent=first
        )
        first.parent = second
        with self.assertRaisesMessage(ValidationError, "cannot form a cycle"):
            first.full_clean()

    def test_superusers_badge(self):
        badge = CommentBadge.objects.create(
            config=self.site,
            name="博主",
            is_owner_badge=True,
            color="",
            admin_only=True,
        )
        owner = User.objects.create_superuser(
            "owner",
            "owner@example.com",
            "password-for-tests",
        )

        assignment = CommentBadgeAssignment.objects.get(user=owner, badge=badge)
        self.assertEqual(assignment.color_override, "")

    def test_owner_superuser(self):
        owner = User.objects.create_superuser(
            "early-owner",
            "early@example.com",
            "password-for-tests",
        )
        badge = CommentBadge.objects.create(
            config=self.site, name="博主", color="", is_owner_badge=True
        )

        self.assertTrue(
            CommentBadgeAssignment.objects.filter(user=owner, badge=badge).exists()
        )


class ThemeImageValidationTests(TestCase):
    image_fields = {
        SiteConfiguration: (
            "site_avatar",
            "site_logo",
            "site_favicon",
            "og_image",
            "light_image",
            "dark_image",
            "recommendation_placeholder",
        ),
        ArticleModel: ("writer_avatar", "thumbnail", "cover", "banner"),
        AudioTrack: ("cover_image",),
        UserProfile: ("avatar", "pending_avatar"),
    }

    def test_executable_rejected(self):
        for model, names in self.image_fields.items():
            for name in names:
                upload = SimpleUploadedFile(
                    "payload.png",
                    b"MZ" + b"\x00" * 1022,
                    content_type="image/png",
                )
                with self.subTest(model=model.__name__, field=name):
                    with self.assertRaises(ValidationError):
                        model._meta.get_field(name).run_validators(upload)

    def test_picker_filter(self):
        class ProbeAdmin(SafeImageUploadAdminMixin, admin.ModelAdmin):
            pass

        for model, names in self.image_fields.items():
            model_admin = ProbeAdmin(model, admin.site)
            for name in names:
                form_field = model_admin.formfield_for_dbfield(
                    model._meta.get_field(name),
                    request=None,
                )
                with self.subTest(model=model.__name__, field=name):
                    self.assertEqual(
                        form_field.widget.attrs.get("accept"),
                        SAFE_IMAGE_ACCEPT,
                    )

    def test_admin_forms(self):
        request = RequestFactory().get("/admin/")
        request.user = User(is_staff=True, is_superuser=True)
        cases = (
            (SiteConfigurationAdmin, SiteConfiguration, "site_logo"),
            (SiteConfigurationAdmin, SiteConfiguration, "light_image"),
            (ArticleAdmin, ArticleModel, "cover"),
            (AudioTrackAdmin, AudioTrack, "cover_image"),
            (UserProfileAdmin, UserProfile, "avatar"),
        )
        for admin_class, model, name in cases:
            form = admin_class(model, admin.site).get_form(request)
            with self.subTest(model=model.__name__, field=name):
                self.assertEqual(
                    form.base_fields[name].widget.attrs.get("accept"),
                    SAFE_IMAGE_ACCEPT,
                )

    def test_safe_accepted(self):
        payload = BytesIO()
        Image.new("RGB", (2, 2), "white").save(payload, format="PNG")
        upload = SimpleUploadedFile(
            "logo.png",
            payload.getvalue(),
            content_type="image/png",
        )

        validate_theme_image(upload)

    def test_svg_blocked(self):
        upload = SimpleUploadedFile(
            "logo.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg"></svg>',
            content_type="image/svg+xml",
        )

        with self.assertRaises(ValidationError):
            validate_theme_image(upload)

    def test_theme_image(self):
        payload = BytesIO()
        exif = Image.Exif()
        exif[0x010E] = "private camera note"
        Image.new("RGB", (8, 8), "white").save(payload, "JPEG", exif=exif)
        upload = SimpleUploadedFile(
            "logo.png",
            payload.getvalue(),
            content_type="image/png",
        )

        with tempfile.TemporaryDirectory(
            dir=settings.BASE_DIR
        ) as media_root, override_settings(MEDIA_ROOT=media_root):
            site = SiteConfiguration.objects.create(
                config_name="Clean images",
                site_logo=upload,
            )
            self.assertTrue(site.site_logo.name.endswith(".jpg"))
            with Image.open(site.site_logo.path) as image:
                self.assertEqual(image.format, "JPEG")
                self.assertFalse(image.getexif())

    def test_fake_audio(self):
        upload = SimpleUploadedFile(
            "track.mp3",
            b"<html><script>alert(1)</script></html>",
            content_type="audio/mpeg",
        )

        with self.assertRaises(ValidationError):
            validate_audio(upload)

    def test_mp3_header(self):
        upload = SimpleUploadedFile(
            "track.mp3",
            b"ID3\x04\x00\x00\x00\x00\x00\x00",
            content_type="audio/mpeg",
        )

        validate_audio(upload)


class DemoContentTests(TransactionTestCase):
    reset_sequences = True

    def test_create_superuser(self):
        SiteConfiguration.objects.all().delete()

        with self.assertRaisesMessage(
            CommandError,
            "python manage.py createsuperuser",
        ):
            call_command("create_demo", stdout=StringIO())

        self.assertFalse(SiteConfiguration.objects.exists())
        self.assertFalse(ArticleModel.objects.exists())

    def test_create_demo(self):
        SiteConfiguration.objects.all().delete()
        User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="not-a-demo-password",
        )
        output = StringIO()
        call_command("create_demo", stdout=output)

        site = SiteConfiguration.objects.get(is_active=True)
        self.assertIn("Demo site created.", output.getvalue())
        self.assertEqual(site.site_name, "Django Redefine")
        self.assertEqual(
            User.objects.get(username="owner").profile.display_name, "The Redefine Team"
        )
        self.assertFalse(site.site_avatar)
        self.assertFalse(site.site_logo)
        article = ArticleModel.objects.get(slug="hello-world")
        self.assertEqual(
            timezone.localtime(article.created_at).strftime("%Y-%m-%d %H:%M:%S"),
            "1900-01-01 00:00:00",
        )
        self.assertEqual(
            list(article.category.values_list("slug", flat=True)),
            ["run"],
        )
        self.assertEqual(article.category.get().parent.slug, "start")
        self.assertEqual(
            set(article.tags.values_list("slug", flat=True)),
            {
                "demo",
                "first-post",
                "hello-world",
                "django",
                "django-blog",
                "django-redefine",
            },
        )
        self.assertTrue(MenuLink.objects.filter(config=site, name="Home").exists())
        self.assertTrue(MenuLink.objects.filter(config=site, name="Admin").exists())
        badge = CommentBadge.objects.get(config=site, name="博主")
        self.assertEqual(badge.color, "")
        self.assertTrue(
            CommentBadgeAssignment.objects.filter(user__username="owner").exists()
        )
        self.assertEqual(
            list(
                CommentEmojiPack.objects.filter(config=site).values_list(
                    "name", flat=True
                )
            ),
            ["bilibili"],
        )

    def test_create_site(self):
        SiteConfiguration.objects.all().delete()
        User.objects.create_superuser(
            username="owner",
            email="owner@example.com",
            password="not-a-demo-password",
        )
        SiteConfiguration.objects.create(
            config_name="Existing",
            site_name="Existing Blog",
            is_active=True,
        )
        output = StringIO()

        call_command("create_demo", stdout=output)

        self.assertEqual(SiteConfiguration.objects.count(), 1)
        self.assertEqual(SiteConfiguration.objects.get().site_name, "Existing Blog")
        self.assertFalse(ArticleModel.objects.exists())
        self.assertIn("nothing changed", output.getvalue())


class PortableDataTests(TransactionTestCase):
    reset_sequences = True

    def test_export_media(self):
        with tempfile.TemporaryDirectory(dir=settings.BASE_DIR) as temporary:
            with override_settings(MEDIA_ROOT=Path(temporary) / "media"):
                payload = BytesIO()
                Image.new("RGB", (2, 2), "white").save(payload, format="PNG")
                site = SiteConfiguration.objects.create(
                    config_name="Portable", site_name="Portable Blog", is_active=True
                )
                site.site_avatar.save(
                    "avatar.png",
                    ContentFile(payload.getvalue()),
                    save=True,
                )
                article = ArticleModel.objects.create(
                    title="Portable post", content="Body", is_published=True
                )
                archive = Path(temporary) / "blog-export.zip"

                with self.assertRaises(CommandError):
                    call_command("export_blog", str(Path(settings.MEDIA_ROOT) / "public.zip"), stdout=StringIO())
                with self.assertRaises(CommandError):
                    call_command("import_blog", str(Path(settings.MEDIA_ROOT) / "public.zip"), stdout=StringIO())
                call_command("export_blog", str(archive), stdout=StringIO())
                call_command("export_blog", str(archive), stdout=StringIO())
                with zipfile.ZipFile(archive) as exported:
                    manifest = json.loads(exported.read("manifest.json"))
                self.assertEqual(manifest["media_files"], 1)
                article.delete()

                with self.assertRaises(CommandError):
                    call_command("import_blog", str(archive), stdout=StringIO())

                call_command(
                    "import_blog", str(archive), replace=True, stdout=StringIO()
                )

                restored = ArticleModel.objects.get(title="Portable post")
                restored_site = SiteConfiguration.objects.get(config_name="Portable")
                self.assertEqual(restored.content, "Body")
                self.assertEqual(
                    Path(restored_site.site_avatar.path).read_bytes(),
                    payload.getvalue(),
                )
