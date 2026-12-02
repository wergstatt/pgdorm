"""Deterministic benchmark datasets and scale configurations."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import polars as pl


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaleConfig:
    name: str
    oltp_rows: int
    json_rows: int
    split_parents: int
    split_children_per_parent: int
    arrow_rows: int
    merge_initial: int
    merge_updates: int
    merge_inserts: int
    rls_tenants: int
    rls_rows_per_tenant: int
    reverse_etl_events: int
    reverse_etl_buckets_per_cat: int
    stay_regions: int
    stay_dorms: int
    stay_rooms: int
    stay_guests: int
    stay_bookings: int
    stay_charges_per_booking: int
    stay_payments_per_booking: int
    point_lookup_count: int
    identity_map_ids: int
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
        arrow_rows=2_000,
        merge_initial=200,
        merge_updates=100,
        merge_inserts=100,
        rls_tenants=5,
        rls_rows_per_tenant=10,
        reverse_etl_events=2_000,
        reverse_etl_buckets_per_cat=5,
        stay_regions=4,
        stay_dorms=8,
        stay_rooms=40,
        stay_guests=60,
        stay_bookings=80,
        stay_charges_per_booking=5,
        stay_payments_per_booking=1,
        point_lookup_count=20,
        identity_map_ids=15,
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
        arrow_rows=20_000,
        merge_initial=2_000,
        merge_updates=1_000,
        merge_inserts=1_000,
        rls_tenants=20,
        rls_rows_per_tenant=25,
        reverse_etl_events=10_000,
        reverse_etl_buckets_per_cat=25,
        stay_regions=4,
        stay_dorms=20,
        stay_rooms=200,
        stay_guests=300,
        stay_bookings=400,
        stay_charges_per_booking=5,
        stay_payments_per_booking=1,
        point_lookup_count=50,
        identity_map_ids=30,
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


@dataclass(frozen=True, kw_only=True, slots=True)
class SummaryInput:
    bucket_key: str
    event_count: int
    total_amount: Decimal
    avg_amount: Decimal


def reverse_etl_duckdb_sql(buckets_per_cat: int) -> str:
    """Shared DuckDB analytical SQL executed identically by every ORM adapter."""
    return (
        "SELECT "
        f"category || '-' || lpad(CAST(code % {buckets_per_cat} AS VARCHAR), 3, '0') "
        "AS bucket_key, "
        "CAST(COUNT(*) AS INTEGER) AS event_count, "
        "CAST(SUM(CAST(amount AS DECIMAL(14, 2))) AS DECIMAL(14, 2)) AS total_amount, "
        "CAST(ROUND(AVG(CAST(amount AS DECIMAL(14, 2))), 2) AS DECIMAL(12, 2)) AS avg_amount "
        "FROM events_rel "
        "GROUP BY 1 "
        "ORDER BY 1"
    )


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


def make_reverse_etl_expected(
    n_events: int, buckets_per_cat: int
) -> tuple[list[SummaryInput], list[tuple[str, int, Decimal]]]:
    """Return initial half-seeded summary rows and full expected post-merge summary tuples."""
    totals: dict[str, tuple[int, Decimal]] = {}
    for ev in make_events(n_events):
        key = f"{ev.category}-{ev.code % buckets_per_cat:03d}"
        cnt, tot = totals.get(key, (0, Decimal("0.00")))
        totals[key] = (cnt + 1, tot + ev.amount)
    expected = sorted(
        ((k, cnt, tot.quantize(Decimal("0.01"))) for k, (cnt, tot) in totals.items()),
        key=lambda r: r[0],
    )
    half = len(expected) // 2
    seed = [
        SummaryInput(
            bucket_key=k,
            event_count=0,
            total_amount=Decimal("0.00"),
            avg_amount=Decimal("0.00"),
        )
        for k, _, _ in expected[:half]
    ]
    return seed, expected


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


def make_events_df(n: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "category": [CATEGORIES[i & 7] for i in range(n)],
            "code": pl.Series(list(range(n)), dtype=pl.Int32),
            "amount": pl.Series(
                [Decimal(f"{(i % 1000) + 1}.{(i * 7) % 100:02d}") for i in range(n)],
                dtype=pl.Decimal(12, 2),
            ),
            "active": [i % 5 != 0 for i in range(n)],
            "recorded_at": pl.Series(
                [BASE_TS + timedelta(seconds=i) for i in range(n)],
                dtype=pl.Datetime("us", "UTC"),
            ),
        }
    )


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
