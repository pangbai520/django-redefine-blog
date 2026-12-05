import hashlib
import json
from datetime import timedelta
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

from django.conf import settings
from django.apps import apps
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django.utils import timezone

from ..context_processors import site_stats_processor
from ..models import TrafficModel, TrafficTotal
from ..services.traffic import lifetime_totals, store_visit


class TrafficSecurityTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_repeat_visits(self):
        headers = {
            "HTTP_USER_AGENT": "Mozilla/5.0 Real Browser",
            "REMOTE_ADDR": "192.0.2.90",
        }

        self.client.get("/", **headers)
        self.client.get("/", **headers)

        self.assertEqual(TrafficModel.objects.filter(path="/").count(), 1)
        self.assertEqual(lifetime_totals(), {"site_pv": 1, "site_uv": 1})

    @override_settings(TRAFFIC_RETENTION_DAYS=30)
    def test_traffic_retention(self):
        store_visit("/old/", "192.0.2.91", "Browser")
        store_visit("/second-old/", "192.0.2.92", "Browser")
        store_visit("/third-old/", "192.0.2.92", "Browser")
        old = TrafficModel.objects.get(path="/old/")
        TrafficModel.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=31)
        )
        self.assertEqual(site_stats_processor(None)["site_pv"], 3)

        self.client.get(
            "/",
            HTTP_USER_AGENT="Mozilla/5.0 Real Browser",
            REMOTE_ADDR="192.0.2.92",
        )

        self.assertFalse(TrafficModel.objects.filter(pk=old.pk).exists())
        stats = site_stats_processor(None)
        self.assertEqual((stats["site_pv"], stats["site_uv"]), (4, 2))
        store_visit("/returned/", "192.0.2.91", "Browser")
        self.assertEqual(lifetime_totals(), {"site_pv": 5, "site_uv": 2})

    def test_detail_rollback(self):
        store_visit("/", "192.0.2.91", "Browser")
        with patch.object(TrafficModel.objects, "create", side_effect=DatabaseError):
            with self.assertRaises(DatabaseError):
                store_visit("/failed/", "192.0.2.91", "Browser")
        self.assertEqual(lifetime_totals(), {"site_pv": 1, "site_uv": 1})

    def test_migration_backfill(self):
        for path, address in (
            ("/", "2001:db8::1"),
            ("/about/", "2001:0db8:0:0:0:0:0:1"),
            ("/", "192.0.2.91"),
        ):
            TrafficModel.objects.create(path=path, ip=address)
        migration = import_module("blog.migrations.0024_traffic_totals")
        migration.seed_totals(apps, SimpleNamespace(connection=connection))
        self.assertEqual(lifetime_totals(), {"site_pv": 3, "site_uv": 2})

    def test_backup_totals(self):
        with TemporaryDirectory(dir=settings.BASE_DIR) as directory:
            with override_settings(MEDIA_ROOT=Path(directory) / "media"):
                store_visit("/old/", "192.0.2.91", "Browser")
                store_visit("/recent/", "192.0.2.91", "Browser")
                TrafficModel.objects.filter(path="/old/").delete()
                for include in (True, False):
                    call_command(
                        "backup_blog", directory=directory, include_traffic=include,
                        stdout=StringIO(),
                    )
                    archive = max(Path(directory).glob("blog-backup-*.zip"))
                    call_command("import_blog", str(archive), replace=True, stdout=StringIO())
                    self.assertEqual(lifetime_totals(), {"site_pv": 2, "site_uv": 1})
                    self.assertEqual(TrafficModel.objects.count(), int(include))

    def test_legacy_backup(self):
        with TemporaryDirectory(dir=settings.BASE_DIR) as directory:
            with override_settings(MEDIA_ROOT=Path(directory) / "media"):
                store_visit("/recent/", "192.0.2.91", "Browser")
                archive = Path(directory) / "new.zip"
                call_command("export_blog", str(archive), include_traffic=True, stdout=StringIO())
                with ZipFile(archive) as source:
                    manifest = json.loads(source.read("manifest.json"))
                    rows = json.loads(source.read("data.json"))
                rows = [row for row in rows if row["model"] != "blog.traffictotal"]
                payload = json.dumps(rows).encode("utf-8")
                manifest["data_sha256"] = hashlib.sha256(payload).hexdigest()
                old = Path(directory) / "old.zip"
                with ZipFile(old, "w") as output:
                    output.writestr("data.json", payload)
                    output.writestr("manifest.json", json.dumps(manifest))
                TrafficTotal.objects.all().update(page_views=999)
                call_command("import_blog", str(old), replace=True, stdout=StringIO())
                self.assertEqual(lifetime_totals(), {"site_pv": 1, "site_uv": 1})
