import hashlib
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache as memoize, wraps

from django.core.cache import cache
from django.utils import timezone
from django.views.decorators.cache import cache_page

SITE_CONFIG_KEY = "site-config:v2"
CACHE_NAMESPACES = ("content", "search", "recommendations")


_page_data = ContextVar("page_data", default=None)


@contextmanager
def page_cache():
    """Share lookups between cards on one page, never between requests."""
    token = _page_data.set({})
    try:
        yield
    finally:
        _page_data.reset(token)


def per_page(load):
    @wraps(load)
    def get(*args, **kwargs):
        data = _page_data.get()
        if data is None:
            return load(*args, **kwargs)
        if load not in data:
            data[load] = memoize(load)
        return data[load](*args, **kwargs)

    return get


@per_page
def cache_version(namespace):
    key = f"blog-cache-version:{namespace}"
    version = cache.get(key)

    if version is None:
        cache.add(key, 1, None)
        version = cache.get(key, 1)

    return version


def bump_cache_version(namespace):
    key = f"blog-cache-version:{namespace}"
    if cache.add(key, 2, None) is False:
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 2, None)


def invalidate_content_caches():
    for namespace in CACHE_NAMESPACES:
        bump_cache_version(namespace)
    cache.delete_many(("total_word_count", "site_stats_counts"))


def publication_window(default_timeout):
    """Bind the key and the expiration to the same next publication."""
    from .models import ArticleModel

    now = timezone.now()
    upcoming = (
        ArticleModel.objects.in_state("scheduled", now)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if upcoming is None:
        return "open", default_timeout
    # Round down so a downstream cache cannot outlive the scheduled time.
    return upcoming.isoformat(), min(default_timeout, int((upcoming - now).total_seconds()))


def published_cache_timeout(default_timeout):
    return publication_window(default_timeout)[1]


def cached_listing(name, queryset, timeout=600):
    """Share only public rows. The page also contains each visitor's CSRF form."""
    window, timeout = publication_window(timeout)
    key = query_cache_key("content", f"listing:{name}:{window}")
    return cache.get_or_set(key, lambda: list(queryset), timeout)


def versioned_cache_page(namespace, timeout=3600):
    """Cache a public view until its content version or publish window changes."""

    def decorator(view):
        def wrapped(request, *args, **kwargs):
            version = cache_version(namespace)
            window, effective_timeout = publication_window(timeout)
            key_prefix = f"blog:{namespace}:v{version}:{window}"
            return cache_page(effective_timeout, key_prefix=key_prefix)(view)(
                request, *args, **kwargs
            )

        return wrapped

    return decorator


def query_cache_key(namespace, value):
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"blog:{namespace}:v{cache_version(namespace)}:{digest}"
