from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.forms import CheckboxInput
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from blog.models import SiteConfiguration, TrafficModel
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

    def test_login_uses_active_theme_color(self):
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

    def test_staff_permissions(self):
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
        data["site_name"] = "Updated workbench site"
        saved = self.client.post(url, data)
        if saved.status_code == 200:
            self.fail(saved.context["adminform"].form.errors.as_text())
        self.assertEqual(saved.status_code, 302)
        self.site.refresh_from_db()
        self.assertEqual(self.site.site_name, "Updated workbench site")
