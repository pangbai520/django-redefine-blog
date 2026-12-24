from django.core.management.base import BaseCommand

from blog.services.articles import dispatch_due


class Command(BaseCommand):
    help = "Notify extensions of scheduled articles which have become public."

    def handle(self, *args, **options):
        self.stdout.write(f"Dispatched {dispatch_due()} publication notice(s).")
