"""PostgreSQL-native expansion benchmarks mixin for SQLDataclass."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from pydantic import TypeAdapter
from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    Numeric,
    Text,
    any_,
    bindparam,
    cast,
    delete,
    func,
    insert,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqldataclass import Field

from bench.adapters._sa_base import PG_MAX_PARAMS
from bench.adapters.pg_native_sa import SaBookingM2mOut, _EnvelopeJsonb
from bench.adapters.stay_sqldataclass import (
    SdcBase,
    SdcBooking,
    SdcDormitory,
    SdcGuest,
    SdcPayment,
    SdcRoom,
    SdcRoomAssignment,
    autocommit_conn,
    load_sdc_rows,
)
from bench.dataset import AuditEnvelopeInput, FeedItemInput, FeedUpdateInput
from bench.pg_native_dataset import (
    JobTaskInput,
    TariffQuoteInput,
    make_booking_companions,
)
from bench.stay_graph import BookingStatus


class SdcJobTask(SdcBase, table=True):
    __tablename__ = "job_task"
    __table_args__ = (Index("idx_sdc_job_task_queue", "queue_name", "state_code", "job_task_id"),)

    job_task_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    queue_name: str
    payload: str
    claimed_by: str | None = None
    state_code: int = 0


class SdcTariffQuote(SdcBase, table=True):
    __tablename__ = "tariff_quote"
    __table_args__ = (Index("idx_sdc_tariff_quote_site_eff", "site_num", "effective_at"),)

    tariff_quote_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    site_num: int
    effective_at: datetime = Field(sa_type=DateTime(timezone=True))
    nightly_rate: Decimal = Field(sa_type=Numeric(10, 2))


class SdcBookingCompanion(SdcBase, table=True):
    __tablename__ = "booking_companion"

    booking_companion_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    booking_id: int = Field(foreign_key="booking.booking_id", index=True, sa_type=BigInteger)
    guest_id: int = Field(foreign_key="guest.guest_id", index=True, sa_type=BigInteger)


class SdcAuditEnvelope(SdcBase, table=True):
    __tablename__ = "audit_envelope"
    __table_args__ = (Index("idx_sdc_audit_envelope_src_sev", "source", "severity"),)

    audit_envelope_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    trace_id: UUID = Field(sa_type=PG_UUID(as_uuid=True))
    source: str
    severity: int
    tags: list[str] = Field(sa_type=ARRAY(Text))
    payload: Any = Field(sa_type=_EnvelopeJsonb)
    created_at: datetime = Field(sa_type=DateTime(timezone=True))


_TA_BOOKING_M2M = TypeAdapter(list[SaBookingM2mOut])
_TJ = SdcJobTask.__table__
_TQ = SdcTariffQuote.__table__
_TBC = SdcBookingCompanion.__table__
_TA = SdcAuditEnvelope.__table__
_TB = SdcBooking.__table__
_TG = SdcGuest.__table__
_TRA = SdcRoomAssignment.__table__
_TR = SdcRoom.__table__
_TD = SdcDormitory.__table__
_TP = SdcPayment.__table__

_NEXT_TASKS_CTE = (
    select(_TJ.c.job_task_id)
    .where(_TJ.c.queue_name == bindparam("q_name", type_=Text), _TJ.c.state_code == 0)
    .order_by(_TJ.c.job_task_id)
    .limit(bindparam("batch_limit", type_=Integer))
    .with_for_update(skip_locked=True)
    .cte("next_tasks")
)
_CLAIM_JOB_STMT = (
    update(_TJ)
    .values(claimed_by=bindparam("w_id", type_=Text), state_code=1)
    .where(_TJ.c.job_task_id == _NEXT_TASKS_CTE.c.job_task_id)
    .returning(_TJ.c.job_task_id, _TJ.c.payload)
)

_COMP_AGG_CTE = (
    select(
        _TBC.c.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "guest_id",
                    _TG.c.guest_id,
                    "first_name",
                    _TG.c.first_name,
                    "last_name",
                    _TG.c.last_name,
                    "loyalty_tier_id",
                    _TG.c.loyalty_tier_id,
                ),
                _TG.c.guest_id,
            )
        ).label("companions_json"),
    )
    .select_from(_TBC.join(_TG, _TBC.c.guest_id == _TG.c.guest_id))
    .group_by(_TBC.c.booking_id)
    .cte("comp_agg")
)
_PM_AGG_CTE = (
    select(
        _TP.c.booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "payment_id",
                    _TP.c.payment_id,
                    "booking_id",
                    _TP.c.booking_id,
                    "payment_method_id",
                    _TP.c.payment_method_id,
                    "amount",
                    _TP.c.amount,
                ),
                _TP.c.payment_id,
            )
        ).label("payments_json"),
    )
    .group_by(_TP.c.booking_id)
    .cte("pm_agg")
)
_NESTED_M2M_JSON_STMT = (
    select(
        cast(
            func.coalesce(
                func.json_agg(
                    aggregate_order_by(
                        func.json_build_object(
                            "booking",
                            func.json_build_object(
                                "booking_id",
                                _TB.c.booking_id,
                                "guest_id",
                                _TB.c.guest_id,
                                "reference_code",
                                _TB.c.reference_code,
                                "status_id",
                                _TB.c.status_id,
                                "nights",
                                _TB.c.nights,
                            ),
                            "lead",
                            func.json_build_object(
                                "guest_id",
                                _TG.c.guest_id,
                                "first_name",
                                _TG.c.first_name,
                                "last_name",
                                _TG.c.last_name,
                                "loyalty_tier_id",
                                _TG.c.loyalty_tier_id,
                            ),
                            "room",
                            func.json_build_object(
                                "room_id",
                                _TR.c.room_id,
                                "dormitory_id",
                                _TR.c.dormitory_id,
                                "number",
                                _TR.c.number,
                                "floor",
                                _TR.c.floor,
                            ),
                            "dormitory",
                            func.json_build_object(
                                "dormitory_id",
                                _TD.c.dormitory_id,
                                "region_id",
                                _TD.c.region_id,
                                "name",
                                _TD.c.name,
                            ),
                            "companions",
                            func.coalesce(_COMP_AGG_CTE.c.companions_json, func.json_build_array()),
                            "payments",
                            func.coalesce(_PM_AGG_CTE.c.payments_json, func.json_build_array()),
                        ),
                        _TB.c.booking_id,
                    )
                ),
                func.json_build_array(),
            ),
            Text,
        )
    )
    .select_from(
        _TB.join(_TG, _TB.c.guest_id == _TG.c.guest_id)
        .join(_TRA, _TB.c.booking_id == _TRA.c.booking_id)
        .join(_TR, _TRA.c.room_id == _TR.c.room_id)
        .join(_TD, _TR.c.dormitory_id == _TD.c.dormitory_id)
        .outerjoin(_COMP_AGG_CTE, _COMP_AGG_CTE.c.booking_id == _TB.c.booking_id)
        .outerjoin(_PM_AGG_CTE, _PM_AGG_CTE.c.booking_id == _TB.c.booking_id)
    )
    .where(_TB.c.status_id == int(BookingStatus.CONFIRMED))
)
_LATEST_TARIFFS_STMT = (
    select(_TQ).distinct(_TQ.c.site_num).order_by(_TQ.c.site_num, _TQ.c.effective_at.desc())
)
_RICH_SELECT_STMT = (
    select(_TA).where(_TA.c.source == "desk", _TA.c.severity >= 3).order_by(_TA.c.audit_envelope_id)
)


def _build_goc_feed_stmt(tbl: Any) -> Any:
    # Single-snapshot CTE matches single-writer runs; under concurrent READ COMMITTED inserts,
    # a conflicting row inserted mid-statement is absent from the snapshot (unlike PG 19 DO SELECT).
    skus_bp = bindparam("skus", type_=ARRAY(Text))
    src = (
        func.unnest(
            skus_bp,
            bindparam("labels", type_=ARRAY(Text)),
            bindparam("rates", type_=ARRAY(Numeric(10, 2))),
            bindparam("actives", type_=ARRAY(Boolean)),
        )
        .table_valued("sku", "label", "rate", "active")
        .render_derived(name="iu")
    )
    ins_cte = (
        pg_insert(tbl)
        .from_select(
            ["sku", "label", "rate", "active"],
            select(src.c.sku, src.c.label, src.c.rate, src.c.active),
        )
        .on_conflict_do_nothing(index_elements=["sku"])
        .returning(tbl.c.rate_feed_id, tbl.c.sku)
        .cte("ins")
    )
    existing = select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku == any_(skus_bp))
    return union_all(select(ins_cte.c.rate_feed_id, ins_cte.c.sku), existing)


def _build_bulk_update_feed_stmt(tbl: Any) -> Any:
    src = (
        func.unnest(
            bindparam("ids", type_=ARRAY(BigInteger)),
            bindparam("labels", type_=ARRAY(Text)),
            bindparam("rates", type_=ARRAY(Numeric(10, 2))),
            bindparam("actives", type_=ARRAY(Boolean)),
        )
        .table_valued("rate_feed_id", "label", "rate", "active")
        .render_derived(name="u")
    )
    return (
        update(tbl)
        .values(label=src.c.label, rate=src.c.rate, active=src.c.active)
        .where(tbl.c.rate_feed_id == src.c.rate_feed_id)
    )


class SdcNativeMixin:
    _engine: Any
    _feed_item_tbl: Any
    _goc_feed_stmt: Any = None
    _bulk_update_feed_stmt: Any = None

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._engine is not None
        stmt = self._goc_feed_stmt
        if stmt is None:
            stmt = _build_goc_feed_stmt(self._feed_item_tbl)
            self._goc_feed_stmt = stmt
        params = {
            "skus": [r.sku for r in batch],
            "labels": [r.label for r in batch],
            "rates": [r.rate for r in batch],
            "actives": [r.active for r in batch],
        }
        async with autocommit_conn(self._engine) as conn:
            rows = (await conn.execute(stmt, params)).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TJ))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._engine is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._engine.begin() as conn:
            await conn.execute(insert(_TJ), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(
                update(_TJ).where(_TJ.c.state_code != 0).values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._engine is not None
        params = {"q_name": queue_name, "w_id": worker_id, "batch_limit": limit}
        async with autocommit_conn(self._engine) as conn:
            rows = (await conn.execute(_CLAIM_JOB_STMT, params)).all()
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TBC))

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            bk_ids = list(
                (await conn.scalars(select(_TB.c.booking_id).order_by(_TB.c.booking_id))).all()
            )
            guest_ids = list(
                (await conn.scalars(select(_TG.c.guest_id).order_by(_TG.c.guest_id))).all()
            )
            pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
            await conn.execute(
                insert(_TBC),
                [{"booking_id": bk_ids[b], "guest_id": guest_ids[g]} for b, g in pairs],
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            raw = await conn.scalar(_NESTED_M2M_JSON_STMT)
        return _TA_BOOKING_M2M.validate_json(raw) if raw is not None else []

    async def clear_tariff_data(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TQ))

    async def seed_tariff_quotes(self, quotes: list[TariffQuoteInput]) -> None:
        assert self._engine is not None
        q_dicts = [
            {
                "site_num": q.site_num,
                "effective_at": q.effective_at,
                "nightly_rate": q.nightly_rate,
            }
            for q in quotes
        ]
        chunk = PG_MAX_PARAMS // 3
        async with self._engine.begin() as conn:
            for i in range(0, len(q_dicts), chunk):
                await conn.execute(insert(_TQ), q_dicts[i : i + chunk])

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            return load_sdc_rows(await conn.execute(_LATEST_TARIFFS_STMT), SdcTariffQuote)

    async def list_feed_item_ids(self) -> list[int]:
        assert self._engine is not None
        tf = self._feed_item_tbl
        async with autocommit_conn(self._engine) as conn:
            rows = (await conn.scalars(select(tf.c.rate_feed_id).order_by(tf.c.rate_feed_id))).all()
        return [int(fid) for fid in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        assert self._engine is not None
        stmt = self._bulk_update_feed_stmt
        if stmt is None:
            stmt = _build_bulk_update_feed_stmt(self._feed_item_tbl)
            self._bulk_update_feed_stmt = stmt
        params = {
            "ids": [u.rate_feed_id for u in updates],
            "labels": [u.label for u in updates],
            "rates": [u.rate for u in updates],
            "actives": [u.active for u in updates],
        }
        async with autocommit_conn(self._engine) as conn:
            await conn.execute(stmt, params)
        return len(updates)

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        from bench.adapters.sqldataclass_adapter import _SDCEvent

        assert self._engine is not None
        te = _SDCEvent.__table__
        first_stmt = (
            select(te).order_by(te.c.recorded_at.desc(), te.c.door_event_id.desc()).limit(page_size)
        )
        next_stmt = (
            select(te)
            .where(
                sa.tuple_(te.c.recorded_at, te.c.door_event_id)
                < sa.tuple_(
                    bindparam("ts", type_=DateTime(timezone=True)),
                    bindparam("eid", type_=BigInteger),
                )
            )
            .order_by(te.c.recorded_at.desc(), te.c.door_event_id.desc())
            .limit(page_size)
        )
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        async with autocommit_conn(self._engine) as conn:
            for _ in range(pages):
                res = (
                    await conn.execute(first_stmt)
                    if cursor is None
                    else await conn.execute(next_stmt, {"ts": cursor[0], "eid": cursor[1]})
                )
                batch = load_sdc_rows(res, _SDCEvent)
                if not batch:
                    break
                out.extend(int(r.door_event_id or 0) for r in batch)
                last = batch[-1]
                cursor = (last.recorded_at, int(last.door_event_id or 0))
        return out

    async def clear_audit_envelopes(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TA))

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        assert self._engine is not None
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
        async with autocommit_conn(self._engine) as conn:
            await conn.execute(insert(_TA), dicts)
            return load_sdc_rows(await conn.execute(_RICH_SELECT_STMT), SdcAuditEnvelope)
