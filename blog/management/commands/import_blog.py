from django.core.management.base import BaseCommand

from blog.services.backup import import_archive


class Command(BaseCommand):
    help = "Restore a ZIP created by export_blog."

    def add_arguments(self, parser):
        parser.add_argument(
            "--check", action="store_true", dest="check_archive",
            help="Validate the archive and report media conflicts, exclusions and retained accounts without importing.",
        )
        parser.add_argument("archive", help="Source .zip path")
        parser.add_argument(
            "--replace",
            action="store_true",
            help=(
                "Replace existing blog rows and media (the entire local media directory or matching remote keys); "
                "unrelated project data is preserved."
            ),
        )

    def handle(self, *args, **options):
        if options["check_archive"]:
            self.stdout.write(import_archive(options["archive"], check=True))
            return
        manifest = import_archive(options["archive"], options["replace"])
        self.stdout.write(
            self.style.SUCCESS(
                f"Import complete: {options['archive']} ({manifest['media_files']} media files)"
            )
        )
