"""PostgreSQL-native expansion benchmarks mixin for pgdorm."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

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
from bench.dataset import EventInput, FeedItemInput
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
    state_code: Col[pgd.Int4] = pgd.col(default=0)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.queue_name, cls.state_code, cls.job_task_id),)


class TariffQuote(pgd.Table, schema="bench_pgdorm"):
    tariff_quote_id: Col[int] = pgd.pk()
    site_num: Col[pgd.Int4]
    effective_at: Col[datetime]
    nightly_rate: Col[Annotated[Decimal, pgd.Numeric(10, 2)]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.site_num, cls.effective_at),)


class BookingCompanion(pgd.Table, schema="public"):
    booking_companion_id: Col[int] = pgd.pk()
    booking_id: Col[int] = pgd.fk(Booking.booking_id, on_delete=pgd.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pgd.fk(Guest.guest_id, on_delete=pgd.enums.OnDelete.CASCADE)


PG_NATIVE_TABLES: tuple[type[pgd.Table], ...] = (
    JobTask,
    TariffQuote,
    BookingCompanion,
)


class BookingM2mDetail(BaseModel):
    booking: Booking
    lead: Guest
    room: Room
    dormitory: Dormitory
    companions: list[Guest]
    payments: list[Payment]


LeadGuest = Guest.alias("lead")

_NESTED_M2M_STMT = (
    pgd.select(Booking)
    .join(LeadGuest, via=Booking.guest_id)
    .join(RoomAssignment)
    .join(Room)
    .join(Dormitory)
    .include(Guest, through=BookingCompanion, alias="companions", order_by=Guest.guest_id.asc())
    .include(Payment, alias="payments", order_by=Payment.payment_id.asc())
    .where(Booking.status_id == int(BookingStatus.CONFIRMED))
    .order_by(Booking.booking_id.asc())
    .into(BookingM2mDetail)
)

_LATEST_TARIFF_STMT = (
    pgd.select(TariffQuote)
    .distinct(TariffQuote.site_num)
    .order_by(TariffQuote.site_num.asc(), TariffQuote.effective_at.desc())
)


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
            pgd.insert_many(RateFeed, batch, by_name=True)
            .on_conflict_do_select(RateFeed.sku)
            .returning(RateFeed.rate_feed_id, RateFeed.sku)
        )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(JobTask).allow_full_table(reason="benchmark reset"))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.insert_many(JobTask, tasks, by_name=True))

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
        next_tasks = pgd.cte(
            "next_tasks",
            pgd.select(JobTask)
            .columns(JobTask.job_task_id)
            .where((JobTask.queue_name == queue_name) & (JobTask.state_code == 0))
            .order_by(JobTask.job_task_id.asc())
            .limit(limit)
            .for_update(skip_locked=True),
        )
        stmt = pgd.with_(
            next_tasks,
            query=pgd.update(JobTask)
            .from_(next_tasks)
            .set(claimed_by=worker_id, state_code=1)
            .where(JobTask.job_task_id == next_tasks[JobTask.job_task_id])
            .returning(JobTask.job_task_id, JobTask.payload),
        )
        rows = await self._pool.all(stmt)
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
        await self._pool.execute(pgd.insert_many(BookingCompanion, rows))

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(_NESTED_M2M_STMT)

    async def clear_tariff_data(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(TariffQuote).allow_full_table(reason="benchmark reset"))

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        assert self._pool is not None
        await self._pool.copy_in(TariffQuote, quotes, by_name=True)

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(_LATEST_TARIFF_STMT)
