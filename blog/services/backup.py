import hashlib
import json
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from io import StringIO
from pathlib import Path, PurePosixPath

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db.models.signals import post_delete

from blog.services.archive_media import (
    preserve_exclusions, refresh_cache, restore_summary, restore_transaction,
    target_conflicts, validate_media, write_media,
)
from blog.models import ArticleModel, CommentBadge, TrafficTotal, UserProfile
from blog.services.traffic import seed_legacy_totals

from .media_storage import (
    is_local,
    local_name,
    recovery_directory,
    restore_directory,
    rollback_local,
    rollback_storage,
    swap_media as _swap_media,
    walk_files,
)

ARCHIVE_FORMAT = "django-redefine-blog-data"
LEGACY_ARCHIVE_FORMATS = {
    "django-redefine-blog-data",
    "pangbaiblog-portable-data",
}
SUPPORTED_ARCHIVE_FORMATS = {ARCHIVE_FORMAT, *LEGACY_ARCHIVE_FORMATS}
ARCHIVE_VERSION = 1


def _media_files(exclude=()):
    excluded = {
        name
        for path in exclude
        if (name := local_name(default_storage, Path(path))) is not None
    }
    if is_local(default_storage):
        names = walk_files(default_storage)
    else:
        names = (
            name
            for prefix in settings.MEDIA_MANAGED_PREFIXES
            for name in walk_files(default_storage, prefix)
        )
    return sorted({name for name in names if name not in excluded})


def _archive_path(value):
    path = Path(value).expanduser().resolve()
    for root in (settings.MEDIA_ROOT, settings.STATIC_ROOT):
        if root and path.is_relative_to(Path(root).resolve()):
            raise CommandError("Choose a backup location outside media and static directories.")
    return path


def export_archive(output_path, include_traffic=False):
    """Export database content and uploaded files into one portable archive."""
    output_path = _archive_path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    serialized = StringIO()
    excludes = [] if include_traffic else ["blog.trafficmodel"]
    call_command(
        "dumpdata",
        "auth.Group",
        "auth.User",
        "blog",
        natural_foreign=True,
        natural_primary=True,
        exclude=excludes,
        indent=2,
        stdout=serialized,
    )
    payload = serialized.getvalue().encode("utf-8")
    media_files = _media_files(exclude=(output_path,))
    manifest = {
        "format": ARCHIVE_FORMAT,
        "version": ARCHIVE_VERSION,
        "data_sha256": hashlib.sha256(payload).hexdigest(),
        "includes_traffic": include_traffic,
        "media_files": len(media_files),
    }
    with tempfile.TemporaryDirectory(dir=output_path.parent) as staging:
        temporary = Path(staging) / "backup.zip"
        temporary.touch(mode=0o600)
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("data.json", payload)
            write_media(archive, manifest, media_files, payload)
        temporary.replace(output_path)
    return manifest


def _validate_archive(archive):
    try:
        manifest = json.loads(archive.read("manifest.json"))
        payload = archive.read("data.json")
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CommandError(
            "This is not a valid Django Redefine Blog data archive."
        ) from exc
    if not isinstance(manifest, dict):
        raise CommandError("This is not a valid Django Redefine Blog data archive.")
    archive_type = manifest.get("format")
    archive_ver = manifest.get("version")
    if archive_type not in SUPPORTED_ARCHIVE_FORMATS or archive_ver != ARCHIVE_VERSION:
        raise CommandError("The archive format or version is not supported.")
    if hashlib.sha256(payload).hexdigest() != manifest.get("data_sha256"):
        raise CommandError("The archive database payload is corrupted.")
    member_names = set()
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        if member.filename in member_names:
            raise CommandError("The archive contains a duplicate file path.")
        member_names.add(member.filename)
        if path.is_absolute() or ".." in path.parts:
            raise CommandError("The archive contains an unsafe file path.")
        if member.filename not in {"manifest.json", "data.json"} and path.parts[:1] != (
            "media",
        ):
            raise CommandError("The archive contains an unexpected file.")
    return manifest, payload


def _has_data():
    return any(
        model.objects.exists() for model in apps.get_app_config("blog").get_models()
    )


def _clear_data():
    # reverse registration order so child rows disappear before their parents
    for model in reversed(list(apps.get_app_config("blog").get_models())):
        model.objects.all().delete()


@contextmanager
def _suspend_cleanup():
    """Keep django-cleanup from deleting files while a full archive is restored."""
    try:
        from django_cleanup import cache as cleanup_cache
        from django_cleanup import handlers as cleanup_handlers
    except ImportError:  # pragma: no cover - django-cleanup is a required dependency
        yield
        return

    disconnected = []
    for model in cleanup_cache.cleanup_models():
        dispatch_uid = (
            f"post_delete_django_cleanup_{cleanup_cache.get_model_name(model)}"
        )
        if post_delete.disconnect(sender=model, dispatch_uid=dispatch_uid):
            disconnected.append((model, dispatch_uid))
    try:
        yield
    finally:
        for model, dispatch_uid in disconnected:
            post_delete.connect(
                cleanup_handlers.delete_all_post_delete,
                sender=model,
                dispatch_uid=dispatch_uid,
            )


