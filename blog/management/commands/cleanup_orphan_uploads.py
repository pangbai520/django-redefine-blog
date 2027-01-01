from datetime import timedelta

from django.apps import apps
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import FileField
from django.utils import timezone

from blog.entities.articles import ARTICLE_DRAFT_AGE
from blog.models import ArticleDraft, CommentImage, EditorImage, EditorImageLease
from blog.services.editor_images import IMAGE_RE, image_referenced, rebuild_refs
from blog.services.media_storage import walk_files


def referenced_files():
    names = set()
    for model in apps.get_models():
        for field in model._meta.fields:
            if not isinstance(field, FileField):
                continue
            values = (
                model._default_manager.exclude(**{field.name: ""})
                .values_list(field.name, flat=True)
                .iterator()
            )
            names.update(str(value) for value in values if value)
    return names


def old_storage_orphans(cutoff):
    references = referenced_files()
    seen = set()
    for prefix in settings.MEDIA_MANAGED_PREFIXES:
        for name in walk_files(default_storage, prefix):
            # rebuild_refs indexes these files before a real run, so previews
            # must not classify them as untracked storage orphans.
            if IMAGE_RE.fullmatch(name):
                continue
            if name in seen or name in references:
                continue
            seen.add(name)
            try:
                modified = default_storage.get_modified_time(name)
            except (FileNotFoundError, NotImplementedError, OSError):
                continue
            if timezone.is_naive(modified):
                modified = timezone.make_aware(
                    modified,
                    timezone.get_current_timezone(),
                )
            if modified < cutoff:
                yield name


class Command(BaseCommand):
    help = "Delete unreferenced comment and article-editor images after a grace period."

    def add_arguments(self, parser):
        parser.add_argument(
            "--older-than-hours",
            type=int,
            default=24,
            help="Delete unattached comment images after this many hours (default: 24).",
        )
        parser.add_argument(
            "--draft-hours",
            type=int,
            default=72,
            help="Delete unsaved article images after this many hours (default: 72).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report matching rows without deleting files or database records.",
        )
        parser.add_argument(
            "--skip-storage-scan",
            action="store_true",
            help="Skip the final scan for untracked objects in managed media folders.",
        )

    def handle(self, *args, **options):
        hours = options["older_than_hours"]
        draft_hours = options["draft_hours"]
        if hours < 1 or draft_hours < 1:
            self.stderr.write(
                self.style.ERROR("Cleanup periods must be at least 1 hour.")
            )
            return
        comment_cutoff = timezone.now() - timedelta(hours=hours)
        draft_cutoff = timezone.now() - timedelta(hours=draft_hours)
        if not options["dry_run"]:
            ArticleDraft.objects.filter(updated_at__lte=timezone.now() - ARTICLE_DRAFT_AGE).delete()
            EditorImageLease.objects.filter(created_at__lt=draft_cutoff).delete()
            rebuild_refs()
        uploads = CommentImage.objects.filter(
            comment__isnull=True, created_at__lt=comment_cutoff
        )
        comment_count = uploads.count()
        # In preview mode, ignore stale materialized refs and expired leases
        # without modifying either table. Always check the source content.
        candidates = EditorImage.objects.filter(created_at__lt=draft_cutoff).exclude(
            leases__created_at__gte=draft_cutoff
        )
        editor_images = [
            image for image in candidates.iterator()
            if not image_referenced(image, check_refs=not options["dry_run"])
        ]
        editor_count = len(editor_images)
        storage_orphans = (
            []
            if options["skip_storage_scan"]
            else list(old_storage_orphans(draft_cutoff))
        )
        storage_count = len(storage_orphans)
        if options["dry_run"]:
            self.stdout.write(
                f"{comment_count} comment image(s) and {editor_count} article "
                f"image(s), plus {storage_count} untracked storage object(s), "
                "would be deleted."
            )
            return
        for upload in uploads.iterator():
            upload.delete()
        editor_count = 0
        for candidate in editor_images:
            # An editor may have picked this image since the initial scan.
            with transaction.atomic():
                image = EditorImage.objects.select_for_update().filter(pk=candidate.pk).first()
                if image and not image.leases.exists() and not image_referenced(image):
                    image.delete()
                    editor_count += 1
        if storage_orphans:
            # An upload can reuse an existing hash while the storage scan runs.
            storage_orphans = set(storage_orphans) - referenced_files()
            storage_count = len(storage_orphans)
            for name in storage_orphans:
                default_storage.delete(name)
        self.stdout.write(
            self.style.SUCCESS(
                f"Deleted {comment_count} comment image(s) and "
                f"{editor_count} article image(s), plus {storage_count} "
                "untracked storage object(s)."
            )
        )
