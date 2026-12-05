import hashlib

from django.db import transaction
from django.db.models import Count, F, Sum

from blog.models import TrafficModel, TrafficTotal


TRAFFIC_CACHE_KEY = "site_traffic"


def address_digest(address):
    canonical = TrafficModel._meta.get_field("ip").get_prep_value(address)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def store_visit(path, address, user_agent):
    with transaction.atomic():
        total, created = TrafficTotal.objects.get_or_create(
            pk=address_digest(address), defaults={"page_views": 1}
        )
        if not created:
            TrafficTotal.objects.filter(pk=total.pk).update(
                page_views=F("page_views") + 1
            )
        TrafficModel.objects.create(path=path, ip=address, user_agent=user_agent)


def lifetime_totals():
    return TrafficTotal.objects.aggregate(
        site_pv=Sum("page_views", default=0), site_uv=Count("pk"),
    )


def seed_legacy_totals():
    """Restore totals from the retained detail in a pre-aggregation backup."""
    counts = TrafficModel.objects.values("ip").annotate(pv=Count("pk")).order_by()
    batch = []
    for row in counts.iterator(chunk_size=1000):
        batch.append(TrafficTotal(pk=address_digest(row["ip"]), page_views=row["pv"]))
        if len(batch) == 1000:
            TrafficTotal.objects.bulk_create(batch)
            batch.clear()
    TrafficTotal.objects.bulk_create(batch)
