import logging
import os
import tempfile
from contextlib import contextmanager
import shutil
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage
from django.core.management.base import CommandError


def clean_name(name):
    """Return one storage-relative POSIX path or reject an unsafe name."""
    path = PurePosixPath(str(name).replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        raise CommandError(f"Unsafe media path: {name}")
    return path.as_posix()


def walk_files(storage=None, prefix="") -> Iterator[str]:
    """Yield files from any Django storage without requiring local paths."""
    storage = storage or default_storage
    prefix = clean_name(prefix).strip("/") if prefix else ""
    if isinstance(storage, FileSystemStorage):
        base = Path(storage.location).resolve()
        start = (base / prefix).resolve()
        try:
            start.relative_to(base)
        except ValueError as exc:
            raise CommandError(f"Unsafe media prefix: {prefix}") from exc
        if not start.exists():
            return
        for root, directories, files in os.walk(start, followlinks=False):
            root_path = Path(root)
            directories[:] = [
                name for name in directories if not (root_path / name).is_symlink()
            ]
            for name in files:
                path = root_path / name
                if not path.is_symlink():
                    yield path.relative_to(base).as_posix()
        return
    pending = [prefix]
    visited = set()
    while pending:
        folder = pending.pop()
        if folder in visited:
            continue
        visited.add(folder)
        try:
            directories, files = storage.listdir(folder)
        except (FileNotFoundError, OSError):
            continue
        for name in files:
            yield clean_name(f"{folder}/{name}" if folder else name)
        for name in directories:
            child = clean_name(f"{folder}/{name}" if folder else name).rstrip("/")
            if child and child not in visited:
                pending.append(child)


def is_local(storage=None):
    return isinstance(storage or default_storage, FileSystemStorage)


def local_name(storage, path):
    """Map a local file to a storage key, returning None when it is outside."""
    if not isinstance(storage, FileSystemStorage):
        return None
    try:
        return path.resolve().relative_to(Path(storage.location).resolve()).as_posix()
    except ValueError:
        return None


def save_exact(storage, name, source):
    """Save a key without silently accepting a renamed object."""
    name = clean_name(name)
    saved = storage.save(name, source)
    if saved == name:
        return
    try:
        storage.delete(saved)
    finally:
        raise CommandError(
            f"Storage renamed {name} to {saved}; restore cannot preserve references."
        )


class RollbackError(Exception):
    """The previous files must be kept for manual recovery."""


@contextmanager
def recovery_directory(parent):
    # Never put the only copy of live files inside the extraction directory.
    try:
        root = Path(tempfile.mkdtemp(prefix="blog-recovery-", dir=parent))
    except OSError as error:
        raise CommandError(f"Cannot create a recovery directory in {parent}: {error}") from error
    try:
        yield root
    except RollbackError as error:
        raise CommandError(f"Media rollback incomplete. Recovery directory: {root}. {error}") from error
    except Exception:
        # The caller has already rolled back, or never changed the target.
        shutil.rmtree(root, ignore_errors=True)
        raise
    else:
        try:
            shutil.rmtree(root)
        except OSError:
            logging.getLogger(__name__).warning("Restore committed. Could not remove %s", root, exc_info=True)


def rollback_local(media, previous, staged):
    try:
        if staged is not None:
            os.replace(media, staged)
        if previous is not None:
            os.replace(previous, media)
    except Exception as error:
        raise RollbackError(f"Could not restore {media}: {error}") from error


def swap_media(staged_root, media_root, previous_root, *, replace):
    had_previous = media_root.exists()
    if had_previous:
        os.replace(media_root, previous_root)
    try:
        if had_previous and not replace and any(previous_root.iterdir()):
            raise CommandError("Media changed during restore. Check the files before using --replace.")
        os.replace(staged_root, media_root)
    except Exception:
        if had_previous:
            rollback_local(media_root, previous_root, None)
        raise
    return had_previous


def restore_directory(source_root, storage=None, rollback_root=None, *, replace=False):
    """Copy staged media into a remote storage and return rollback information."""
    storage = storage or default_storage
    source_root = Path(source_root)
    rollback_root = Path(rollback_root or source_root.parent / "storage-rollback")
    changes = []
    try:
        for path in sorted(source_root.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            name = clean_name(path.relative_to(source_root).as_posix())
            previous = None
            if storage.exists(name):
                if not replace:
                    raise CommandError(f"Media already exists: {name}. Pass --replace to overwrite it.")
                previous = rollback_root / name
                previous.parent.mkdir(parents=True, exist_ok=True)
                with storage.open(name, "rb") as remote, previous.open("xb") as local:
                    shutil.copyfileobj(remote, local, length=1024 * 1024)
            changes.append((name, previous))
            if previous is not None:
                storage.delete(name)
            with path.open("rb") as source:
                save_exact(storage, name, File(source, name=name))
    except Exception:
        rollback_storage(changes, storage)
        raise
    return changes


def rollback_storage(changes, storage=None):
    storage = storage or default_storage
    errors = []
    for name, previous in reversed(changes):
        try:
            if previous is None:
                storage.delete(name)
            else:
                with previous.open("rb") as old:
                    storage.delete(name)
                    save_exact(storage, name, File(old, name=name))
        except Exception as error:
            errors.append(f"{name}: {error}")
    if errors:
        raise RollbackError("Failed to restore " + "; ".join(errors))
