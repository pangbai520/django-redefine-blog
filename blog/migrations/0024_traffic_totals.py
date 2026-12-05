import hashlib

from django.db import migrations, models
from django.db.models import Count


def seed_totals(apps, schema_editor):
    traffic = apps.get_model("blog", "TrafficModel")
    total = apps.get_model("blog", "TrafficTotal")
    db = schema_editor.connection.alias
    ip_field = traffic._meta.get_field("ip")
    if total.objects.using(db).exists():
        return
    counts = traffic.objects.using(db).values("ip").annotate(pv=Count("pk")).order_by()
    batch = []
    for row in counts.iterator(chunk_size=1000):
        canonical = ip_field.get_prep_value(row["ip"])
        digest = hashlib.sha256(canonical.encode("ascii")).hexdigest()
        batch.append(total(address_digest=digest, page_views=row["pv"]))
        if len(batch) == 1000:
            total.objects.using(db).bulk_create(batch)
            batch.clear()
    total.objects.using(db).bulk_create(batch)


class Migration(migrations.Migration):
    dependencies = [("blog", "0023_preserve_comment_replies")]

    operations = [
        migrations.CreateModel(
            name="TrafficTotal",
            fields=[
                ("address_digest", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("page_views", models.PositiveBigIntegerField(default=0)),
            ],
        ),
        migrations.RunPython(seed_totals, migrations.RunPython.noop),
    ]
