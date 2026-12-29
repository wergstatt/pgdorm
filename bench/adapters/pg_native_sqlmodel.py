"""PostgreSQL-native expansion benchmarks mixin for SQLModel."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    bindparam,
    cast,
    delete,
    func,
    insert,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlmodel import Field, SQLModel, col, select

from bench.adapters.pg_native_sa import (
    SaBookingM2mOut,
    _EnvelopeJsonb,
)
from bench.adapters.stay_sqlmodel import (
    SmBooking,
    SmDormitory,
    SmGuest,
    SmPayment,
    SmRoom,
    SmRoomAssignment,
)
from bench.dataset import AuditEnvelopeInput
from bench.pg_native_dataset import make_booking_companions
from bench.stay_graph import BookingStatus

_TA_BOOKING_M2M = TypeAdapter(list[SaBookingM2mOut])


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


_NEXT_TASKS_CTE = (
    select(col(SmJobTask.job_task_id))
    .where(
        col(SmJobTask.queue_name) == bindparam("q_name", type_=Text),
        col(SmJobTask.state_code) == 0,
    )
    .order_by(col(SmJobTask.job_task_id))
    .limit(bindparam("batch_limit", type_=Integer))
    .with_for_update(skip_locked=True)
    .cte("next_tasks")
)
_CLAIM_JOB_STMT = (
    update(SmJobTask)
    .values(claimed_by=bindparam("w_id", type_=Text), state_code=1)
    .where(col(SmJobTask.job_task_id) == _NEXT_TASKS_CTE.c.job_task_id)
    .returning(col(SmJobTask.job_task_id), col(SmJobTask.payload))
)

_BK_T = SmBooking.__table__
_GT_T = SmGuest.__table__
_RA_T = SmRoomAssignment.__table__
_RM_T = SmRoom.__table__
_DM_T = SmDormitory.__table__
_PM_T = SmPayment.__table__
_BC_T = SmBookingCompanion.__table__

_COMPANIONS_AGG_CTE = (
    sa.select(
        _BC_T.c.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "guest_id",
                    _GT_T.c.guest_id,
                    "first_name",
                    _GT_T.c.first_name,
                    "last_name",
                    _GT_T.c.last_name,
                    "loyalty_tier_id",
                    _GT_T.c.loyalty_tier_id,
                ),
                _GT_T.c.guest_id,
            )
        ).label("companions"),
    )
    .select_from(_BC_T.join(_GT_T, _BC_T.c.guest_id == _GT_T.c.guest_id))
    .group_by(_BC_T.c.booking_id)
    .cte("c_agg")
)
_PAYMENTS_AGG_CTE = (
    sa.select(
        _PM_T.c.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "payment_id",
                    _PM_T.c.payment_id,
                    "booking_id",
                    _PM_T.c.booking_id,
                    "payment_method_id",
                    _PM_T.c.payment_method_id,
                    "amount",
                    _PM_T.c.amount,
                ),
                _PM_T.c.payment_id,
            )
        ).label("payments"),
    )
    .group_by(_PM_T.c.booking_id)
    .cte("p_agg")
)
_NESTED_M2M_JSON_STMT = (
    sa.select(
        cast(
            func.coalesce(
                func.json_agg(
                    aggregate_order_by(
                        func.json_build_object(
                            "booking",
                            func.json_build_object(
                                "booking_id",
                                _BK_T.c.booking_id,
                                "guest_id",
                                _BK_T.c.guest_id,
                                "reference_code",
                                _BK_T.c.reference_code,
                                "status_id",
                                _BK_T.c.status_id,
                                "nights",
                                _BK_T.c.nights,
                            ),
                            "lead",
                            func.json_build_object(
                                "guest_id",
                                _GT_T.c.guest_id,
                                "first_name",
                                _GT_T.c.first_name,
                                "last_name",
                                _GT_T.c.last_name,
                                "loyalty_tier_id",
                                _GT_T.c.loyalty_tier_id,
                            ),
                            "room",
                            func.json_build_object(
                                "room_id",
                                _RM_T.c.room_id,
                                "dormitory_id",
                                _RM_T.c.dormitory_id,
                                "number",
                                _RM_T.c.number,
                                "floor",
                                _RM_T.c.floor,
                            ),
                            "dormitory",
                            func.json_build_object(
                                "dormitory_id",
                                _DM_T.c.dormitory_id,
                                "region_id",
                                _DM_T.c.region_id,
                                "name",
                                _DM_T.c.name,
                            ),
                            "companions",
                            func.coalesce(
                                _COMPANIONS_AGG_CTE.c.companions, func.json_build_array()
                            ),
                            "payments",
                            func.coalesce(_PAYMENTS_AGG_CTE.c.payments, func.json_build_array()),
                        ),
                        _BK_T.c.booking_id,
                    )
                ),
                func.json_build_array(),
            ),
            Text,
        )
    )
    .select_from(
        _BK_T.join(_GT_T, _BK_T.c.guest_id == _GT_T.c.guest_id)
        .join(_RA_T, _BK_T.c.booking_id == _RA_T.c.booking_id)
        .join(_RM_T, _RA_T.c.room_id == _RM_T.c.room_id)
        .join(_DM_T, _RM_T.c.dormitory_id == _DM_T.c.dormitory_id)
        .outerjoin(_COMPANIONS_AGG_CTE, _BK_T.c.booking_id == _COMPANIONS_AGG_CTE.c.booking_id)
        .outerjoin(_PAYMENTS_AGG_CTE, _BK_T.c.booking_id == _PAYMENTS_AGG_CTE.c.booking_id)
    )
    .where(_BK_T.c.status_id == int(BookingStatus.CONFIRMED))
)

_LATEST_TARIFFS_STMT = (
    select(SmTariffQuote)
    .distinct(col(SmTariffQuote.site_num))
    .order_by(col(SmTariffQuote.site_num), col(SmTariffQuote.effective_at).desc())
)
_RICH_SELECT_STMT = (
    select(SmAuditEnvelope)
    .where(col(SmAuditEnvelope.source) == "desk", col(SmAuditEnvelope.severity) >= 3)
    .order_by(col(SmAuditEnvelope.audit_envelope_id))
)


class SmNativeMixin:
    _session_factory: Any
    _autocommit_session_factory: Any
    _feed_item_cls: Any
    _event_cls: Any
    _job_task_cls = SmJobTask
    _claim_job_stmt = _CLAIM_JOB_STMT
    _tariff_quote_cls = SmTariffQuote
    _list_feed_ids_stmt: Any = None
    _keyset_first_stmt: Any = None
    _keyset_next_stmt: Any = None

    async def reset_claimed_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                update(SmJobTask)
                .where(col(SmJobTask.state_code) != 0)
                .values(claimed_by=None, state_code=0)
            )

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
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            raw_json = await s.scalar(_NESTED_M2M_JSON_STMT)
        return _TA_BOOKING_M2M.validate_json(raw_json or "[]")

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            return list((await s.exec(_LATEST_TARIFFS_STMT)).all())

    async def list_feed_item_ids(self) -> list[int]:
        assert self._autocommit_session_factory is not None
        if self._list_feed_ids_stmt is None:
            tbl = self._feed_item_cls.__table__
            self._list_feed_ids_stmt = sa.select(tbl.c.rate_feed_id).order_by(tbl.c.rate_feed_id)
        async with self._autocommit_session_factory() as s:
            rows = (await s.scalars(self._list_feed_ids_stmt)).all()
        return [int(fid) for fid in rows]

    def _ensure_keyset_stmts(self) -> tuple[Any, Any]:
        if self._keyset_first_stmt is None:
            ev_cls = self._event_cls
            lim_bp = bindparam("page_lim", type_=Integer)
            self._keyset_first_stmt = (
                select(ev_cls)
                .order_by(col(ev_cls.recorded_at).desc(), col(ev_cls.door_event_id).desc())
                .limit(lim_bp)
            )
            self._keyset_next_stmt = (
                select(ev_cls)
                .where(
                    sa.tuple_(col(ev_cls.recorded_at), col(ev_cls.door_event_id))
                    < sa.tuple_(
                        bindparam("cur_ts", type_=DateTime(timezone=True)),
                        bindparam("cur_id", type_=BigInteger),
                    )
                )
                .order_by(col(ev_cls.recorded_at).desc(), col(ev_cls.door_event_id).desc())
                .limit(lim_bp)
            )
        return self._keyset_first_stmt, self._keyset_next_stmt

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        assert self._autocommit_session_factory is not None
        first_stmt, next_stmt = self._ensure_keyset_stmts()
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        async with self._autocommit_session_factory() as s:
            for _ in range(pages):
                if cursor is None:
                    res = await s.exec(first_stmt, params={"page_lim": page_size})
                else:
                    res = await s.exec(
                        next_stmt,
                        params={
                            "page_lim": page_size,
                            "cur_ts": cursor[0],
                            "cur_id": cursor[1],
                        },
                    )
                batch = list(res.all())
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
            await s.execute(insert(SmAuditEnvelope), dicts)
            return list((await s.exec(_RICH_SELECT_STMT)).all())
