"""PostgreSQL-native expansion benchmarks mixin for SQLDataclass."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import BigInteger, DateTime, Index, Numeric, Text, delete, insert, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqldataclass import Field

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
from bench.adapters.stay_sqldataclass import (
    SdcBase,
    SdcBooking,
    SdcDormitory,
    SdcGuest,
    SdcPayment,
    SdcRoom,
    SdcRoomAssignment,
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


def _m2m_chain_stmt() -> Any:
    tb, tg, ta, tr, td = (
        SdcBooking.__table__,
        SdcGuest.__table__,
        SdcRoomAssignment.__table__,
        SdcRoom.__table__,
        SdcDormitory.__table__,
    )
    return (
        select(
            tb.c.booking_id,
            tb.c.guest_id,
            tb.c.reference_code,
            tb.c.status_id,
            tb.c.nights,
            tg.c.first_name,
            tg.c.last_name,
            tg.c.loyalty_tier_id,
            tr.c.room_id,
            tr.c.dormitory_id,
            tr.c.number,
            tr.c.floor,
            td.c.region_id,
            td.c.name.label("dorm_name"),
        )
        .join(tg, tg.c.guest_id == tb.c.guest_id)
        .join(ta, ta.c.booking_id == tb.c.booking_id)
        .join(tr, tr.c.room_id == ta.c.room_id)
        .join(td, td.c.dormitory_id == tr.c.dormitory_id)
        .where(tb.c.status_id == int(BookingStatus.CONFIRMED))
        .order_by(tb.c.booking_id)
    )


class SdcNativeMixin:
    _engine: Any
    _feed_item_tbl: Any

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._engine is not None
        dicts = [
            {"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in batch
        ]
        skus = [r.sku for r in batch]
        tbl = self._feed_item_tbl
        async with self._engine.begin() as conn:
            await conn.execute(
                pg_insert(tbl).on_conflict_do_nothing(index_elements=["sku"]),
                dicts,
            )
            rows = (
                await conn.execute(
                    sa.select(tbl.c.rate_feed_id, tbl.c.sku).where(tbl.c.sku.in_(skus))
                )
            ).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def clear_job_tasks(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(SdcJobTask.__table__))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._engine is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._engine.begin() as conn:
            await conn.execute(insert(SdcJobTask.__table__), dicts)

    async def reset_claimed_tasks(self) -> None:
        assert self._engine is not None
        tj = SdcJobTask.__table__
        async with self._engine.begin() as conn:
            await conn.execute(
                update(tj).where(tj.c.state_code != 0).values(claimed_by=None, state_code=0)
            )

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._engine is not None
        tj = SdcJobTask.__table__
        async with self._engine.begin() as conn:
            ids = list(
                (
                    await conn.scalars(
                        select(tj.c.job_task_id)
                        .where(tj.c.queue_name == queue_name, tj.c.state_code == 0)
                        .order_by(tj.c.job_task_id)
                        .limit(limit)
                        .with_for_update(skip_locked=True)
                    )
                ).all()
            )
            if not ids:
                return []
            rows = (
                await conn.execute(
                    update(tj)
                    .where(tj.c.job_task_id.in_(ids))
                    .values(claimed_by=worker_id, state_code=1)
                    .returning(tj.c.job_task_id, tj.c.payload)
                )
            ).all()
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_booking_companions(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(SdcBookingCompanion.__table__))

    async def seed_booking_companions(self, companions_per_booking: int) -> None:
        assert self._engine is not None
        tb, tg = SdcBooking.__table__, SdcGuest.__table__
        async with self._engine.begin() as conn:
            bk_ids = list(
                (await conn.scalars(select(tb.c.booking_id).order_by(tb.c.booking_id))).all()
            )
            guest_ids = list(
                (await conn.scalars(select(tg.c.guest_id).order_by(tg.c.guest_id))).all()
            )
            pairs = make_booking_companions(len(bk_ids), len(guest_ids), companions_per_booking)
            await conn.execute(
                insert(SdcBookingCompanion.__table__),
                [{"booking_id": bk_ids[b], "guest_id": guest_ids[g]} for b, g in pairs],
            )

    async def load_nested_m2m_bookings(self) -> Sequence[Any]:
        assert self._engine is not None
        tg, tp, tbc = SdcGuest.__table__, SdcPayment.__table__, SdcBookingCompanion.__table__
        async with self._engine.connect() as conn:
            chain_rows = (await conn.execute(_m2m_chain_stmt())).mappings().all()
            if not chain_rows:
                return []
            bk_ids = [int(r["booking_id"]) for r in chain_rows]
            pm_map: dict[int, list[SdcPayment]] = {}
            for r in (
                await conn.execute(
                    select(tp).where(tp.c.booking_id.in_(bk_ids)).order_by(tp.c.payment_id)
                )
            ).mappings():
                pm_map.setdefault(int(r["booking_id"]), []).append(SdcPayment(**dict(r)))
            comp_map: dict[int, list[SdcGuest]] = {}
            comp_rows = (
                await conn.execute(
                    select(tbc.c.booking_id, tg)
                    .join(tg, tbc.c.guest_id == tg.c.guest_id)
                    .where(tbc.c.booking_id.in_(bk_ids))
                    .order_by(tg.c.guest_id)
                )
            ).mappings()
            for r in comp_rows:
                bid = int(r["booking_id"])
                comp_map.setdefault(bid, []).append(
                    SdcGuest(
                        guest_id=r["guest_id"],
                        first_name=r["first_name"],
                        last_name=r["last_name"],
                        loyalty_tier_id=r["loyalty_tier_id"],
                    )
                )
        out: list[SaBookingM2mOut] = []
        for r in chain_rows:
            bid = int(r["booking_id"])
            bk = SdcBooking(
                booking_id=bid,
                guest_id=int(r["guest_id"]),
                reference_code=str(r["reference_code"]),
                status_id=int(r["status_id"]),
                nights=int(r["nights"]),
            )
            lead = SdcGuest(
                guest_id=int(r["guest_id"]),
                first_name=str(r["first_name"]),
                last_name=str(r["last_name"]),
                loyalty_tier_id=int(r["loyalty_tier_id"]),
            )
            room = SdcRoom(
                room_id=int(r["room_id"]),
                dormitory_id=int(r["dormitory_id"]),
                number=str(r["number"]),
                floor=int(r["floor"]),
            )
            dorm = SdcDormitory(
                dormitory_id=int(r["dormitory_id"]),
                region_id=int(r["region_id"]),
                name=str(r["dorm_name"]),
            )
            out.append(
                SaBookingM2mOut(
                    booking=_BookingCoreOut.model_validate(bk),
                    lead=_GuestOut.model_validate(lead),
                    room=_RoomOut.model_validate(room),
                    dormitory=_DormOut.model_validate(dorm),
                    companions=[_GuestOut.model_validate(g) for g in comp_map.get(bid, [])],
                    payments=[_PaymentOut.model_validate(p) for p in pm_map.get(bid, [])],
                )
            )
        return out

    async def clear_tariff_data(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(SdcTariffQuote.__table__))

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
                await conn.execute(insert(SdcTariffQuote.__table__), q_dicts[i : i + chunk])

    async def query_latest_tariffs(self) -> Sequence[Any]:
        assert self._engine is not None
        tq = SdcTariffQuote.__table__
        stmt = select(tq).distinct(tq.c.site_num).order_by(tq.c.site_num, tq.c.effective_at.desc())
        async with self._engine.connect() as conn:
            return [SdcTariffQuote(**dict(r)) for r in (await conn.execute(stmt)).mappings()]

    async def list_feed_item_ids(self) -> list[int]:
        assert self._engine is not None
        tf = self._feed_item_tbl
        async with self._engine.connect() as conn:
            rows = (await conn.scalars(select(tf.c.rate_feed_id).order_by(tf.c.rate_feed_id))).all()
        return [int(fid) for fid in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        assert self._engine is not None
        tf = self._feed_item_tbl
        params = [
            {"b_id": u.rate_feed_id, "label": u.label, "rate": u.rate, "active": u.active}
            for u in updates
        ]
        async with self._engine.begin() as conn:
            await conn.execute(
                update(tf)
                .where(tf.c.rate_feed_id == sa.bindparam("b_id"))
                .values(
                    label=sa.bindparam("label"),
                    rate=sa.bindparam("rate"),
                    active=sa.bindparam("active"),
                ),
                params,
            )
        return len(updates)

    async def keyset_paginate_events(self, pages: int, page_size: int) -> list[int]:
        from bench.adapters.sqldataclass_adapter import _SDCEvent

        assert self._engine is not None
        te = _SDCEvent.__table__
        out: list[int] = []
        cursor: tuple[datetime, int] | None = None
        async with self._engine.connect() as conn:
            for _ in range(pages):
                stmt = select(te)
                if cursor is not None:
                    stmt = stmt.where(
                        sa.tuple_(te.c.recorded_at, te.c.door_event_id)
                        < sa.tuple_(cursor[0], cursor[1])
                    )
                stmt = stmt.order_by(te.c.recorded_at.desc(), te.c.door_event_id.desc()).limit(
                    page_size
                )
                batch = [_SDCEvent(**dict(r)) for r in (await conn.execute(stmt)).mappings()]
                if not batch:
                    break
                out.extend(int(r.door_event_id or 0) for r in batch)
                last = batch[-1]
                cursor = (last.recorded_at, int(last.door_event_id or 0))
        return out

    async def clear_audit_envelopes(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(SdcAuditEnvelope.__table__))

    async def rich_types_roundtrip(self, rows: list[AuditEnvelopeInput]) -> Sequence[Any]:
        assert self._engine is not None
        ta = SdcAuditEnvelope.__table__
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
        async with self._engine.begin() as conn:
            await conn.execute(insert(ta), dicts)
        async with self._engine.connect() as conn:
            res = await conn.execute(
                select(ta)
                .where(ta.c.source == "desk", ta.c.severity >= 3)
                .order_by(ta.c.audit_envelope_id)
            )
            return [SdcAuditEnvelope(**dict(r)) for r in res.mappings()]
