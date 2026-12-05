"""
WSGI config for django-redefine-blog.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.0/howto/deployment/wsgi/
"""

import logging
import os

from django.conf import settings
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_production")

application = get_wsgi_application()

if not settings.DEBUG and settings.CACHES["default"]["BACKEND"].endswith(".LocMemCache"):
    logging.getLogger(__name__).warning(
        "LocMemCache is private to each worker. Use one worker or configure "
        "CACHE_BACKEND=redis and CACHE_URL for shared cache invalidation, "
        "page-view deduplication, and cache-backed limits."
    )
