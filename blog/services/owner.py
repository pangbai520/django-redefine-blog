from django.core.cache import cache
from django.db import connection

from blog.entities.accounts import UserProfile


OWNER_CACHE_KEY = "blog:owner-identity"


def owner_identity():
    # Avoid caching uncommitted identity data in a shared cache.
    use_cache = not connection.in_atomic_block
    data = cache.get(OWNER_CACHE_KEY) if use_cache else None
    if data is None:
        row = (
            UserProfile.objects.filter(user__is_superuser=True, user__is_active=True)
            .order_by("user__date_joined", "user_id")
            .values_list("display_name", "avatar")
            .first()
        )
        data = (row[0].strip(), row[1]) if row else ("", "")
        if use_cache:
            cache.set(OWNER_CACHE_KEY, data, 60 * 60)
    name, avatar = data
    return name, UserProfile(avatar=avatar).avatar if avatar else None
