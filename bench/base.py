"""Abstract ORM adapter contract and shared correctness verifiers."""

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    TenantItemInput,
)
from bench.pg_native_dataset import JobTaskInput, TariffQuoteInput
from bench.stay_graph import StayGraphDataset

RLS_ROLE = "bench_rls_user"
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

    # Optional pre-compiled variant (used by pgdorm to show pg.prepare() alongside ad-hoc AST)
    async def tx_checkout_prepared(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        raise NotImplementedError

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

    # Optional secondary JSON variants (used by pgdorm for OLTP+Pydantic and mode="server")
    async def api_json_events_pydantic(self, limit: int) -> bytes:
        raise NotImplementedError

    async def api_json_server(self, limit: int) -> bytes:
        raise NotImplementedError

    # Scenario 5: Parent + children graph load (200 bookings + 2,000 charges)
    @abstractmethod
    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None: ...

    @abstractmethod
    async def load_bookings_with_charges(self) -> list[tuple[str, int]]: ...

    # Scenario 6: Nightly feed merge returning (action, sku, old_rate, new_rate) deltas
    @abstractmethod
    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None: ...

    @abstractmethod
    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]: ...

    # Scenario 7: Multi-tenant RLS request (set role + tenant context, read tenant rows + update)
    @abstractmethod
    async def clear_tenant_items(self) -> None: ...

    @abstractmethod
    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None: ...

    @abstractmethod
    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]: ...

    # Scenario 8: Nested parent + children JSON API payload (200 bookings + 2,000 nested charges)
    @abstractmethod
    async def nested_json_bookings(self) -> bytes: ...

    # Scenario 9: 8-table Elephant Dormitory Stay Graph (deep N:1 chain + 2 parallel 1:N branches)
    @abstractmethod
    async def clear_stay_graph(self) -> None: ...

    @abstractmethod
    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None: ...

    @abstractmethod
    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]: ...

    # Honest trade-offs: ad-hoc point lookups & repeated-PK service reads
    @abstractmethod
    async def list_stay_guest_ids(self, limit: int) -> list[int]: ...

    @abstractmethod
    async def point_lookup_guests(self, ids: list[int]) -> list[str]: ...

    async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
        raise NotImplementedError

    # Multi-step workflows: pipelineable 2-wave vs strictly serial chain
    @abstractmethod
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]: ...

    @abstractmethod
    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]: ...

    async def workflow_checkin_prepared(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        raise NotImplementedError

    @abstractmethod
    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]: ...

    # PostgreSQL-native expansion benchmarks
    async def copy_ingest_events(self, rows: list[EventInput]) -> int:
        return await self.bulk_insert_events(rows)

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        raise NotImplementedError

    async def clear_job_tasks(self) -> None:
        raise NotImplementedError

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        raise NotImplementedError

    async def reset_claimed_tasks(self) -> None:
        raise NotImplementedError

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        raise NotImplementedError

    async def clear_booking_companions(self) -> None:
        raise NotImplementedError

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        raise NotImplementedError

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        raise NotImplementedError

    async def clear_tariff_data(self) -> None:
        raise NotImplementedError

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        raise NotImplementedError

    async def query_latest_tariffs(self) -> Sequence[Any]:
        raise NotImplementedError


def verify_nested_json_payload(
    payload: bytes, expected_parents: int, expected_children: int
) -> None:
    parsed = json.loads(payload)
    if not isinstance(parsed, list) or len(parsed) != expected_parents:
        msg = (
            f"expected JSON list of {expected_parents} bookings, "
            f"got {type(parsed)} len={len(parsed)}"
        )
        raise AssertionError(msg)
    first = parsed[0]
    for key in ("reference_code", "guest_name", "charges"):
        if key not in first:
            raise AssertionError(f"missing nested JSON key {key!r} in {first!r}")
    charges = first["charges"]
    if not isinstance(charges, list) or len(charges) != expected_children:
        raise AssertionError(f"expected {expected_children} nested charges, got {len(charges)}")
    for ckey in ("description", "quantity", "unit_price"):
        if ckey not in charges[0]:
            raise AssertionError(f"missing nested charge key {ckey!r} in {charges[0]!r}")


def verify_json_payload(payload: bytes, expected_rows: int) -> None:
    parsed = json.loads(payload)
    if not isinstance(parsed, list) or len(parsed) != expected_rows:
        msg = f"expected JSON list of {expected_rows} items, got {type(parsed)} len={len(parsed)}"
        raise AssertionError(msg)
    first = parsed[0]
    for key in ("category", "code", "amount", "active"):
        if key not in first:
            raise AssertionError(f"missing JSON key {key!r} in {first!r}")
    # Accept both exact string ("12.34", mode="client") and JSON number (12.34, mode="server").
    Decimal(str(first["amount"]))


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
