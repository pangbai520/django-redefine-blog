import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.forms.models import model_to_dict
from django.templatetags.static import static
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ..admin import (
    ArticleAdmin,
    FriendCategoryAdmin,
    SiteConfigurationAdmin,
    SiteConfigurationForm,
)
from ..admin_parts.content import ArticleAdminForm, AudioTrackForm
from ..models import (
    ArticleModel,
    Category,
    EditorImage,
    EditorImageLease,
    SiteConfiguration,
    Tag,
)

User = get_user_model()


class NotFoundPageTests(TestCase):
    @override_settings(DEBUG=False)
    def test_unknown_page(self):
        SiteConfiguration.objects.create(
            config_name="404 theme",
            site_name="Test site",
            is_active=True,
        )
        response = self.client.get("/route-that-does-not-exist/")
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "Page Not Found", status_code=404)
        self.assertContains(response, "nf-container", status_code=404)


class AdminExperienceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            "dashboard-admin",
            "admin@example.com",
            "A-strong-password-123",
        )
        self.site = SiteConfiguration.objects.create(
            config_name="Admin theme",
            site_name="Admin test site",
            is_active=True,
        )
        self.client.force_login(self.user)

    def configuration_form_data(self, **updates):
        data = model_to_dict(self.site)
        for field_name in (
            "subtitle_text",
            "author_label_list",
            "recommendation_skip_dirs",
            "aplayer_config",
        ):
            data[field_name] = json.dumps(data[field_name])
        data.update(
            {
                "waline_emoji": "[]",
                "waline_reaction": "[]",
            }
        )
        data.update(updates)
        return data

    def article_form_data(self, article, displayed_time, automatic_time):
        data = model_to_dict(article)
        created_at = timezone.localtime(article.created_at)
        displayed_time = timezone.localtime(displayed_time)
        automatic_time = timezone.localtime(automatic_time)
        data.pop("updated_at", None)
        data.update(
            {
                "created_at": created_at.strftime("%Y-%m-%d %H:%M:%S"),
                "updated_at_0": displayed_time.strftime("%Y-%m-%d"),
                "updated_at_1": displayed_time.strftime("%H:%M:%S"),
                "updated_at_auto_value": automatic_time.strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
            }
        )
        return data

    def test_site_field(self):
        visible = set()
        for _, options in SiteConfigurationAdmin.fieldsets:
            for item in options.get("fields", ()):
                visible.update(item if isinstance(item, (tuple, list)) else (item,))

        editable = {
            field.name
            for field in SiteConfiguration._meta.fields
            if field.editable and not field.auto_created
        }
        self.assertEqual(
            editable - visible,
            {
                "comment_config",
                "navbar_search_preload",
                "bookmarks_enabled",
                "essays_enabled",
                "masonry_enabled",
                "friends_enabled",
                "friends_page_columns",
                "tags_page_style",
            },
        )

    def test_admin_workflows(self):
        self.assertEqual(
            SiteConfigurationAdmin.list_filter, ("is_active", "comment_system")
        )
        status, *filters = ArticleAdmin.list_filter
        self.assertEqual(status.parameter_name, "publication")
        self.assertEqual(filters, ["created_at", "category", "tags"])
        self.assertEqual(FriendCategoryAdmin.list_filter, ())

    def test_symbol_slugs(self):
        post = self.client.post(reverse("admin:blog_articlemodel_add"), {
            "title": "🎉🎉", "content": "Fireworks", "sticky": "0",
            "created_at_0": "2024-01-01", "created_at_1": "12:00:00", "_save": "publish",
        })
        self.assertEqual(post.status_code, 302)
        article = ArticleModel.objects.get(title="🎉🎉")
        self.assertTrue(article.slug)
        for title in ("🎉🎉", "!!!"):
            other = ArticleModel.objects.create(title=title, content="Body")
            self.assertTrue(other.slug)
            self.assertNotEqual(other.slug, article.slug)
        for model, relation in ((Category, article.category), (Tag, article.tags)):
            item = model.objects.create(name="🎉")
            self.assertTrue(item.slug)
            relation.add(item)

        for path in (
            "/", article.get_absolute_url(), "/archives/", "/feed.xml", "/sitemap.xml",
            "/search.json?q=Fireworks", reverse("admin:blog_articlemodel_change", args=[article.pk]),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_taxonomy_slugs(self):
        category = Category.objects.create(name="编程语言")
        tag = Tag.objects.create(name="Python Tricks")

        self.assertEqual(category.slug, "编程语言")
        self.assertEqual(tag.slug, "python-tricks")

    def test_article_taxonomy(self):
        response = self.client.get(reverse("admin:blog_articlemodel_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="admin-autocomplete"', count=2)
        self.assertContains(response, 'id="add_id_category"')
        self.assertContains(response, 'id="add_id_tags"')
        self.assertNotContains(response, 'type="checkbox" name="category"')
        self.assertNotContains(response, 'type="checkbox" name="tags"')

    def test_article_controls(self):
        manual_time = timezone.now() - timedelta(days=7)
        article = ArticleModel.objects.create(
            title="Article controls",
            content="This excerpt must stay hidden.",
            is_published=True,
            show_excerpt=False,
            updated_at=manual_time,
        )
        article.refresh_from_db()
        self.assertLess(abs((article.updated_at - manual_time).total_seconds()), 1)

        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"
        opened_after = timezone.now()
        response = self.client.get(
            reverse("admin:blog_articlemodel_change", args=(article.pk,))
        )
        self.assertContains(response, 'name="updated_at_0"')
        self.assertContains(response, 'name="updated_at_auto_value"')
        form = response.context["adminform"].form
        automatic_time = form.initial["updated_at"]
        self.assertGreaterEqual(automatic_time, opened_after - timedelta(seconds=1))
        self.assertEqual(automatic_time, form.initial["updated_at_auto_value"])
        for label in (
            "显示摘要",
            "启用文章版权覆盖",
            "文章版权类型",
            "显示评论",
            "显示评价",
        ):
            self.assertContains(response, label)

        home = self.client.get(reverse("index"))
        self.assertNotContains(home, "This excerpt must stay hidden.")

    @override_settings(AUDIO_UPLOAD_MAX_BYTES=30 * 1024 * 1024)
    def test_audio_controls(self):
        form = AudioTrackForm()
        audio = form.fields["audio_file"]
        theme = form.fields["theme"]

        self.assertEqual(audio.widget.attrs["data-max-bytes"], str(30 * 1024 * 1024))
        self.assertIn("30 MB", str(audio.help_text))
        self.assertIn("30 MB", audio.widget.attrs["data-size-error"])
        self.assertEqual(str(theme.label), "Player theme colour")
        self.assertEqual(theme.widget.input_type, "hidden")
        self.assertIn("player default colour", str(theme.help_text))

        response = self.client.get(reverse("admin:blog_audiotrack_add"))
        self.assertContains(response, static("js/admin/audio-track.js"))
        self.assertContains(response, static("css/admin/audio-track.css"))
        self.assertContains(response, 'type="color"')
        self.assertContains(response, "Use default colour")

    def test_update_time(self):
        article = ArticleModel.objects.create(
            title="Automatic update time",
            content="Original content",
            updated_at=timezone.now() - timedelta(days=7),
        )
        article.title = "Edited later"
        saved_after = timezone.now()

        ArticleAdmin(ArticleModel, admin.site).save_model(
            None,
            article,
            SimpleNamespace(changed_data=("title",)),
            True,
        )

        article.refresh_from_db()
        self.assertEqual(article.title, "Edited later")
        self.assertGreaterEqual(article.updated_at, saved_after)
        self.assertLessEqual(article.updated_at, timezone.now())

    def test_explicit_time(self):
        article = ArticleModel.objects.create(
            title="Manual update time",
            content="Original content",
            updated_at=timezone.now() - timedelta(days=7),
        )
        manual_time = timezone.now() - timedelta(days=3)
        article.title = "Edited with manual time"
        article.updated_at = manual_time

        ArticleAdmin(ArticleModel, admin.site).save_model(
            None,
            article,
            SimpleNamespace(changed_data=("title", "updated_at")),
            True,
        )

        article.refresh_from_db()
        self.assertEqual(article.title, "Edited with manual time")
        self.assertLess(abs((article.updated_at - manual_time).total_seconds()), 1)

    def test_form_time(self):
        article = ArticleModel.objects.create(
            title="Real form update time",
            content="Original content",
            updated_at=timezone.now() - timedelta(days=7),
        )
        automatic_time = timezone.localtime(timezone.now()).replace(microsecond=0)
        automatic_form = ArticleAdminForm(
            data=self.article_form_data(article, automatic_time, automatic_time),
            instance=article,
        )
        self.assertTrue(automatic_form.is_valid(), automatic_form.errors)
        automatic_article = automatic_form.save(commit=False)
        saved_after = timezone.now()
        ArticleAdmin(ArticleModel, admin.site).save_model(
            None, automatic_article, automatic_form, True
        )
        article.refresh_from_db()
        self.assertGreaterEqual(article.updated_at, saved_after)

        manual_time = timezone.localtime(timezone.now() - timedelta(days=3)).replace(
            microsecond=0
        )
        manual_form = ArticleAdminForm(
            data=self.article_form_data(article, manual_time, automatic_time),
            instance=article,
        )
        self.assertTrue(manual_form.is_valid(), manual_form.errors)
        manual_article = manual_form.save(commit=False)
        ArticleAdmin(ArticleModel, admin.site).save_model(
            None, manual_article, manual_form, True
        )
        article.refresh_from_db()
        self.assertEqual(article.updated_at, manual_time)

    def test_image_delete(self):
        image = EditorImage.objects.create(
            image="content-images/test.png",
            digest="a" * 64,
            original_name="test.png",
        )
        EditorImageLease.objects.create(
            image=image,
            owner=self.user,
            draft_id=uuid.uuid4(),
        )

        response = self.client.get(reverse("admin:blog_editorimage_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(
            response,
            reverse("admin:blog_editorimage_delete", args=(image.pk,)),
        )
        self.assertContains(response, 'name="form-0-folder"')
        change_page = self.client.get(
            reverse("admin:blog_editorimage_change", args=(image.pk,))
        )
        self.assertContains(change_page, 'target="_blank"')
        delete_page = self.client.get(
            reverse("admin:blog_editorimage_delete", args=(image.pk,))
        )
        self.assertEqual(delete_page.status_code, 403)
        self.assertTrue(EditorImage.objects.filter(pk=image.pk).exists())

    def test_admin_default(self):
        response = self.client.get(reverse("admin:blog_siteconfiguration_changelist"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<details data-filter-title="comment system">')
        self.assertNotContains(
            response, '<details data-filter-title="comment system" open>'
        )
        self.assertNotContains(response, "homebanner enabled")
        self.assertNotContains(response, "comment enabled")

    def test_comment_save(self):
        form = SiteConfigurationForm(
            data=self.configuration_form_data(
                comment_enabled=True,
                comment_system="waline",
                waline_server_url="",
                waline_emoji='{"not": "an array"}',
            ),
            instance=self.site,
        )

        self.assertFalse(form.is_valid())
        self.assertIn("waline_server_url", form.errors)
        self.assertIn("waline_emoji", form.errors)

    def test_rating_save(self):
        form = SiteConfigurationForm(
            data=self.configuration_form_data(article_reaction_enabled=True),
            instance=self.site,
        )
        self.assertTrue(form.is_valid(), form.errors)
        obj = form.save(commit=False)

        SiteConfigurationAdmin(SiteConfiguration, admin.site).save_model(
            None,
            obj,
            form,
            True,
        )

        self.site.refresh_from_db()
        self.assertTrue(self.site.article_reaction_enabled)

    def test_switching_settings(self):
        self.site.comment_config = {
            "gitalk": {"repo": "preserved-repository"},
            "waline": {"serverUrl": "https://old.example.com"},
        }
        self.site.save()
        form = SiteConfigurationForm(
            data=self.configuration_form_data(
                comment_enabled=True,
                comment_system="waline",
                waline_server_url="https://comments.example.com",
            ),
            instance=self.site,
        )

        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save()
        self.assertEqual(saved.comment_config["gitalk"]["repo"], "preserved-repository")
        self.assertEqual(
            saved.comment_config["waline"]["serverUrl"], "https://comments.example.com"
        )

    def test_admin_render(self):
        self.site.colour_primary = "#245678"
        self.site.save(update_fields=("colour_primary",))
        dashboard = self.client.get(reverse("admin:index"))
        configuration = self.client.get(
            reverse("admin:blog_siteconfiguration_change", args=(self.site.pk,))
        )

        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "redefine-dashboard-summary")
        self.assertContains(dashboard, "Visits today")
        self.assertNotContains(dashboard, "CONTROL CENTER")
        self.assertContains(dashboard, static("css/admin/redefine-admin.css"))
        self.assertContains(dashboard, "--redefine-admin-accent: #245678;")
        self.assertEqual(configuration.status_code, 200)
        self.assertContains(configuration, static("js/admin/redefine-admin.js"))
        self.assertContains(configuration, "Edit site configuration")
        self.assertContains(configuration, "Configuration")
        self.assertNotContains(configuration, "📂")
        self.assertContains(configuration, "recommendation_mobile_limit")
        self.assertContains(configuration, "sidetools_auto_expand")
