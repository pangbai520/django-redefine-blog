from django.core.management.base import BaseCommand

from blog.services.archive_media import refresh_cache


class Command(BaseCommand):
    help = "Clear blog page, search, Markdown and recommendation caches."

    def handle(self, *args, **options):
        refresh_cache()
        self.stdout.write(self.style.SUCCESS("Blog cache cleared."))
