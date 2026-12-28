"""PostgreSQL-native expansion benchmarks mixin for SQLAlchemy 2."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, joinedload, mapped_column, selectinload

from bench.adapters._sa_base import PG_MAX_PARAMS
from bench.adapters.stay_sa import (
    SaBooking,
    SaGuest,
    SaRoom,
    SaRoomAssignment,
    StaySaBase,
)
from bench.dataset import AuditEnvelopeInput, EnvelopePayload, FeedItemInput, FeedUpdateInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus


class SaJobTask(StaySaBase):
    __tablename__ = "job_task"
    __table_args__ = (Index("idx_sa_job_task_queue", "queue_name", "state_code", "job_task_id"),)

    job_task_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    queue_name: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    state_code: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class SaTariffQuote(StaySaBase):
    __tablename__ = "tariff_quote"
    __table_args__ = (Index("idx_sa_tariff_quote_site_eff", "site_num", "effective_at"),)

    tariff_quote_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    site_num: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    nightly_rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)


class SaBookingCompanion(StaySaBase):
    __tablename__ = "booking_companion"

    booking_companion_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    booking_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("booking.booking_id", ondelete="CASCADE"), index=True, nullable=False
    )
    guest_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("guest.guest_id", ondelete="CASCADE"), index=True, nullable=False
    )


class _EnvelopeJsonb(sa.TypeDecorator[Any]):
    impl = JSONB
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if isinstance(value, EnvelopePayload):
            return value.model_dump()
        return value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None or isinstance(value, EnvelopePayload):
            return value
        return EnvelopePayload.model_validate(value)


class SaAuditEnvelope(StaySaBase):
    __tablename__ = "audit_envelope"
    __table_args__ = (Index("idx_sa_audit_envelope_src_sev", "source", "severity"),)

    audit_envelope_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trace_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[int] = mapped_column(Integer, nullable=False)
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    payload: Mapped[EnvelopePayload] = mapped_column(_EnvelopeJsonb, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _GuestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    guest_id: int
    first_name: str
    last_name: str
    loyalty_tier_id: int


class _DormOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    dormitory_id: int
    region_id: int
    name: str


class _RoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    room_id: int
    dormitory_id: int
    number: str
    floor: int


class _PaymentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    payment_id: int
    booking_id: int
    payment_method_id: int
    amount: Decimal


class _BookingCoreOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    booking_id: int
    guest_id: int
    reference_code: str
    status_id: int
    nights: int


class SaBookingM2mOut(BaseModel):
    booking: _BookingCoreOut
    lead: _GuestOut
    room: _RoomOut
    dormitory: _DormOut
    companions: list[_GuestOut]
    payments: list[_PaymentOut]


class SaNativeMixin:
    _session_factory: Any
    _feed_item_cls: Any

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        dicts = [
            {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
        ]
        skus = [r.sku for r in batch]
        tbl = self._feed_item_cls.__table__
        async with self._session_factory() as s, s.begin():
            await s.execute(
                pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
                dicts,
            )
            rows = (
                await s.execute(select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SaJobTask))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._session_factory is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(SaJobTask), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SaJobTask)
                .where(SaJobTask.state_code != 0)
                .values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            ids = list(
                (
                    await s.scalars(
                        select(SaJobTask.job_task_id)
                        .where(SaJobTask.queue_name == queue_name, SaJobTask.state_code == 0)
                        .order_by(SaJobTask.job_task_id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            if not ids:
                return []
            rows = (
                await s.execute(
                    update(SaJobTask)
                    .where(SaJobTask.job_task_id.in_(ids))
                    .values(claimed_by=worker_id, state_code=1)
                    .returning(SaJobTask.job_task_id, SaJobTask.payload)
                )
            ).all()
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SaBookingCompanion))

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk_ids = list(
                (await s.scalars(select(SaBooking.booking_id).order_by(SaBooking.booking_id))).all()
            )
            guest_ids = list(
                (await s.scalars(select(SaGuest.guest_id).order_by(SaGuest.guest_id))).all()
            )
            pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
            await s.execute(
                insert(SaBookingCompanion),
                [{"booking_id": bk_ids[b], "guest_id": guest_ids[g]} for b, g in pairs],
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._session_factory is not None
        stmt = (
            select(SaBooking)
            .where(SaBooking.status_id == int(BookingStatus.CONFIRMED))
            .options(
                joinedload(SaBooking.guest),
                joinedload(SaBooking.room_assignment)
                .joinedload(SaRoomAssignment.room)
                .joinedload(SaRoom.dormitory),
                selectinload(SaBooking.payments),
                selectinload(SaBooking.companions),
            )
            .order_by(SaBooking.booking_id)
        )
        async with self._session_factory() as s:
            bookings = list((await s.scalars(stmt)).unique().all())
        return [
            SaBookingM2mOut(
                booking=_BookingCoreOut.model_validate(b),
                lead=_GuestOut.model_validate(b.guest),
                room=_RoomOut.model_validate(b.room_assignment.room),
                dormitory=_DormOut.model_validate(b.room_assignment.room.dormitory),
                companions=[_GuestOut.model_validate(g) for g in b.companions],
                payments=[_PaymentOut.model_validate(p) for p in b.payments],
            )
            for b in bookings
        ]

    async def clear_tariff_data(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SaTariffQuote))

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        assert self._session_factory is not None
        q_dicts = [
            {
                "site_num": q.site_num,
                "effective_at": q.effective_at,
                "nightly_rate": q.nightly_rate,
            }
            for q in quotes
        ]
        chunk = PG_MAX_PARAMS // 3
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(q_dicts), chunk):
                await s.execute(insert(SaTariffQuote), q_dicts[i : i + chunk])

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._session_factory is not None
        stmt = (
            select(SaTariffQuote)
            .distinct(SaTariffQuote.site_num)
            .order_by(SaTariffQuote.site_num, SaTariffQuote.effective_at.desc())
        )
        async with self._session_factory() as s:
            return list((await s.scalars(stmt)).all())

    async def list_feed_item_ids(self) -> list[int]:
        assert self._session_factory is not None
        tbl = self._feed_item_cls.__table__
        async with self._session_factory() as s:
            rows = (await s.scalars(select(tbl.c.rate_feed_id).order_by(tbl.c.rate_feed_id))).all()
        return [int(fid) for fid in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        assert self._session_factory is not None
        dicts = [
            {
                "rate_feed_id": u.rate_feed_id,
                "label": u.label,
                "rate": u.rate,
                "active": u.active,
            }
            for u in updates
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(update(self._feed_item_cls), dicts)
        return len(updates)

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        assert self._session_factory is not None
        ev_cls = self._event_cls
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        async with self._session_factory() as s:
            for _ in range(pages):
                stmt = select(ev_cls)
                if cursor is not None:
                    stmt = stmt.where(
                        sa.tuple_(ev_cls.recorded_at, ev_cls.door_event_id)
                        < sa.tuple_(cursor[0], cursor[1])
                    )
                stmt = stmt.order_by(ev_cls.recorded_at.desc(), ev_cls.door_event_id.desc()).limit(
                    page_size
                )
                batch = list((await s.scalars(stmt)).all())
                if not batch:
                    break
                out.extend(int(r.door_event_id) for r in batch)
                last = batch[-1]
                cursor = (last.recorded_at, int(last.door_event_id))
        return out

    async def clear_audit_envelopes(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SaAuditEnvelope))

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        assert self._session_factory is not None
        dicts = [
            {
                "trace_id": r.trace_id,
                "source": r.source,
                "severity": r.severity,
                "tags": r.tags,
                "payload": r.payload,
                "created_at": r.created_at,
            }
            for r in rows
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(SaAuditEnvelope), dicts)
        async with self._session_factory() as s:
            return list(
                (
                    await s.scalars(
                        select(SaAuditEnvelope)
                        .where(SaAuditEnvelope.source == "desk", SaAuditEnvelope.severity >= 3)
                        .order_by(SaAuditEnvelope.audit_envelope_id)
                    )
                ).all()
            )
