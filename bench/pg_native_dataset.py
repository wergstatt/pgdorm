"""Deterministic datasets for PostgreSQL-native benchmarks."""

from decimal import Decimal

from bench.dataset import FeedItemInput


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
