#!/bin/sh
set -eu

# Don't hide an existing volume's files behind a new, empty uploads folder.
if [ "${MEDIA_STORAGE:-local}" = local ] && [ "${MEDIA_ROOT:-}" = "/srv/django-redefine-blog/media/uploads" ] && [ ! -d "$MEDIA_ROOT" ]; then
    if [ -n "$(ls -A /srv/django-redefine-blog/media)" ]; then
        echo "Existing media volume. See DEPLOYMENT.md before switching to media/uploads." >&2
        exit 1
    fi
    mkdir -p "$MEDIA_ROOT"
fi

python manage.py migrate --noinput
python manage.py collectstatic --noinput
python manage.py rebuild_search_index

exec "$@"
