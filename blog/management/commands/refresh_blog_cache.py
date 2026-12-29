from django.core.management.base import BaseCommand, CommandError

from blog.services.archive_media import refresh_cache


class Command(BaseCommand):
    help = "Refresh shared blog caches without reimporting the database or uploads."

    def handle(self, *args, **options):
        try:
            refresh_cache()
        except Exception as error:
            raise CommandError(f"Cache refresh failed: {error}") from error
        self.stdout.write(self.style.SUCCESS("Blog caches refreshed."))
