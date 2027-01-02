from importlib.util import find_spec
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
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
            with self.assertRaises(ConnectionError):
                cache.get("outside-request")

        with patch("redis.Redis.execute_command", return_value=0):
            self.assertEqual(self.client.get("/health/").status_code, 200)
