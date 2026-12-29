"""Portable media inventory and the commit boundary shared by backup variants."""
import hashlib
import json
import logging
import re
import shutil
from contextlib import contextmanager
from contextvars import ContextVar

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.storage import default_storage
from django.core.management.base import CommandError
from django.db import models, transaction

from .media_storage import clean_name, walk_files

logger = logging.getLogger(__name__)
restoring = ContextVar("restoring_media", default=False)


def target_conflicts(staged, local_root, prefixes):
    """Local restores swap a tree. Remote restores replace individual keys."""
    incoming = {p.relative_to(staged).as_posix() for p in staged.rglob("*") if p.is_file()}
    if local_root is None:
        overwritten = sorted(name for name in incoming if default_storage.exists(name))
        removed = []
    else:
        existing = {name for name in walk_files(default_storage) if not omitted(name, prefixes)}
        overwritten = sorted(existing & incoming)
        removed = sorted(existing - incoming)

    def describe(label, names):
        sample = " (" + ", ".join(names[:3]) + ")" if names else ""
        return f"{label}: {len(names)}{sample}."

    summary = describe("Overwritten", overwritten) + " " + describe("Removed", removed)
    if local_root is not None and local_root.exists() and any(local_root.iterdir()):
        return "Non-empty media directory. " + summary
    return summary if overwritten else ""


def restore_summary(manifest, payload):
    accounts = {row["fields"]["username"] for row in json.loads(payload) if row["model"] == "auth.user"}
    retained = get_user_model().objects.exclude(username__in=accounts)
    prefixes = ", ".join(manifest.get("excluded_media_prefixes", [])) or "none"
    return (f"Media files: {manifest['media_files']}. Excluded prefixes: {prefixes}. "
            f"Additional accounts retained: {retained.count()} "
            f"({retained.filter(is_superuser=True).count()} superusers).")


def omitted(name, prefixes):
    return any(name == p or name.startswith(p + "/") for p in prefixes)


def media_references(payload):
    """Inspect the serialized snapshot, including drafts and older revisions."""
    try:
        rows = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise CommandError("Invalid database snapshot.") from exc
    if not isinstance(rows, list):
        raise CommandError("Invalid database snapshot.")
    roots = {"/resources/", settings.MEDIA_URL.rstrip("/") + "/"}
    pattern = re.compile(
        r"""(?:^|[\s('"=<])(?:%s)((?:content-images|editor)/[a-f0-9]{64}\.(?:png|jpe?g|webp|gif))"""
        % "|".join(map(re.escape, roots)), re.I,
    )
    files = {}
    for row in rows:
        label = row["model"]
        fields = row["fields"]
        if label not in files:
            model = apps.get_model(label)
            files[label] = [f.name for f in model._meta.fields if isinstance(f, models.FileField)]
        for field in files[label]:
            if fields.get(field):
                yield clean_name(fields[field])
        if label == "blog.articledraft":
            fields = fields.get("fields") or {}
        if label in {"blog.articlemodel", "blog.articlerevision", "blog.articledraft",
                     "blog.standalonepage", "blog.standalonepagetranslation"}:
            for field in ("content", "excerpt"):
                yield from pattern.findall(fields.get(field) or "")


def check_references(payload, names, prefixes):
    missing = sorted(name for name in set(media_references(payload)) - set(names)
                     if not omitted(name, prefixes))
    if missing:
        raise CommandError(f"Missing {len(missing)} referenced media file(s): " + ", ".join(missing[:10]))


def write_media(archive, manifest, names, payload):
    check_references(payload, names, manifest.get("excluded_media_prefixes", ()))
    inventory = {}
    for name in names:
        digest = hashlib.sha256()
        size = 0
        with default_storage.open(name, "rb") as source, archive.open("media/" + name, "w") as target:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
                size += len(chunk)
                digest.update(chunk)
        inventory[name] = {"size": size, "sha256": digest.hexdigest()}
    manifest["media_index"] = inventory
    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))


def validate_media(manifest, payload, directory):
    names = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
    if len(names) != manifest.get("media_files"):
        raise CommandError("The archive media manifest does not match its contents.")
    prefixes = manifest.get("excluded_media_prefixes", [])
    if not isinstance(prefixes, list) or any(
        not isinstance(p, str) or not p or p == "." or ":" in p or clean_name(p) != p for p in prefixes
    ):
        raise CommandError("Invalid excluded media prefixes.")
    if any(omitted(name, prefixes) for name in names):
        raise CommandError("An excluded directory contains archived files.")
    check_references(payload, names, prefixes)
    # Original v1 archives have only a count and ZIP CRC checks.
    if "media_index" in manifest:
        index = manifest["media_index"]
        if not isinstance(index, dict) or names != set(index):
            raise CommandError("Inconsistent media inventory.")
        for name in names:
            path = directory / name
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if index[name] != {"size": path.stat().st_size, "sha256": digest}:
                raise CommandError(f"Media checksum mismatch: {name}")
    return prefixes


def preserve_exclusions(root, staged, prefixes):
    # Copy only existing, explicitly excluded media. Never follow directory links.
    if prefixes:
        for name in walk_files(default_storage):
            if omitted(name, prefixes):
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(root / name, target)


@contextmanager
def restore_transaction():
    """Only failures before COMMIT may trigger the caller's storage rollback."""
    committed = False

    def mark_committed():
        nonlocal committed
        committed = True

    token = restoring.set(True)
    try:
        with transaction.atomic(durable=True):
            # Register first, before fixture signals can queue their callbacks.
            transaction.on_commit(mark_committed)
            yield
    except Exception:
        if not committed:
            raise
        logger.exception("Restore committed. A follow-up action failed. Check cleanup and caches.")
    finally:
        restoring.reset(token)


def refresh_cache():
    from blog.cache_utils import invalidate_content_caches
    from blog.services.owner import OWNER_CACHE_KEY
    from blog.services.traffic import TRAFFIC_CACHE_KEY

    cache.delete_many((
        "actived_site_config", "site_stats_counts", TRAFFIC_CACHE_KEY,
        OWNER_CACHE_KEY, "total_word_count",
    ))
    invalidate_content_caches()