def _extract_media(archive, destination_root):
    destination_root.mkdir(parents=True, exist_ok=True)
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        if member.is_dir() or path.parts[:1] != ("media",):
            continue
        relative = Path(*path.parts[1:])
        destination = (destination_root / relative).resolve()
        try:
            destination.relative_to(destination_root)
        except ValueError as exc:  # defensive; _validate_archive checks this too
            raise CommandError("The archive contains an unsafe media path.") from exc
        destination.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member, "r") as source, destination.open("xb") as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)


def _load_fixture(fixture, replace):
    if replace:
        _clear_data()
    from blog.signals import ensure_badge
    from .search import index_article

    call_command("loaddata", str(fixture), verbosity=0)
    # Fixtures own their primary keys. Fill gaps in older archives only after
    # all profiles, badge translations and assignments have been restored.
    missing = get_user_model().objects.filter(is_active=True, profile__isnull=True)
    UserProfile.objects.bulk_create(
        [UserProfile(user_id=pk) for pk in missing.values_list("pk", flat=True)],
        batch_size=500,
    )
    for badge in CommentBadge.objects.filter(is_owner_badge=True, enabled=True):
        ensure_badge(badge)
    ArticleModel.objects.in_state("scheduled").update(publication_pending=True)
    for article in ArticleModel.objects.all().iterator(chunk_size=200):
        index_article(article)
    if not TrafficTotal.objects.exists():
        seed_legacy_totals()


def import_archive(input_path, replace=False, *, check=False):
    """Restore a portable archive into an empty or explicitly replaced blog."""
    input_path = _archive_path(input_path)
    if not input_path.is_file():
        raise CommandError(f"Archive not found: {input_path}")
    if _has_data() and not replace and not check:
        raise CommandError(
            "Blog data already exists; pass --replace to restore this archive."
        )

    media_root = Path(settings.MEDIA_ROOT).resolve()
    local_storage = is_local(default_storage)
    if local_storage and media_root.is_mount():
        raise CommandError("MEDIA_ROOT is a mount point. Use a directory inside the volume before restoring.")
    temporary_parent = (
        media_root.parent if local_storage else Path(tempfile.gettempdir())
    )
    temporary_parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="django-redefine-import-",
        dir=temporary_parent,
        ignore_cleanup_errors=True,
    ) as temporary:
        temporary_root = Path(temporary)
        staged_media = temporary_root / "media"
        fixture = temporary_root / "data.json"
        try:
            with zipfile.ZipFile(input_path, "r") as archive:
                manifest, payload = _validate_archive(archive)
                fixture.write_bytes(payload)
                _extract_media(archive, staged_media)
        except (OSError, zipfile.BadZipFile) as exc:
            raise CommandError("The archive could not be read completely.") from exc

        prefixes = validate_media(manifest, payload, staged_media)
        if check or not replace:
            conflicts = target_conflicts(staged_media, media_root if local_storage else None, prefixes)
            if check:
                return restore_summary(manifest, payload) + " " + (conflicts or "No media conflicts.")
            if conflicts:
                raise CommandError(f"{conflicts} Pass --replace to replace existing media.")
        # Keep remote originals beside the archive, even in a disposable container.
        recovery_parent = input_path.parent if replace and not local_storage else temporary_parent
        with recovery_directory(recovery_parent) as recovery:
            if local_storage:
                previous_media = recovery / "previous-media"
                preserve_exclusions(media_root, staged_media, prefixes)
                media_swapped = False
                had_previous_media = False
                try:
                    with _suspend_cleanup(), restore_transaction():
                        _load_fixture(fixture, replace)
                        had_previous_media = _swap_media(
                            staged_media, media_root, previous_media, replace=replace
                        )
                        media_swapped = True
                except Exception:
                    if media_swapped:
                        rollback_local(media_root, previous_media if had_previous_media else None, staged_media)
                    raise
            else:
                changes = []
                try:
                    changes = restore_directory(
                        staged_media,
                        default_storage,
                        recovery,
                        replace=replace,
                    )
                    with _suspend_cleanup(), restore_transaction():
                        _load_fixture(fixture, replace)
                except Exception:
                    rollback_storage(changes, default_storage)
                    raise
    try:
        refresh_cache()
    except Exception as error:
        raise CommandError(
            "Restore committed, but the cache refresh failed. Do not repeat the import. "
            "Run python manage.py refresh_blog_cache after fixing the cache connection. "
            f"Error: {error}", returncode=2,
        ) from error
    return manifest
