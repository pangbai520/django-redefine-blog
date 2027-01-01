from datetime import timedelta
from html.parser import HTMLParser
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.files.base import ContentFile
from django.forms import CheckboxInput
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from blog.models import ArticleModel, ArticleReactionVote, Comment, SiteConfiguration, TrafficModel
from blog.templatetags.admin_dashboard import admin_groups


class WorkbenchLinks(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.metrics = []
        self.in_metrics = False
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "section":
            self.in_metrics = attrs.get("class") == "redefine-dashboard-summary"
        if tag == "a" and self.in_metrics:
            self.metrics.append(attrs["href"])

    def handle_endtag(self, tag):
        if tag == "section":
            self.in_metrics = False


class AdminWorkbenchTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("workbench-admin")
        self.client.force_login(self.user)
        self.site = SiteConfiguration.objects.create(
            config_name="Workbench configuration", is_active=True,
        )

    def test_admin_covers(self):
        self.site.light_image = "banner/day.webp"
        self.site.dark_image = "banner/night.webp"
        self.site.save()
        dashboard = self.client.get(reverse("admin:index"))
        self.client.logout()
        login = self.client.get(reverse("admin:login"))
        for response in (dashboard, login):
            self.assertContains(response, f'--admin-cover-light: url("{self.site.light_image.url}")')
            self.assertContains(response, f'--admin-cover-dark: url("{self.site.dark_image.url}")')
        self.site.dark_image = ""
        self.site.save()
        login = self.client.get(reverse("admin:login"))
        self.assertNotContains(login, "--admin-cover-dark:")
        self.assertContains(login, "--admin-cover-light:")

    def test_admin_assets(self):
        with TemporaryDirectory() as root, self.settings(STATIC_ROOT=root, DEBUG=False):
            path = "js/admin/article-drafts.js"
            urls = []
            for content in (b"old", b"new"):
                storage = staticfiles_storage
                storage.delete(path)
                storage.save(path, ContentFile(content))
                list(storage.post_process({path: (storage, path)}, dry_run=False))
                url = storage.url(path)
                self.assertNotEqual(url, settings.STATIC_URL + path)
                self.assertEqual(storage.url("css/style.css"), settings.STATIC_URL + "css/style.css")
                self.assertContains(self.client.get(reverse("admin:blog_articlemodel_add")), url)
                urls.append(url)
            self.assertNotEqual(*urls)

    def test_group_coverage(self):
        request = RequestFactory().get(reverse("admin:index"))
        request.user = self.user
        apps = admin.site.get_app_list(request)
        groups = admin_groups({"available_apps": apps, "request": request})
        expected = [m["admin_url"] for app in apps for m in app["models"]]
        actual = [m["admin_url"] for group in groups for m in group["models"]]
        self.assertCountEqual(actual, expected)
        self.assertEqual(groups[0]["key"], "creation")
        self.assertTrue(groups[-1]["collapsed"])

    def test_login_accent(self):
        self.site.colour_primary = "#008ac7"
        self.site.save()
        self.client.logout()
        response = self.client.get(reverse("admin:login"))
        self.assertContains(response, "--redefine-admin-accent: #008ac7;")

    def test_dashboard_links(self):
        visit = TrafficModel.objects.create(ip="192.0.2.1", path="/demo-visit/")
        old = TrafficModel.objects.create(ip="192.0.2.2", path="/old-visit/")
        TrafficModel.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=1),
        )
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"
        response = self.client.get(reverse("admin:index"))
        for text in ("常用工作台", "今日访问", "审核评论", "瀑布流图片", "说说"):
            self.assertContains(response, text)
        self.assertContains(response, 'id="nav-sidebar"')
        self.assertContains(response, 'data-admin-group="security">')
        self.assertContains(response, reverse(
            "admin:blog_siteconfiguration_change", args=(self.site.pk,),
        ))
        metrics = WorkbenchLinks(response).metrics
        self.assertEqual(len(metrics), 5)
        for url in metrics:
            with self.subTest(url=url):
                self.assertTrue(urlsplit(url).query)
                filtered = self.client.get(url)
                self.assertEqual(filtered.status_code, 200)
                if "created_at__day" in url:
                    self.assertContains(filtered, visit.path)
                    self.assertNotContains(filtered, old.path)

    def test_recent_articles(self):
        now = timezone.now()
        posts = [
            ArticleModel.objects.create(
                title=f"Workbench post {index}", slug=f"workbench-{index}",
                content="Body", updated_at=now - timedelta(hours=index),
                is_published=index != 0, created_at=now + timedelta(days=1) if index == 1 else now,
            )
            for index in range(7)
        ]
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, 'class="rd-article"', count=6)
        self.assertContains(response, 'data-state="scheduled"')
        self.assertContains(response, 'data-state="draft"')
        self.assertContains(response, reverse(
            "admin:blog_articlemodel_change", args=[posts[0].pk],
        ))
        self.assertNotContains(response, posts[-1].title)
        page = response.content.decode()
        self.assertLess(page.index(posts[0].title), page.index(posts[1].title))

    def test_article_columns(self):
        ArticleModel.objects.create(
            title="Scheduled post", content="Scheduled", is_published=True,
            created_at=timezone.now() + timedelta(days=1),
        )
        url = reverse("admin:blog_articlemodel_changelist")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"
        response = self.client.get(url)
        self.assertContains(response, 'id="rd-column-picker"')
        self.assertContains(response, "恢复默认列")
        self.assertContains(response, 'data-state="scheduled"')
        self.assertContains(response, "field-word_counter")
        self.assertContains(response, 'name="index" value="0"')
        popup = self.client.get(url, {"_popup": "1"})
        self.assertNotContains(popup, 'id="rd-column-picker"')
        self.assertContains(popup, "Scheduled post")

    def test_comment_excerpt(self):
        article = ArticleModel.objects.create(title="Comments", content="Body")
        Comment.objects.create(
            article=article, nickname="Visitor", is_approved=False,
            content="<em>Example</em>" + "x" * 150 + "Truncated end",
        )
        response = self.client.get(reverse("admin:blog_comment_changelist"))
        self.assertContains(response, "rd-comment-text")
        self.assertContains(response, "&lt;em&gt;Example&lt;/em&gt;")
        self.assertNotContains(response, "<em>Example</em>")
        self.assertNotContains(response, "Truncated end")
        self.assertContains(response, "admin-status-pending")

    def test_rating_summary(self):
        first = ArticleModel.objects.create(title="Sunrise", content="A")
        second = ArticleModel.objects.create(title="Sunset", content="B")
        for number, (article, reaction) in enumerate([(first, 0), (first, 0), (first, 1), (second, 1)]):
            ArticleReactionVote.objects.create(article=article, visitor=str(number), reaction=reaction)
        url = reverse("admin:blog_articlereactionvote_changelist")
        page = self.client.get(url)
        rows = page.context["rating_summaries"]
        self.assertEqual([row["total"] for row in rows], [3, 1])
        self.assertEqual([item["count"] for item in rows[0]["ratings"]], [2, 1])
        self.assertEqual(page.context["cl"].result_count, 4)
        self.assertContains(page, 'id="result_list"')
        self.assertContains(page, 'class="rd-rating-totals"')
        filtered = self.client.get(url, {"q": "Sunset"})
        self.assertEqual([row["title"] for row in filtered.context["rating_summaries"]], ["Sunset"])


    def test_staff_permissions(self):
        ArticleModel.objects.create(title="Hidden draft", content="Private", is_published=False)
        staff = get_user_model().objects.create_user("workbench-editor", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(
            content_type__app_label="blog", codename="add_articlemodel",
        ))
        self.client.force_login(staff)
        response = self.client.get(reverse("admin:index"))
        self.assertContains(response, reverse("admin:blog_articlemodel_add"))
        self.assertNotContains(response, reverse("admin:blog_articlemodel_changelist") + "?")
        self.assertNotContains(response, reverse("admin:blog_trafficmodel_changelist"))
        self.assertNotContains(response, reverse("admin:auth_user_changelist"))
        self.assertEqual(WorkbenchLinks(response).metrics, [])
        self.assertNotContains(response, "Hidden draft")

    def test_configuration_sections(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "zh-hans"
        response = self.client.get(reverse(
            "admin:blog_siteconfiguration_change", args=(self.site.pk,),
        ))
        self.assertContains(response, "搜索配置")
        self.assertContains(response, 'href="#fieldset-0-2-heading"')
        self.assertContains(response, 'id="fieldset-0-2-heading"')
        self.assertContains(response, 'class="current-model"')

    def test_configuration_save(self):
        url = reverse("admin:blog_siteconfiguration_change", args=(self.site.pk,))
        response = self.client.get(url)
        form = response.context["adminform"].form
        data = {
            field.html_name: field.field.widget.format_value(field.value())
            for field in form
            if field.value() is not None and not field.field.widget.needs_multipart_form
        }
        data = {key: value for key, value in data.items() if value is not None}
        data.update({
            field.html_name: "on"
            for field in form
            if isinstance(field.field.widget, CheckboxInput) and field.value()
        })
        for inline in response.context["inline_admin_formsets"]:
            prefix = inline.formset.prefix
            data.update({f"{prefix}-TOTAL_FORMS": "0", f"{prefix}-INITIAL_FORMS": "0"})
        self.assertNotContains(response, 'name="comment_require_login"')
        self.assertContains(response, 'name="comment_allow_guest"', count=1)
        data.pop("comment_allow_guest")
        data["site_name"] = "Updated workbench site"
        saved = self.client.post(url, data)
        if saved.status_code == 200:
            self.fail(saved.context["adminform"].form.errors.as_text())
        self.assertEqual(saved.status_code, 302)
        self.site.refresh_from_db()
        self.assertEqual(self.site.site_name, "Updated workbench site")
        self.assertFalse(self.site.comment_allow_guest)

        data["comment_allow_guest"] = "on"
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.site.refresh_from_db()
        self.assertTrue(self.site.comment_allow_guest)
