"""Allow reading and signing out without Redis. Keep writes and rate limits strict."""
from contextvars import ContextVar

from django.core.cache import cache
from django.core.cache.backends.base import DEFAULT_TIMEOUT
from django.core.cache.backends.redis import RedisCache
from django.http import JsonResponse
from django.urls import reverse
from redis.exceptions import ConnectionError, TimeoutError


# None outside a page request. Stop retrying after the first failed lookup.
offline = ContextVar("redis_offline", default=None)


def redis_middleware(get_response):
    def middleware(request):
        # Logout only needs the database session. Keep Django's CSRF checks and views.
        is_logout = request.method == "POST" and request.path in (
            reverse("admin:logout"), reverse("comment_logout"),
        )
        if request.method not in ("GET", "HEAD") and not is_logout:
            # Check before accepting a write that needs throttling or invalidation.
            try:
                cache.has_key("blog:ready")
            except (ConnectionError, TimeoutError):
                return JsonResponse({"status": "unavailable"}, status=503)
            return get_response(request)

        token = offline.set(False)
        try:
            return get_response(request)
        finally:
            offline.reset(token)

    return middleware


class BlogRedisCache(RedisCache):
    def _read_through(self, fallback, operation, *args):
        if not offline.get():
            try:
                return operation(*args)
            except (ConnectionError, TimeoutError):
                if offline.get() is None:
                    raise
                offline.set(True)
        return fallback

    def get(self, key, default=None, version=None):
        return self._read_through(default, super().get, key, default, version)

    def get_many(self, keys, version=None):
        return self._read_through({}, super().get_many, keys, version)

    def set(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        return self._read_through(None, super().set, key, value, timeout, version)

    def add(self, key, value, timeout=DEFAULT_TIMEOUT, version=None):
        # False means the key exists. None means there is no counter to increment.
        return self._read_through(None, super().add, key, value, timeout, version)

    def delete(self, key, version=None):
        return self._read_through(False, super().delete, key, version)

    def delete_many(self, keys, version=None):
        return self._read_through(None, super().delete_many, keys, version)
