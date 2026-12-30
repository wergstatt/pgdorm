"""Deterministic benchmark datasets and scale configurations."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaleConfig:
    name: str
    oltp_rows: int
    json_rows: int
    split_parents: int
    split_children_per_parent: int
    merge_initial: int
    merge_updates: int
    merge_inserts: int
    rls_tenants: int
    rls_rows_per_tenant: int
    stay_regions: int
    stay_dorms: int
    stay_rooms: int
    stay_guests: int
    stay_bookings: int
    stay_charges_per_booking: int
    stay_payments_per_booking: int
    point_lookup_count: int
    copy_rows: int
    get_or_create_batch: int
    queue_tasks: int
    queue_claim_batch: int
    distinct_sites: int
    distinct_quotes_per_site: int
    bulk_update_rows: int
    keyset_pages: int
    keyset_page_size: int
    rich_rows: int
    stream_rows: int
    stream_batch_sizes: tuple[int, ...]
    top_n_guests: int
    top_n_bookings_per_guest: int
    top_n_limit: int
    top_n_charges_per_booking: int
    contended_clients: int
    contended_pool: int
    dashboard_clients: int
    dashboard_pool: int
    load_duration_s: float
    load_warmup_s: float
    batch_sizes: tuple[int, ...]
    in_list_sizes: tuple[int, ...]
    warmup: int
    repeats: int


SCALES: dict[str, ScaleConfig] = {
    "quick": ScaleConfig(
        name="quick",
        oltp_rows=500,
        json_rows=200,
        split_parents=20,
        split_children_per_parent=5,
        merge_initial=200,
        merge_updates=100,
        merge_inserts=100,
        rls_tenants=5,
        rls_rows_per_tenant=10,
        stay_regions=4,
        stay_dorms=8,
        stay_rooms=40,
        stay_guests=60,
        stay_bookings=80,
        stay_charges_per_booking=5,
        stay_payments_per_booking=1,
        point_lookup_count=1,
        copy_rows=2_000,
        get_or_create_batch=100,
        queue_tasks=100,
        queue_claim_batch=10,
        distinct_sites=100,
        distinct_quotes_per_site=20,
        bulk_update_rows=300,
        keyset_pages=5,
        keyset_page_size=25,
        rich_rows=200,
        stream_rows=10_000,
        stream_batch_sizes=(1_000, 10_000),
        top_n_guests=20,
        top_n_bookings_per_guest=40,
        top_n_limit=3,
        top_n_charges_per_booking=5,
        contended_clients=8,
        contended_pool=4,
        dashboard_clients=10,
        dashboard_pool=4,
        load_duration_s=1.0,
        load_warmup_s=0.25,
        batch_sizes=(10, 23, 50, 80, 120),
        in_list_sizes=(3, 11, 25, 60, 100),
        warmup=1,
        repeats=3,
    ),
    "full": ScaleConfig(
        name="full",
        oltp_rows=5_000,
        json_rows=2_000,
        split_parents=200,
        split_children_per_parent=10,
        merge_initial=2_000,
        merge_updates=1_000,
        merge_inserts=1_000,
        rls_tenants=20,
        rls_rows_per_tenant=25,
        stay_regions=4,
        stay_dorms=20,
        stay_rooms=200,
        stay_guests=300,
        stay_bookings=400,
        stay_charges_per_booking=5,
        stay_payments_per_booking=1,
        point_lookup_count=1,
        copy_rows=20_000,
        get_or_create_batch=500,
        queue_tasks=500,
        queue_claim_batch=10,
        distinct_sites=1_000,
        distinct_quotes_per_site=20,
        bulk_update_rows=2_000,
        keyset_pages=10,
        keyset_page_size=50,
        rich_rows=1_000,
        stream_rows=100_000,
        stream_batch_sizes=(1_000, 10_000),
        top_n_guests=50,
        top_n_bookings_per_guest=200,
        top_n_limit=3,
        top_n_charges_per_booking=5,
        contended_clients=16,
        contended_pool=8,
        dashboard_clients=40,
        dashboard_pool=10,
        load_duration_s=2.5,
        load_warmup_s=0.4,
        batch_sizes=(10, 37, 100, 250, 500),
        in_list_sizes=(3, 17, 50, 120, 300),
        warmup=2,
        repeats=7,
    ),
}

BASE_TS = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
CATEGORIES = (
    "checkin",
    "checkout",
    "door_scan",
    "spa_mud",
    "peanut_bar",
    "night_audit",
    "folio_post",
    "sensor_ping",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class EventInput:
    category: str
    code: int
    amount: Decimal
    active: bool
    recorded_at: datetime


@dataclass(frozen=True, kw_only=True, slots=True)
class BookingInput:
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class ChargeInput:
    description: str
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class FeedItemInput:
    sku: str
    label: str
    rate: Decimal
    active: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class TenantItemInput:
    tenant_id: str
    code: str
    balance: Decimal


def make_tenant_items(n_tenants: int, rows_per_tenant: int) -> list[TenantItemInput]:
    return [
        TenantItemInput(
            tenant_id=f"TEN-{t:03d}",
            code=f"T{t:03d}-ITEM-{i:03d}",
            balance=Decimal(f"{100 + i}.00"),
        )
        for t in range(n_tenants)
        for i in range(rows_per_tenant)
    ]


def make_events(n: int) -> list[EventInput]:
    return [
        EventInput(
            category=CATEGORIES[i & 7],
            code=i,
            amount=Decimal(f"{(i % 1000) + 1}.{(i * 7) % 100:02d}"),
            active=(i % 5 != 0),
            recorded_at=BASE_TS + timedelta(seconds=i),
        )
        for i in range(n)
    ]


def make_checkout_payload(seq: int) -> tuple[BookingInput, list[ChargeInput]]:
    booking = BookingInput(
        reference_code=f"PIPE-{seq:06d}",
        guest_name=f"Jumbo #{seq}",
        nights=3,
        total_eur=Decimal("375.00"),
    )
    charges = [
        ChargeInput(
            description="Savanna suite nightly rate", quantity=3, unit_price=Decimal("100.00")
        ),
        ChargeInput(description="Mud spa evening pass", quantity=1, unit_price=Decimal("45.00")),
        ChargeInput(description="Roasted peanut platter", quantity=2, unit_price=Decimal("15.00")),
    ]
    return booking, charges


def make_bookings_and_charges(
    n_parents: int, n_children: int
) -> list[tuple[BookingInput, list[ChargeInput]]]:
    out: list[tuple[BookingInput, list[ChargeInput]]] = []
    for p in range(n_parents):
        booking = BookingInput(
            reference_code=f"GRP-{p:05d}",
            guest_name=f"Elephant Guest {p}",
            nights=(p % 7) + 1,
            total_eur=Decimal(f"{(p % 50) * 10 + 120}.00"),
        )
        charges = [
            ChargeInput(
                description=f"Folio line {c} for booking {p}",
                quantity=(c % 3) + 1,
                unit_price=Decimal(f"{25 + (c * 5)}.50"),
            )
            for c in range(n_children)
        ]
        out.append((booking, charges))
    return out


def make_feed_dataset(
    initial: int, updates: int, inserts: int
) -> tuple[
    list[FeedItemInput], list[FeedItemInput], list[tuple[str, str, Decimal | None, Decimal]]
]:
    """Build initial catalog rows, nightly partner feed rows, and expected audit deltas."""
    seed = [
        FeedItemInput(
            sku=f"SKU-{i:06d}",
            label=f"Savanna package {i}",
            rate=Decimal(f"{50 + (i % 200)}.00"),
            active=True,
        )
        for i in range(initial)
    ]
    feed: list[FeedItemInput] = []
    expected: list[tuple[str, str, Decimal | None, Decimal]] = []

    for i in range(updates):
        old_rate = seed[i].rate
        new_rate = old_rate + Decimal("12.50")
        sku = seed[i].sku
        feed.append(
            FeedItemInput(
                sku=sku,
                label=f"Savanna package {i} (seasonal)",
                rate=new_rate,
                active=True,
            )
        )
        expected.append(("UPDATE", sku, old_rate, new_rate))

    for j in range(inserts):
        idx = initial + j
        sku = f"SKU-{idx:06d}"
        new_rate = Decimal(f"{80 + (j % 150)}.00")
        feed.append(
            FeedItemInput(
                sku=sku,
                label=f"New partner package {idx}",
                rate=new_rate,
                active=True,
            )
        )
        expected.append(("INSERT", sku, None, new_rate))

    expected.sort(key=lambda r: r[1])
    return seed, feed, expected


@dataclass(frozen=True, kw_only=True, slots=True)
class FeedUpdateInput:
    rate_feed_id: int
    label: str
    rate: Decimal
    active: bool


def make_feed_updates(ids: list[int]) -> list[FeedUpdateInput]:
    return [
        FeedUpdateInput(
            rate_feed_id=fid,
            label=f"Updated rate #{idx}",
            rate=Decimal(f"{75 + (idx % 180)}.25"),
            active=(idx % 3 != 0),
        )
        for idx, fid in enumerate(ids)
    ]


class EnvelopePayload(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    actor: str
    retries: int
    region: str
    ok: bool
    score: float


@dataclass(frozen=True, kw_only=True, slots=True)
class AuditEnvelopeInput:
    trace_id: UUID
    source: str
    severity: int
    tags: list[str]
    payload: dict[str, Any]
    created_at: datetime


_ENVELOPE_SOURCES = ("desk", "door", "billing")
_ENVELOPE_REGIONS = ("eu-west", "eu-central", "ap-south", "us-east")


def make_audit_envelopes(n: int) -> tuple[list[AuditEnvelopeInput], int]:
    """Build `n` UUID + TEXT[] + JSONB audit envelopes and expected filtered count."""
    rows: list[AuditEnvelopeInput] = []
    expected_filtered = 0
    for i in range(n):
        source = _ENVELOPE_SOURCES[i % 3]
        severity = (i % 5) + 1
        region = _ENVELOPE_REGIONS[i & 3]
        if source == "desk" and severity >= 3:
            expected_filtered += 1
        tags = [source, region, f"sev-{severity}"]
        if i % 4 == 0:
            tags.append("vip")
        rows.append(
            AuditEnvelopeInput(
                trace_id=uuid5(NAMESPACE_URL, f"pgdorm-bench-envelope-{i}"),
                source=source,
                severity=severity,
                tags=tags,
                payload={
                    "actor": f"staff-{i % 50:02d}",
                    "retries": i % 4,
                    "region": region,
                    "ok": (i % 7 != 0),
                    "score": round(0.5 + (i % 100) * 0.005, 3),
                },
                created_at=BASE_TS + timedelta(seconds=i * 3),
            )
        )
    return rows, expected_filtered


@dataclass(frozen=True, kw_only=True, slots=True)
class StreamSummary:
    """Verified aggregate returned by `stream_export` without retaining rows in memory."""

    count: int
    distinct_categories: int
    total_amount: Decimal
    first_batch_ms: float


@dataclass(frozen=True, kw_only=True, slots=True)
class DashboardSeeds:
    """Indexed lookup keys for the 8-query concurrent dashboard workload."""

    guest_id: int
    booking_id: int
    dormitory_id: int
    feed_sku: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DashboardSummary:
    """Verified outputs from all 8 independent indexed dashboard queries."""

    guest_name: str
    recent_bookings: int
    charge_count: int
    charge_total: Decimal
    payment_count: int
    room_number: str
    dorm_region: str
    recent_events: int
    feed_rate: Decimal


def compute_stock_booking(price: Decimal, seq: int) -> tuple[BookingInput, list[ChargeInput]]:
    """Compute price + VAT + resort fee in Python while holding a `FOR UPDATE` row lock."""
    nights = (seq % 4) + 1
    room_sub = (price * nights).quantize(Decimal("0.01"))
    vat = (room_sub * Decimal("0.19")).quantize(Decimal("0.01"))
    resort_fee = Decimal("18.50")
    total = room_sub + vat + resort_fee
    booking = BookingInput(
        reference_code=f"STK-{seq:07d}",
        guest_name=f"Contended Guest #{seq}",
        nights=nights,
        total_eur=total,
    )
    charges = [
        ChargeInput(description="Suite nightly rate", quantity=nights, unit_price=price),
        ChargeInput(description="VAT 19%", quantity=1, unit_price=vat),
        ChargeInput(description="Savanna resort fee", quantity=1, unit_price=resort_fee),
    ]
    return booking, charges


EVERYDAY_DOCS: dict[tuple[str, str], dict[str, Any]] = {
    ("sqlalchemy", "pipeline_tx"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/orm/session_basics.html#adding-and-updating-objects",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "session.add(booking) + flush() + add_all(charges) + commit()",
    },
    ("sqlalchemy", "bulk_update"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html#orm-bulk-update-by-primary-key",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "session.execute(update(FeedItem), dicts) bulk UPDATE by primary key",
    },
    ("sqlalchemy", "nested_json_api"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "selectinload(Booking.charges) + Python JSON serialization",
    },
    ("sqlalchemy", "get_or_create_batch"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#insert-on-conflict-upsert",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "pg_insert().on_conflict_do_nothing() + select().where(sku.in_(...))",
    },
    ("sqlalchemy", "workflow_checkin"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "Standard AsyncSession sequential reads + add/flush/update + commit",
    },
    ("sqlalchemy", "contended_booking"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/core/selectable.html#sqlalchemy.sql.expression.GenerativeSelect.with_for_update",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "with_for_update() + ORM attribute update + add/flush/add_all + commit",
    },
    ("sqlalchemy", "nested_top_n"): {
        "docs_url": "https://docs.sqlalchemy.org/en/20/orm/queryguide/relationships.html#select-in-loading",
        "label": "SQLAlchemy 2 (everyday ORM)",
        "note": "selectinload(Guest.bookings).selectinload(Booking.charges) sliced [:3] in Python",
    },
    ("django", "pipeline_tx"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/topics/db/transactions/#controlling-transactions-explicitly",
        "label": "Django ORM (everyday ORM)",
        "note": "transaction.atomic() + Booking.objects.create() + Charge.objects.bulk_create()",
    },
    ("django", "bulk_update"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-update",
        "label": "Django ORM (everyday ORM)",
        "note": "FeedItem.objects.bulk_update(objs, fields, batch_size=500)",
    },
    ("django", "nested_json_api"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related",
        "label": "Django ORM (everyday ORM)",
        "note": "Booking.objects.prefetch_related('charges') + Python JSON serialization",
    },
    ("django", "get_or_create_batch"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/ref/models/querysets/#bulk-create",
        "label": "Django ORM (everyday ORM)",
        "note": "bulk_create(ignore_conflicts=True) + filter(sku__in=...).values_list()",
    },
    ("django", "workflow_checkin"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/topics/db/transactions/",
        "label": "Django ORM (everyday ORM)",
        "note": "transaction.atomic() with ORM get/filter/create/bulk_create/update",
    },
    ("django", "contended_booking"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/ref/models/querysets/#select-for-update",
        "label": "Django ORM (everyday ORM)",
        "note": "select_for_update().get() + save(update_fields) + create + bulk_create",
    },
    ("django", "nested_top_n"): {
        "docs_url": "https://docs.djangoproject.com/en/stable/ref/models/querysets/#prefetch-related",
        "label": "Django ORM (everyday ORM)",
        "note": "Guest.objects.prefetch_related('bookings__charges') sliced [:3] in Python",
    },
}
