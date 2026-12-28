"""PostgreSQL-native expansion benchmarks mixin for SQLModel."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    delete,
    insert,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import joinedload, selectinload
from sqlmodel import Field, SQLModel, col, select

from bench.adapters._sa_base import PG_MAX_PARAMS
from bench.adapters.pg_native_sa import (
    SaBookingM2mOut,
    _BookingCoreOut,
    _DormOut,
    _EnvelopeJsonb,
    _GuestOut,
    _PaymentOut,
    _RoomOut,
)
from bench.adapters.stay_sqlmodel import (
    SmBooking,
    SmGuest,
    SmRoom,
    SmRoomAssignment,
)
from bench.dataset import AuditEnvelopeInput, FeedItemInput, FeedUpdateInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus


class SmJobTask(SQLModel, table=True):
    __tablename__ = "job_task"
    __table_args__ = (Index("idx_sm_job_task_queue", "queue_name", "state_code", "job_task_id"),)

    job_task_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    queue_name: str
    payload: str
    claimed_by: str | None = None
    state_code: int = 0


class SmTariffQuote(SQLModel, table=True):
    __tablename__ = "tariff_quote"
    __table_args__ = (Index("idx_sm_tariff_quote_site_eff", "site_num", "effective_at"),)

    tariff_quote_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    site_num: int
    effective_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    nightly_rate: Decimal = Field(sa_column=Column(Numeric(10, 2), nullable=False))


class SmBookingCompanion(SQLModel, table=True):
    __tablename__ = "booking_companion"

    booking_companion_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    booking_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("booking.booking_id", ondelete="CASCADE"),
            index=True,
            nullable=False,
        )
    )
    guest_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("guest.guest_id", ondelete="CASCADE"),
            index=True,
            nullable=False,
        )
    )


class SmAuditEnvelope(SQLModel, table=True):
    __tablename__ = "audit_envelope"
    __table_args__ = (Index("idx_sm_audit_envelope_src_sev", "source", "severity"),)

    audit_envelope_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    trace_id: UUID = Field(sa_column=Column(PG_UUID(as_uuid=True), nullable=False))
    source: str
    severity: int
    tags: list[str] = Field(sa_column=Column(ARRAY(Text), nullable=False))
    payload: Any = Field(sa_column=Column(_EnvelopeJsonb, nullable=False))
    created_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class SmNativeMixin:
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
                await s.execute(sa.select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus)))
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SmJobTask))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._session_factory is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(SmJobTask), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SmJobTask)
                .where(col(SmJobTask.state_code) != 0)
                .values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            ids = list(
                (
                    await s.exec(
                        select(SmJobTask.job_task_id)
                        .where(
                            col(SmJobTask.queue_name) == queue_name,
                            col(SmJobTask.state_code) == 0,
                        )
                        .order_by(col(SmJobTask.job_task_id))
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            if not ids:
                return []
            rows = (
                await s.execute(
                    update(SmJobTask)
                    .where(col(SmJobTask.job_task_id).in_(ids))
                    .values(claimed_by=worker_id, state_code=1)
                    .returning(col(SmJobTask.job_task_id), col(SmJobTask.payload))
                )
            ).all()
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SmBookingCompanion))

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk_ids = list(
                (
                    await s.exec(select(SmBooking.booking_id).order_by(col(SmBooking.booking_id)))
                ).all()
            )
            guest_ids = list(
                (await s.exec(select(SmGuest.guest_id).order_by(col(SmGuest.guest_id)))).all()
            )
            pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
            await s.execute(
                insert(SmBookingCompanion),
                [{"booking_id": bk_ids[b], "guest_id": guest_ids[g]} for b, g in pairs],
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._session_factory is not None
        stmt = (
            select(SmBooking)
            .where(col(SmBooking.status_id) == int(BookingStatus.CONFIRMED))
            .options(
                joinedload(SmBooking.guest),  # type: ignore[arg-type]
                joinedload(SmBooking.room_assignment)  # type: ignore[arg-type]
                .joinedload(SmRoomAssignment.room)  # type: ignore[arg-type]
                .joinedload(SmRoom.dormitory),  # type: ignore[arg-type]
                selectinload(SmBooking.payments),  # type: ignore[arg-type]
            )
            .order_by(col(SmBooking.booking_id))
        )
        async with self._session_factory() as s:
            bookings = list((await s.exec(stmt)).unique().all())
            bk_ids = [b.booking_id for b in bookings if b.booking_id is not None]
            comp_rows = (
                await s.execute(
                    sa.select(SmBookingCompanion.booking_id, SmGuest)
                    .join(SmGuest, col(SmBookingCompanion.guest_id) == col(SmGuest.guest_id))
                    .where(col(SmBookingCompanion.booking_id).in_(bk_ids))
                    .order_by(col(SmGuest.guest_id))
                )
            ).all()
        comp_map: dict[int, list[SmGuest]] = {}
        for bid, g in comp_rows:
            comp_map.setdefault(int(bid), []).append(g)
        return [
            SaBookingM2mOut(
                booking=_BookingCoreOut.model_validate(b),
                lead=_GuestOut.model_validate(b.guest),
                room=_RoomOut.model_validate(b.room_assignment.room),
                dormitory=_DormOut.model_validate(b.room_assignment.room.dormitory),
                companions=[
                    _GuestOut.model_validate(g) for g in comp_map.get(int(b.booking_id or 0), [])
                ],
                payments=[_PaymentOut.model_validate(p) for p in b.payments],
            )
            for b in bookings
        ]

    async def clear_tariff_data(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SmTariffQuote))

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
                await s.execute(insert(SmTariffQuote), q_dicts[i : i + chunk])

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._session_factory is not None
        stmt = (
            select(SmTariffQuote)
            .distinct(col(SmTariffQuote.site_num))
            .order_by(col(SmTariffQuote.site_num), col(SmTariffQuote.effective_at).desc())
        )
        async with self._session_factory() as s:
            return list((await s.exec(stmt)).all())

    async def list_feed_item_ids(self) -> list[int]:
        assert self._session_factory is not None
        tbl = self._feed_item_cls.__table__
        async with self._session_factory() as s:
            rows = (
                await s.scalars(sa.select(tbl.c.rate_feed_id).order_by(tbl.c.rate_feed_id))
            ).all()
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
                        sa.tuple_(col(ev_cls.recorded_at), col(ev_cls.door_event_id))
                        < sa.tuple_(cursor[0], cursor[1])
                    )
                stmt = stmt.order_by(
                    col(ev_cls.recorded_at).desc(), col(ev_cls.door_event_id).desc()
                ).limit(page_size)
                batch = list((await s.exec(stmt)).all())
                if not batch:
                    break
                out.extend(int(r.door_event_id) for r in batch)
                last = batch[-1]
                cursor = (last.recorded_at, int(last.door_event_id))
        return out

    async def clear_audit_envelopes(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(SmAuditEnvelope))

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
            await s.execute(insert(SmAuditEnvelope), dicts)
        async with self._session_factory() as s:
            return list(
                (
                    await s.exec(
                        select(SmAuditEnvelope)
                        .where(
                            col(SmAuditEnvelope.source) == "desk",
                            col(SmAuditEnvelope.severity) >= 3,
                        )
                        .order_by(col(SmAuditEnvelope.audit_envelope_id))
                    )
                ).all()
            )
