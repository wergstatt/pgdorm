"""PostgreSQL-native expansion benchmarks mixin for pgdorm."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from functools import cache
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel

import pgdorm as pgd
from bench.adapters.stay_pgdorm import (
    Booking,
    Dormitory,
    Guest,
    Payment,
    Room,
    RoomAssignment,
)
from bench.dataset import (
    AuditEnvelopeInput,
    EnvelopePayload,
    EventInput,
    FeedItemInput,
    FeedUpdateInput,
)
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus
from pgdorm import Col


class JobTask(pgd.Table, schema="bench_pgdorm"):
    job_task_id: Col[int] = pgd.pk()
    queue_name: Col[str]
    payload: Col[str]
    claimed_by: Col[str | None] = pgd.col(default=None)
    state_code: Col[pgd.types.Int4] = pgd.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.queue_name, cls.state_code, cls.job_task_id),)


class TariffQuote(pgd.Table, schema="bench_pgdorm"):
    tariff_quote_id: Col[int] = pgd.pk()
    site_num: Col[pgd.types.Int4]
    effective_at: Col[datetime]
    nightly_rate: Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.site_num, cls.effective_at),)


class BookingCompanion(pgd.Table, schema="public"):
    booking_companion_id: Col[int] = pgd.pk()
    booking_id: Col[int] = pgd.fk(Booking.booking_id, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest.guest_id, on_delete=pgd.enums.OnDelete.CASCADE)


class AuditEnvelope(pgd.Table, schema="bench_pgdorm"):
    audit_envelope_id: Col[int] = pgd.pk()
    trace_id: Col[UUID]
    source: Col[str]
    severity: Col[pgd.types.Int4]
    tags: Col[list[str]]
    payload: Col[EnvelopePayload] = pgd.jsonb()
    created_at: Col[datetime]

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.source, cls.severity),)


PG_NATIVE_TABLES: tuple[type[pgd.Table], ...] = (
    JobTask,
    TariffQuote,
    BookingCompanion,
    AuditEnvelope,
)


class BookingM2mDetail(BaseModel):
    booking: Booking
    lead: Guest
    room: Room
    dormitory: Dormitory
    companions: list[Guest]
    payments: list[Payment]


LeadGuest = Guest.alias("lead")

_PREP_NESTED_M2M = pgd.prepare(
    pgd.select(Booking)
    .join(LeadGuest, via=Booking.guest_id)
    .join(RoomAssignment)
    .join(Room)
    .join(Dormitory)
    .include(
        pgd.include(
            Guest, through=BookingCompanion, alias="companions", order_by=Guest.guest_id.asc()
        )
    )
    .include(pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()))
    .where(Booking.status_id == int(BookingStatus.CONFIRMED))
    .order_by(Booking.booking_id.asc())
    .into(BookingM2mDetail)
)

_PREP_LATEST_TARIFF = pgd.prepare(
    pgd.select(TariffQuote)
    .distinct(TariffQuote.site_num)
    .order_by(TariffQuote.site_num.asc(), TariffQuote.effective_at.desc())
)

_PREP_AUDIT_SELECT = pgd.prepare(
    pgd.select(AuditEnvelope)
    .where((AuditEnvelope.source == "desk") & (AuditEnvelope.severity >= 3))
    .order_by(AuditEnvelope.audit_envelope_id.asc())
)


@cache
def _prep_claim_job(limit: int) -> Any:
    next_tasks = pgd.cte(
        "next_tasks",
        pgd.select(JobTask)
        .columns(JobTask.job_task_id)
        .where((JobTask.queue_name == pgd.param("queue", str)) & (JobTask.state_code == 0))
        .order_by(JobTask.job_task_id.asc())
        .limit(limit)
        .for_update(skip_locked=True),
    )
    return pgd.prepare(
        pgd.with_(
            next_tasks,
            query=pgd.update(JobTask)
            .from_(next_tasks)
            .set(claimed_by=pgd.param("worker", str), state_code=1)
            .where(JobTask.job_task_id == next_tasks[JobTask.job_task_id])
            .returning(JobTask.job_task_id, JobTask.payload),
        )
    )


@cache
def _prep_keyset_pair(page_size: int) -> tuple[Any, Any]:
    from bench.adapters.pgdorm_adapter import DoorEvent

    first = pgd.prepare(
        pgd.select(DoorEvent)
        .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
        .limit(page_size)
    )
    nxt = pgd.prepare(
        lambda ts, eid: (
            pgd.select(DoorEvent)
            .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
            .seek_after(ts, eid)
            .limit(page_size)
        )
    )
    return first, nxt


class PgdormNativeMixin:
    _pool: pgd.Pool | None

    async def copy_ingest_events(self, rows: list[EventInput]) -> int:
        from bench.adapters.pgdorm_adapter import DoorEvent

        assert self._pool is not None
        return await self._pool.copy_in(DoorEvent, rows, by_name=True)

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        from bench.adapters.pgdorm_adapter import RateFeed

        assert self._pool is not None
        rows = await self._pool.all(
            pgd.insert(RateFeed)
            .values(batch, by_name=True)
            .on_conflict_do_select(RateFeed.sku)
            .returning(RateFeed.rate_feed_id, RateFeed.sku)
        )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(JobTask).allow_full_table(reason="benchmark reset"))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.insert(JobTask).values(tasks, by_name=True))

    async def reset_claimed_tasks(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pgd.update(JobTask)
            .set(claimed_by=pgd.lit(None), state_code=0)
            .where(JobTask.state_code != 0)
        )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._pool is not None
        rows = await self._pool.all(_prep_claim_job(limit).bind(queue=queue_name, worker=worker_id))
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pgd.delete(BookingCompanion).allow_full_table(reason="benchmark reset")
        )

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._pool is not None
        bk_ids = await self._pool.scalars(
            pgd.select(Booking).columns(Booking.booking_id).order_by(Booking.booking_id.asc())
        )
        guest_ids = await self._pool.scalars(
            pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc())
        )
        pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
        rows = [BookingCompanion(booking_id=bk_ids[b], guest_id=guest_ids[g]) for b, g in pairs]
        await self._pool.execute(pgd.insert(BookingCompanion).values(rows))

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(_PREP_NESTED_M2M.bind())

    async def clear_tariff_data(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(TariffQuote).allow_full_table(reason="benchmark reset"))

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        assert self._pool is not None
        await self._pool.copy_in(TariffQuote, quotes, by_name=True)

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(_PREP_LATEST_TARIFF.bind())

    async def list_feed_item_ids(self) -> list[int]:
        from bench.adapters.pgdorm_adapter import RateFeed

        assert self._pool is not None
        rows = await self._pool.scalars(
            pgd.select(RateFeed)
            .columns(RateFeed.rate_feed_id)
            .order_by(RateFeed.rate_feed_id.asc())
        )
        return [int(fid) for fid in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        from bench.adapters.pgdorm_adapter import RateFeed

        assert self._pool is not None
        return await self._pool.execute(
            pgd.update_many(
                RateFeed,
                updates,
                fields=(RateFeed.label, RateFeed.rate, RateFeed.active),
                by_name=True,
            )
        )

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        from bench.adapters.pgdorm_adapter import DoorEvent

        assert self._pool is not None
        base = (
            pgd.select(DoorEvent)
            .order_by(DoorEvent.recorded_at.desc(), DoorEvent.door_event_id.desc())
            .limit(page_size)
        )
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        for _ in range(pages):
            stmt = base if cursor is None else base.seek_after(*cursor)
            batch = await self._pool.all(stmt)
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id))
        return out

    async def keyset_paginate_events_prepared(self, pages: int, page_size: int) -> list[int]:
        assert self._pool is not None
        prep_first, prep_next = _prep_keyset_pair(page_size)
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        for _ in range(pages):
            batch = (
                await self._pool.all(prep_first.bind())
                if cursor is None
                else await self._pool.all(prep_next.bind(ts=cursor[0], eid=cursor[1]))
            )
            if not batch:
                break
            out.extend(int(r.door_event_id) for r in batch)
            last = batch[-1]
            cursor = (last.recorded_at, int(last.door_event_id))
        return out

    async def clear_audit_envelopes(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pgd.delete(AuditEnvelope).allow_full_table(reason="benchmark reset")
        )

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        assert self._pool is not None
        await self._pool.copy_in(AuditEnvelope, rows, by_name=True)
        return await self._pool.all(_PREP_AUDIT_SELECT.bind())
