from django.utils.text import slugify


def unicode_slugify(value):
    # AutoSlugField adds its usual numeric suffix on collisions.
    return slugify(value, allow_unicode=True) or "item"
