"""Abstract ORM adapter contract and shared correctness verifiers."""

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from bench.dataset import (
    AuditEnvelopeInput,
    BookingInput,
    ChargeInput,
    EnvelopePayload,
    EventInput,
    FeedItemInput,
    FeedUpdateInput,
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

    # Seed helper for parent + children benchmarks (nested_json_api)
    @abstractmethod
    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None: ...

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

    # Extended profiler benchmarks: bulk_update, keyset_pagination, rich_types_codec
    async def list_feed_item_ids(self) -> list[int]:
        raise NotImplementedError

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        raise NotImplementedError

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        raise NotImplementedError

    async def keyset_paginate_events_prepared(self, pages: int, page_size: int) -> list[int]:
        raise NotImplementedError

    async def clear_audit_envelopes(self) -> None:
        raise NotImplementedError

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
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


def verify_keyset_page_ids(ids: list[int], expected_count: int) -> None:
    if len(ids) != expected_count:
        raise AssertionError(
            f"keyset pagination returned {len(ids)} ids, expected {expected_count}"
        )
    if len(set(ids)) != expected_count:
        raise AssertionError(f"keyset pagination returned duplicate ids ({len(set(ids))} unique)")
    if ids != sorted(ids, reverse=True):
        raise AssertionError("keyset pagination ids are not strictly descending")


def verify_audit_envelopes(rows: Sequence[Any], expected_count: int) -> None:
    if len(rows) != expected_count:
        raise AssertionError(
            f"rich_types_codec returned {len(rows)} envelopes, expected {expected_count}"
        )
    first = rows[0]
    trace_id = first.trace_id if hasattr(first, "trace_id") else first["trace_id"]
    if not isinstance(trace_id, UUID):
        raise TypeError(f"invalid trace_id on envelope: {trace_id!r}")
    tags = first.tags if hasattr(first, "tags") else first["tags"]
    if not isinstance(tags, list) or "desk" not in tags:
        raise AssertionError(f"invalid tags on envelope: {tags!r}")
    payload = first.payload if hasattr(first, "payload") else first["payload"]
    if not isinstance(payload, EnvelopePayload):
        raise TypeError(f"expected typed EnvelopePayload, got {type(payload)!r}")
    if not payload.actor.startswith("staff-"):
        raise AssertionError(f"invalid payload.actor on envelope: {payload.actor!r}")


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
