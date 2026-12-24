"""PostgreSQL-native expansion benchmarks mixin for Iceaxe."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

from iceaxe import (
    DBConnection,
    Field,
    IndexConstraint,
    PostgresDateTime,
    TableBase,
    UniqueConstraint,
    delete,
    select,
    update,
)
from iceaxe.postgres import PostgresForeignKey
from iceaxe.sql_types import ColumnType
from pydantic import BaseModel

from bench.adapters.stay_iceaxe import (
    IxBooking,
    IxDormitory,
    IxGuest,
    IxPayment,
    IxRoom,
    IxRoomAssignment,
)
from bench.dataset import FeedItemInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus

PG_NATIVE_SCHEMA_DDL: tuple[str, ...] = (
    "CREATE TABLE job_task (job_task_id BIGSERIAL PRIMARY KEY, queue_name TEXT NOT NULL, "
    "payload TEXT NOT NULL, claimed_by TEXT, state_code INTEGER NOT NULL DEFAULT 0)",
    "CREATE INDEX idx_ix_job_task_queue ON job_task (queue_name, state_code, job_task_id)",
    "CREATE TABLE tariff_quote (tariff_quote_id BIGSERIAL PRIMARY KEY, site_num INTEGER NOT NULL, "
    "effective_at TIMESTAMPTZ NOT NULL, nightly_rate NUMERIC(10, 2) NOT NULL)",
    "CREATE INDEX idx_ix_tariff_quote_site_eff ON tariff_quote (site_num, effective_at)",
    "CREATE TABLE booking_companion (booking_companion_id BIGSERIAL PRIMARY KEY, "
    "booking_id BIGINT NOT NULL REFERENCES booking(booking_id) ON DELETE CASCADE, "
    "guest_id BIGINT NOT NULL REFERENCES guest(guest_id) ON DELETE CASCADE)",
    "CREATE INDEX idx_booking_companion_booking_id ON booking_companion (booking_id)",
    "CREATE INDEX idx_booking_companion_guest_id ON booking_companion (guest_id)",
)


class IxJobTask(TableBase, autodetect=False):
    table_name = "job_task"
    table_args: ClassVar[list[UniqueConstraint | IndexConstraint]] = [
        IndexConstraint(columns=["queue_name", "state_code", "job_task_id"])
    ]

    job_task_id: int | None = Field(default=None, primary_key=True)
    queue_name: str
    payload: str
    claimed_by: str | None = None
    state_code: int = 0


class IxTariffQuote(TableBase, autodetect=False):
    table_name = "tariff_quote"
    table_args: ClassVar[list[UniqueConstraint | IndexConstraint]] = [
        IndexConstraint(columns=["site_num", "effective_at"])
    ]

    tariff_quote_id: int | None = Field(default=None, primary_key=True)
    site_num: int
    effective_at: datetime = Field(postgres_config=PostgresDateTime(timezone=True))
    nightly_rate: Decimal = Field(explicit_type=ColumnType.NUMERIC)


class IxBookingCompanion(TableBase, autodetect=False):
    table_name = "booking_companion"

    booking_companion_id: int | None = Field(default=None, primary_key=True)
    booking_id: int = Field(
        foreign_key="booking.booking_id",
        index=True,
        postgres_config=PostgresForeignKey(on_delete="CASCADE"),
    )
    guest_id: int = Field(
        foreign_key="guest.guest_id",
        index=True,
        postgres_config=PostgresForeignKey(on_delete="CASCADE"),
    )


class IxBookingM2mOut(BaseModel):
    booking: IxBooking
    lead: IxGuest
    room: IxRoom
    dormitory: IxDormitory
    companions: list[IxGuest]
    payments: list[IxPayment]


class IxNativeMixin:
    _conn: DBConnection | None
    _feed_item_cls: type[TableBase]

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._conn is not None
        cls: Any = self._feed_item_cls
        objs = [cls(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in batch]
        skus = [r.sku for r in batch]
        async with self._conn.transaction():
            await self._conn.upsert(objs, conflict_fields=(cls.sku,), update_fields=None)
            rows = await self._conn.exec(
                select((cls.rate_feed_id, cls.sku)).where(cls.sku.in_(skus))
            )
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(IxJobTask))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._conn is not None
        objs = [
            IxJobTask(queue_name=t.queue_name, payload=t.payload, state_code=t.state_code)
            for t in tasks
        ]
        await self._conn.insert(objs)

    async def reset_claimed_tasks(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(
                update(IxJobTask)
                .set(IxJobTask.claimed_by, None)
                .set(IxJobTask.state_code, 0)
                .where(IxJobTask.state_code != 0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._conn is not None
        async with self._conn.transaction():
            rows = await self._conn.exec(
                select((IxJobTask.job_task_id, IxJobTask.payload))
                .where(IxJobTask.queue_name == queue_name, IxJobTask.state_code == 0)
                .order_by(IxJobTask.job_task_id)
                .limit(limit)
                .for_update(skip_locked=True)
            )
            if not rows:
                return []
            ids = [int(tid or 0) for tid, _ in rows]
            await self._conn.exec(
                update(IxJobTask)
                .set(IxJobTask.claimed_by, worker_id)
                .set(IxJobTask.state_code, 1)
                .where(IxJobTask.job_task_id.in_(ids))
            )
        return [(int(tid or 0), str(payload)) for tid, payload in rows]

    async def clear_booking_companions(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(IxBookingCompanion))

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            bk_ids = [
                int(v)
                for v in await self._conn.exec(
                    select(IxBooking.booking_id).order_by(IxBooking.booking_id)
                )
                if v is not None
            ]
            guest_ids = [
                int(v)
                for v in await self._conn.exec(select(IxGuest.guest_id).order_by(IxGuest.guest_id))
                if v is not None
            ]
            pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
            await self._conn.insert(
                [IxBookingCompanion(booking_id=bk_ids[b], guest_id=guest_ids[g]) for b, g in pairs]
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._conn is not None
        rows = await self._conn.exec(
            select((IxBooking, IxGuest, IxRoom, IxDormitory))
            .join(IxGuest, IxGuest.guest_id == IxBooking.guest_id)
            .join(IxRoomAssignment, IxRoomAssignment.booking_id == IxBooking.booking_id)
            .join(IxRoom, IxRoom.room_id == IxRoomAssignment.room_id)
            .join(IxDormitory, IxDormitory.dormitory_id == IxRoom.dormitory_id)
            .where(IxBooking.status_id == int(BookingStatus.CONFIRMED))
            .order_by(IxBooking.booking_id)
        )
        if not rows:
            return []
        bk_ids = [int(bk.booking_id or 0) for bk, *_ in rows]
        payments = await self._conn.exec(
            select(IxPayment).where(IxPayment.booking_id.in_(bk_ids)).order_by(IxPayment.payment_id)
        )
        comp_rows = await self._conn.exec(
            select((IxBookingCompanion.booking_id, IxGuest))
            .join(IxGuest, IxGuest.guest_id == IxBookingCompanion.guest_id)
            .where(IxBookingCompanion.booking_id.in_(bk_ids))
            .order_by(IxGuest.guest_id)
        )
        pm_map: dict[int, list[IxPayment]] = {}
        for pm in payments:
            pm_map.setdefault(pm.booking_id, []).append(pm)
        comp_map: dict[int, list[IxGuest]] = {}
        for bid, guest in comp_rows:
            comp_map.setdefault(int(bid), []).append(guest)

        return [
            IxBookingM2mOut(
                booking=bk,
                lead=lead,
                room=room,
                dormitory=dorm,
                companions=comp_map.get(int(bk.booking_id or 0), []),
                payments=pm_map.get(int(bk.booking_id or 0), []),
            )
            for bk, lead, room, dorm in rows
        ]

    async def clear_tariff_data(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(IxTariffQuote))

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        assert self._conn is not None
        objs = [
            IxTariffQuote(
                site_num=q.site_num,
                effective_at=q.effective_at,
                nightly_rate=q.nightly_rate,
            )
            for q in quotes
        ]
        await self._conn.insert(objs)

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._conn is not None
        return await self._conn.exec(
            select(IxTariffQuote)
            .distinct_on(IxTariffQuote.site_num)
            .order_by(IxTariffQuote.site_num, "ASC")
            .order_by(IxTariffQuote.effective_at, "DESC")
        )
