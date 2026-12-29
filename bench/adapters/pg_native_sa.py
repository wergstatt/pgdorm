"""PostgreSQL-native expansion benchmarks mixin for SQLAlchemy 2."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, TypeAdapter
from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    bindparam,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, aggregate_order_by
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from bench.adapters.stay_sa import (
    SaBooking,
    SaDormitory,
    SaGuest,
    SaPayment,
    SaRoom,
    SaRoomAssignment,
    StaySaBase,
)
from bench.dataset import AuditEnvelopeInput, EnvelopePayload
from bench.pg_native_dataset import make_booking_companions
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


_TA_BOOKING_M2M = TypeAdapter(list[SaBookingM2mOut])

_NEXT_TASKS_CTE = (
    select(SaJobTask.job_task_id)
    .where(
        SaJobTask.queue_name == bindparam("q_name", type_=Text),
        SaJobTask.state_code == 0,
    )
    .order_by(SaJobTask.job_task_id)
    .limit(bindparam("batch_limit", type_=Integer))
    .with_for_update(skip_locked=True)
    .cte("next_tasks")
)
_CLAIM_JOB_STMT = (
    update(SaJobTask)
    .values(claimed_by=bindparam("w_id", type_=Text), state_code=1)
    .where(SaJobTask.job_task_id == _NEXT_TASKS_CTE.c.job_task_id)
    .returning(SaJobTask.job_task_id, SaJobTask.payload)
)

_COMP_AGG_CTE = (
    select(
        SaBookingCompanion.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "guest_id",
                    SaGuest.guest_id,
                    "first_name",
                    SaGuest.first_name,
                    "last_name",
                    SaGuest.last_name,
                    "loyalty_tier_id",
                    SaGuest.loyalty_tier_id,
                ),
                SaGuest.guest_id,
            )
        ).label("companions_json"),
    )
    .select_from(
        SaBookingCompanion.__table__.join(
            SaGuest.__table__, SaBookingCompanion.guest_id == SaGuest.guest_id
        )
    )
    .group_by(SaBookingCompanion.booking_id)
    .cte("comp_agg")
)
_PM_AGG_CTE = (
    select(
        SaPayment.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "payment_id",
                    SaPayment.payment_id,
                    "booking_id",
                    SaPayment.booking_id,
                    "payment_method_id",
                    SaPayment.payment_method_id,
                    "amount",
                    SaPayment.amount,
                ),
                SaPayment.payment_id,
            )
        ).label("payments_json"),
    )
    .group_by(SaPayment.booking_id)
    .cte("pm_agg")
)
_NESTED_M2M_JSON_STMT = (
    select(
        sa.cast(
            func.coalesce(
                func.json_agg(
                    aggregate_order_by(
                        func.json_build_object(
                            "booking",
                            func.json_build_object(
                                "booking_id",
                                SaBooking.booking_id,
                                "guest_id",
                                SaBooking.guest_id,
                                "reference_code",
                                SaBooking.reference_code,
                                "status_id",
                                SaBooking.status_id,
                                "nights",
                                SaBooking.nights,
                            ),
                            "lead",
                            func.json_build_object(
                                "guest_id",
                                SaGuest.guest_id,
                                "first_name",
                                SaGuest.first_name,
                                "last_name",
                                SaGuest.last_name,
                                "loyalty_tier_id",
                                SaGuest.loyalty_tier_id,
                            ),
                            "room",
                            func.json_build_object(
                                "room_id",
                                SaRoom.room_id,
                                "dormitory_id",
                                SaRoom.dormitory_id,
                                "number",
                                SaRoom.number,
                                "floor",
                                SaRoom.floor,
                            ),
                            "dormitory",
                            func.json_build_object(
                                "dormitory_id",
                                SaDormitory.dormitory_id,
                                "region_id",
                                SaDormitory.region_id,
                                "name",
                                SaDormitory.name,
                            ),
                            "companions",
                            func.coalesce(_COMP_AGG_CTE.c.companions_json, func.json_build_array()),
                            "payments",
                            func.coalesce(_PM_AGG_CTE.c.payments_json, func.json_build_array()),
                        ),
                        SaBooking.booking_id,
                    )
                ),
                func.json_build_array(),
            ),
            Text,
        )
    )
    .select_from(
        SaBooking.__table__.join(SaGuest.__table__, SaBooking.guest_id == SaGuest.guest_id)
        .join(SaRoomAssignment.__table__, SaBooking.booking_id == SaRoomAssignment.booking_id)
        .join(SaRoom.__table__, SaRoomAssignment.room_id == SaRoom.room_id)
        .join(SaDormitory.__table__, SaRoom.dormitory_id == SaDormitory.dormitory_id)
        .outerjoin(_COMP_AGG_CTE, _COMP_AGG_CTE.c.booking_id == SaBooking.booking_id)
        .outerjoin(_PM_AGG_CTE, _PM_AGG_CTE.c.booking_id == SaBooking.booking_id)
    )
    .where(SaBooking.status_id == int(BookingStatus.CONFIRMED))
)

_LATEST_TARIFFS_STMT = (
    select(SaTariffQuote)
    .distinct(SaTariffQuote.site_num)
    .order_by(SaTariffQuote.site_num, SaTariffQuote.effective_at.desc())
)


class SaNativeMixin:
    _session_factory: Any
    _autocommit_session_factory: Any
    _feed_item_cls: Any
    _event_cls: Any
    _job_task_cls = SaJobTask
    _claim_job_stmt = _CLAIM_JOB_STMT
    _tariff_quote_cls = SaTariffQuote

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SaJobTask)
                .where(SaJobTask.state_code != 0)
                .values(claimed_by=None, state_code=0)
            )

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
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            raw = await s.scalar(_NESTED_M2M_JSON_STMT)
        return _TA_BOOKING_M2M.validate_json(raw) if raw is not None else []

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            return list((await s.scalars(_LATEST_TARIFFS_STMT)).all())

    async def list_feed_item_ids(self) -> list[int]:
        assert self._autocommit_session_factory is not None
        tbl = self._feed_item_cls.__table__
        async with self._autocommit_session_factory() as s:
            rows = (await s.scalars(select(tbl.c.rate_feed_id).order_by(tbl.c.rate_feed_id))).all()
        return [int(fid) for fid in rows]

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        assert self._autocommit_session_factory is not None
        ev_cls = self._event_cls
        first_stmt = (
            select(ev_cls)
            .order_by(ev_cls.recorded_at.desc(), ev_cls.door_event_id.desc())
            .limit(page_size)
        )
        next_stmt = (
            select(ev_cls)
            .where(
                sa.tuple_(ev_cls.recorded_at, ev_cls.door_event_id)
                < sa.tuple_(
                    bindparam("ts", type_=DateTime(timezone=True)),
                    bindparam("eid", type_=BigInteger),
                )
            )
            .order_by(ev_cls.recorded_at.desc(), ev_cls.door_event_id.desc())
            .limit(page_size)
        )
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        async with self._autocommit_session_factory() as s:
            for _ in range(pages):
                batch = (
                    list((await s.scalars(first_stmt)).all())
                    if cursor is None
                    else list(
                        (await s.scalars(next_stmt, {"ts": cursor[0], "eid": cursor[1]})).all()
                    )
                )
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
        assert self._autocommit_session_factory is not None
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
        async with self._autocommit_session_factory() as s:
            await s.execute(insert(SaAuditEnvelope), dicts)
            return list(
                (
                    await s.scalars(
                        select(SaAuditEnvelope)
                        .where(SaAuditEnvelope.source == "desk", SaAuditEnvelope.severity >= 3)
                        .order_by(SaAuditEnvelope.audit_envelope_id)
                    )
                ).all()
            )
