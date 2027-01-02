from importlib.util import find_spec
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from blog.models import ArticleModel, SiteConfiguration


@skipUnless(find_spec("redis"), "Install requirements-redis.txt")
class RedisTests(TestCase):
    def use_redis(self):
        self.enterContext(override_settings(
            CACHES={"default": {
                "BACKEND": "blog.redis_cache.BlogRedisCache",
                "LOCATION": "redis://localhost:6379/1",
            }},
            MIDDLEWARE=["blog.redis_cache.redis_middleware", *settings.MIDDLEWARE],
        ))

    def test_empty_site(self):
        from redis.exceptions import TimeoutError

        SiteConfiguration.objects.all().delete()
        self.use_redis()
        with patch("redis.Redis.execute_command", side_effect=TimeoutError("offline")) as command:
            self.assertEqual(self.client.get("/").status_code, 200)
            self.assertEqual(command.call_count, 1)
        self.assertTrue(SiteConfiguration.objects.filter(is_active=True).exists())

    def test_offline_logout(self):
        from redis.exceptions import ConnectionError

        SiteConfiguration.objects.create(config_name="Test", is_active=True)
        admin = Client(enforce_csrf_checks=True)
        reader = Client(enforce_csrf_checks=True)
        admin.force_login(get_user_model().objects.create_superuser("owner"))
        reader.force_login(get_user_model().objects.create_user("reader"))
        self.use_redis()
        with patch("redis.Redis.execute_command", side_effect=ConnectionError("offline")):
            for client, page, logout, status in (
                (admin, "admin:index", "admin:logout", 200),
                (reader, "comment_profile", "comment_logout", 302),
            ):
                with self.subTest(view=logout):
                    self.assertEqual(client.get(reverse(page)).status_code, 200)
                    url = reverse(logout)
                    self.assertEqual(client.post(url).status_code, 403)
                    self.assertIn(SESSION_KEY, client.session)
                    token = client.cookies[settings.CSRF_COOKIE_NAME].value
                    response = client.post(url, HTTP_X_CSRFTOKEN=token)
                    self.assertEqual(response.status_code, status)
                    self.assertNotIn(SESSION_KEY, client.session)

    def test_outage(self):
        from redis.exceptions import ConnectionError

        SiteConfiguration.objects.create(config_name="Test", is_active=True)
        self.post = ArticleModel.objects.create(title="Read offline", content="body", is_published=True)
        self.use_redis()
        with patch("redis.Redis.execute_command", side_effect=ConnectionError("offline")) as command:
            for path in ("/", "/archives/", "/feed.xml", "/sitemap.xml", self.post.get_absolute_url(),
                         reverse("admin:login")):
                with self.subTest(path=path):
                    command.reset_mock()
                    response = self.client.get(path, HTTP_USER_AGENT="Mozilla/5.0")
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(command.call_count, 1)
                    if path == "/":
                        self.assertContains(response, "Read offline")
            self.assertEqual(self.client.get("/health/").status_code, 503)
            self.assertEqual(self.client.head("/health/").status_code, 503)
            self.assertEqual(self.client.post(reverse("admin:login")).status_code, 503)
            self.assertEqual(self.client.post(reverse("comment_profile")).status_code, 503)
            with self.assertRaises(ConnectionError):
                cache.get("outside-request")

        with patch("redis.Redis.execute_command", return_value=0):
            self.assertEqual(self.client.get("/health/").status_code, 200)
