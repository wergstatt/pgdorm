"""Deterministic datasets for PostgreSQL-native benchmarks."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from bench.dataset import FeedItemInput

PG_NATIVE_BASE_TS = datetime(2026, 7, 1, 0, 0, 0, tzinfo=UTC)


@dataclass(frozen=True, kw_only=True, slots=True)
class JobTaskInput:
    queue_name: str
    payload: str
    state_code: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class TariffQuoteInput:
    site_num: int
    effective_at: datetime
    nightly_rate: Decimal


def make_get_or_create_dataset(
    total_batch: int,
    *,
    overlap_ratio: float = 0.8,
) -> tuple[list[FeedItemInput], list[FeedItemInput], list[str]]:
    """Build initial seed + mixed existing/new batch + expected sorted SKUs."""
    existing_count = int(total_batch * overlap_ratio)
    seed = [
        FeedItemInput(
            sku=f"GOC-{i:06d}",
            label=f"Canonical SKU {i}",
            rate=Decimal(f"{60 + (i % 100)}.00"),
            active=True,
        )
        for i in range(existing_count)
    ]
    batch = [
        FeedItemInput(
            sku=f"GOC-{i:06d}",
            label=f"Incoming SKU {i}",
            rate=Decimal(f"{60 + (i % 100)}.00"),
            active=True,
        )
        for i in range(total_batch)
    ]
    expected_skus = [r.sku for r in batch]
    return seed, batch, expected_skus


def make_job_tasks(n: int, *, queue_name: str = "housekeeping") -> list[JobTaskInput]:
    """Build N unclaimed queue tasks."""
    return [
        JobTaskInput(
            queue_name=queue_name,
            payload=f"clean-room-{(i % 200) + 1:03d}:shift-{i:05d}",
            state_code=0,
        )
        for i in range(n)
    ]


def make_latest_tariff_dataset(
    n_sites: int,
    quotes_per_site: int,
) -> tuple[list[TariffQuoteInput], list[tuple[int, Decimal]]]:
    """Build historical tariff quotes per site and the expected latest rate per site."""
    quotes: list[TariffQuoteInput] = []
    expected: list[tuple[int, Decimal]] = []
    for d in range(n_sites):
        site_num = d + 1
        last_rate = Decimal("0.00")
        for q in range(quotes_per_site):
            ts = PG_NATIVE_BASE_TS + timedelta(minutes=q * 60 + d)
            rate = Decimal(f"{80 + (d * 3 + q) % 120}.{(q * 13) % 100:02d}")
            quotes.append(TariffQuoteInput(site_num=site_num, effective_at=ts, nightly_rate=rate))
            last_rate = rate
        expected.append((site_num, last_rate))
    return quotes, expected


def make_booking_companions(
    n_bookings: int,
    n_guests: int,
    companions_per_booking: int = 2,
) -> list[tuple[int, int]]:
    """Build deterministic (booking_idx, guest_idx) M:N companion links."""
    out: list[tuple[int, int]] = []
    for b in range(n_bookings):
        for c in range(companions_per_booking):
            g = (b * 3 + c + 1) % n_guests
            out.append((b, g))
    return out
