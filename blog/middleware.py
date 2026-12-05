import hashlib
import logging
from datetime import timedelta
from ipaddress import ip_address

from django.conf import settings
from django.core.cache import cache
from django.middleware.locale import LocaleMiddleware
from django.utils import timezone, translation
from django.utils.cache import patch_vary_headers
from .models import TrafficModel, UserProfile
from .services.traffic import store_visit

logger = logging.getLogger(__name__)

TRAFFIC_EXCLUDED_PREFIXES = (
    "/static/",
    "/resources/",
    "/admin/",
    "/api/",
    "/comments/",
    "/favicon.ico",
)

TRAFFIC_BOTS = (
    "googlebot",
    "bingbot",
    "baiduspider",
    "yandexbot",
    "sosospider",
    "sogou",
    "360spider",
    "duckduckgo",
    "ia_archiver",
    "slurp",
    "facebookexternalhit",
    "twitterbot",
    "linkedinbot",
    "whatsapp",
    "telegrambot",
    "slackbot",
    "discordbot",
    "redditbot",
    "curl",
    "wget",
    "python",
    "httpclient",
    "urllib",
    "requests",
    "aiohttp",
    "java",
    "go-http-client",
    "node-fetch",
    "axios",
    "php",
    "lighthouse",
    "gtmetrix",
    "pingdom",
    "sentry",
    "updown",
    "statuscake",
    "newrelic",
    "headless",
    "chrome-lighthouse",
    "bot",
    "spider",
    "crawler",
    "scrap",
    "scan",
    "audit",
    "monitor",
    "semrushbot",
    "ahrefsbot",
    "dotbot",
    "rogerbot",
    "exabot",
)


def _is_navigation(request):
    """Reject background probes in production without excluding old browsers in development."""
    if not getattr(settings, "TRAFFIC_REQUIRE_BROWSER_NAVIGATION", False):
        return True
    return (
        request.headers.get("Sec-Fetch-Dest", "").lower() == "document"
        and request.headers.get("Sec-Fetch-Mode", "").lower() == "navigate"
    )


def record_request_traffic(request, *, require_browser_navigation=None):
    """Record a human-looking page navigation once per address and path each hour."""
    path = request.path_info or request.path or "/"
    if request.method != "GET" or path.startswith(TRAFFIC_EXCLUDED_PREFIXES):
        return False
    if require_browser_navigation is None:
        require_browser_navigation = getattr(
            settings, "TRAFFIC_REQUIRE_BROWSER_NAVIGATION", False
        )
    if require_browser_navigation and not _is_navigation(request):
        return False

    ua = request.META.get("HTTP_USER_AGENT", "").lower()
    client_ip = get_client_ip(request)
    if not client_ip or not ua or any(bot in ua for bot in TRAFFIC_BOTS):
        return False

    digest = hashlib.sha256(f"{client_ip}\0{path}".encode("utf-8")).hexdigest()
    dedupe_key = f"blog:traffic:hour:{digest}"
    try:
        if not cache.add(dedupe_key, True, 60 * 60):
            return False
        store_visit(path, client_ip, ua[:255])
    except Exception:
        cache.delete(dedupe_key)
        logger.exception("Failed to record traffic")
        return False

    try:
        cleanup_key = "blog:traffic:retention-cleanup"
        if cache.add(cleanup_key, True, 60 * 60):
            retention_days = max(int(settings.TRAFFIC_RETENTION_DAYS), 1)
            cutoff = timezone.now() - timedelta(days=retention_days)
            expired_ids = list(
                TrafficModel.objects.filter(created_at__lt=cutoff)
                .order_by("created_at")
                .values_list("pk", flat=True)[:1000]
            )
            if expired_ids:
                TrafficModel.objects.filter(pk__in=expired_ids).delete()
            if len(expired_ids) < 1000:
                cache.set(cleanup_key, True, 24 * 60 * 60)
    except Exception:
        # The visit is already committed. Preserve its deduplication key.
        logger.exception("Failed to prune traffic detail")
    return True


class RegionLocaleMiddleware(LocaleMiddleware):
    """Choose a regional default while preserving the reader's own choice."""

    DEFAULT_LANGUAGE_MAP = {
        "CN": "zh-hans",
        "TW": "zh-tw",
        "HK": "zh-hk",
        # Macau uses the Hong Kong Traditional Chinese catalogue until a
        # dedicated Macau translation is added.
        "MO": "zh-hk",
    }

    def process_request(self, request):
        cookie_name = settings.LANGUAGE_COOKIE_NAME
        if (
            not getattr(settings, "REGION_LANGUAGE_DETECTION", True)
            or cookie_name in request.COOKIES
        ):
            return super().process_request(request)

        language_map = getattr(
            settings, "REGION_LANGUAGE_MAP", self.DEFAULT_LANGUAGE_MAP
        )
        for header in getattr(settings, "REGION_LANGUAGE_HEADERS", ()):
            country_code = (
                request.headers.get(header, "").split(",", 1)[0].strip().upper()
            )
            language = language_map.get(country_code)
            if language and translation.check_for_language(language):
                translation.activate(language)
                request.LANGUAGE_CODE = language
                request._region_language_header = header
                return None

        return super().process_request(request)

    def process_response(self, request, response):
        response = super().process_response(request, response)
        region_header = getattr(request, "_region_language_header", "")
        if region_header:
            patch_vary_headers(response, (region_header,))
        return response


class LanguagePreferenceMiddleware:
    """Remember the active interface language for account email."""

    session_key = "blog_profile_language"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not request.user.is_authenticated:
            return response

        language = (translation.get_language() or settings.LANGUAGE_CODE).lower()
        supported = {code.lower() for code, _name in settings.LANGUAGES}
        if language not in supported or request.session.get(self.session_key) == language:
            return response

        UserProfile.objects.filter(user_id=request.user.pk).exclude(
            language_code=language
        ).update(language_code=language)
        request.session[self.session_key] = language
        return response


def get_client_ip(request):
    candidate = request.META.get("REMOTE_ADDR", "")
    if getattr(settings, "TRUST_X_FORWARDED_FOR", False):
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            candidate = forwarded.split(",", 1)[0].strip()
    try:
        return str(ip_address(candidate))
    except ValueError:
        return None


class TrafficModelMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        content_type = response.get("Content-Type", "").lower()
        if (
            request.method == "GET"
            and response.status_code == 200
            and content_type.startswith("text/html")
        ):
            record_request_traffic(request)
            from .services.accounts import maybe_clean_unverified
            from .services.images import maybe_clean_images

            maybe_clean_unverified()
            maybe_clean_images()

        return response
