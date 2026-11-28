"""Abstract ORM adapter contract and shared correctness verifiers."""

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import polars as pl

from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput

type MergeDelta = tuple[str, str, Decimal | None, Decimal]


class OrmAdapter(ABC):
    """Common interface implemented idiomatically by every benchmarked Python ORM."""

    name: str
    label: str
    driver: str
    sync_orm: bool = False

    @abstractmethod
    def version(self) -> str: ...

    @abstractmethod
    async def connect(self, dsn: str, schema: str) -> None: ...

    @abstractmethod
    async def setup_schema(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def clear_events(self) -> None: ...

    @abstractmethod
    async def clear_bookings(self) -> None: ...

    @abstractmethod
    async def clear_feed_items(self) -> None: ...

    # Scenario 1: Multi-statement transactional checkout (1 booking + 3 charges + commit)
    @abstractmethod
    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]: ...

    # Scenario 2: Bulk insert + varied batch & IN/ANY lookups for pg_stat_statements audit
    @abstractmethod
    async def bulk_insert_events(self, rows: list[EventInput]) -> int: ...

    @abstractmethod
    async def in_lookup_events(self, codes: list[int]) -> int: ...

    # Scenario 3: Bulk OLTP model hydration
    @abstractmethod
    async def bulk_read_events(self) -> Sequence[Any]: ...

    # Scenario 4: API JSON bytes (fastest idiomatic ORM path)
    @abstractmethod
    async def api_json_events(self, limit: int) -> bytes: ...

    # Optional secondary JSON variant (used by pgdorm to show OLTP + Pydantic alongside pool.json)
    async def api_json_events_pydantic(self, limit: int) -> bytes:
        raise NotImplementedError

    # Scenario 5: Parent + children graph load (200 bookings + 2,000 charges)
    @abstractmethod
    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None: ...

    @abstractmethod
    async def load_bookings_with_charges(self) -> list[tuple[str, int]]: ...

    # Scenario 6: PostgreSQL <-> Polars export & ingest
    @abstractmethod
    async def export_events_to_polars(self) -> pl.DataFrame: ...

    @abstractmethod
    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int: ...

    # Scenario 7: Nightly feed merge returning (action, sku, old_rate, new_rate) deltas
    @abstractmethod
    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None: ...

    @abstractmethod
    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]: ...


def verify_json_payload(payload: bytes, expected_rows: int) -> None:
    parsed = json.loads(payload)
    if not isinstance(parsed, list) or len(parsed) != expected_rows:
        msg = f"expected JSON list of {expected_rows} items, got {type(parsed)} len={len(parsed)}"
        raise AssertionError(msg)
    first = parsed[0]
    for key in ("category", "code", "amount", "active"):
        if key not in first:
            raise AssertionError(f"missing JSON key {key!r} in {first!r}")


def verify_polars_df(df: pl.DataFrame, expected_rows: int) -> None:
    if df.height != expected_rows:
        raise AssertionError(f"expected Polars height {expected_rows}, got {df.height}")
    for col_name in ("category", "code", "amount", "active", "recorded_at"):
        if col_name not in df.columns:
            raise AssertionError(f"missing Polars column {col_name!r}, got {df.columns}")


def verify_merge_deltas(actual: list[MergeDelta], expected: list[MergeDelta]) -> None:
    normalized = sorted(
        (
            (action, sku, Decimal(old) if old is not None else None, Decimal(new))
            for action, sku, old, new in actual
        ),
        key=lambda r: r[1],
    )
    if normalized != expected:
        raise AssertionError(
            f"merge deltas mismatch: got {len(normalized)} rows (first={normalized[:2]}), "
            f"expected {len(expected)} rows (first={expected[:2]})"
        )
