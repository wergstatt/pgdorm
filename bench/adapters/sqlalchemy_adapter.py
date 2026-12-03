"""SQLAlchemy 2.0 (asyncio + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import polars as pl
import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, TypeAdapter
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    insert,
    select,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

from bench.adapters._common import (
    TA_BOOKINGS_NESTED,
    duckdb_aggregate_dicts,
    event_dicts,
)
from bench.adapters._sa_base import PG_MAX_PARAMS, SqlAlchemyFamilyBase
from bench.adapters.stay_sa import SaStayMixin, StaySaBase
from bench.adapters.workflow_sa import SaWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, SummaryRow
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput


class _Base(DeclarativeBase):
    pass


class _Event(_Base):
    __tablename__ = "door_event"

    door_event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _Booking(_Base):
    __tablename__ = "checkout_booking"

    checkout_booking_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    reference_code: Mapped[str] = mapped_column(Text, nullable=False)
    guest_name: Mapped[str] = mapped_column(Text, nullable=False)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    total_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    charges: Mapped[list[_Charge]] = relationship(back_populates="booking")


class _Charge(_Base):
    __tablename__ = "checkout_charge"

    checkout_charge_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    checkout_booking_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("checkout_booking.checkout_booking_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    booking: Mapped[_Booking] = relationship(back_populates="charges")


class _FeedItem(_Base):
    __tablename__ = "rate_feed"

    rate_feed_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class _TenantItem(_Base):
    __tablename__ = "front_desk_note"
    __table_args__ = (Index("idx_front_desk_note_tenant_code", "tenant_id", "code"),)

    front_desk_note_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class _SkuSummary(_Base):
    __tablename__ = "revenue_summary"

    revenue_summary_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    bucket_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    avg_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


class _EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    door_event_id: int
    category: str
    code: int
    amount: Decimal
    active: bool
    recorded_at: datetime


_TA_EVENTS = TypeAdapter(list[_EventOut])


class SqlAlchemyAdapter(SaWorkflowMixin, SaStayMixin, SqlAlchemyFamilyBase):
    name = "sqlalchemy"
    label = "SQLAlchemy 2"
    _metadata = _Base.metadata
    _stay_metadata = StaySaBase.metadata
    _event_cls = _Event
    _booking_cls = _Booking
    _charge_cls = _Charge
    _feed_item_cls = _FeedItem
    _tenant_item_cls = _TenantItem
    _sku_summary_cls = _SkuSummary

    def version(self) -> str:
        return sa.__version__

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            b = _Booking(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            s.add(b)
            await s.flush()
            for c in charges:
                s.add(
                    _Charge(
                        checkout_booking_id=b.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                )
        return b.checkout_booking_id, len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._session_factory is not None
        dicts = event_dicts(rows)
        chunk_size = PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_Event), dicts[i : i + chunk_size])
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (await s.scalars(select(_Event).where(_Event.code.in_(codes)))).all()
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            return (await s.scalars(select(_Event).order_by(_Event.door_event_id))).all()

    async def api_json_events(self, limit: int) -> bytes:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (
                await s.scalars(select(_Event).order_by(_Event.door_event_id).limit(limit))
            ).all()
        return _TA_EVENTS.dump_json(rows)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            bookings = (
                await s.scalars(
                    select(_Booking)
                    .options(selectinload(_Booking.charges))
                    .order_by(_Booking.checkout_booking_id)
                )
            ).all()
        return [(b.reference_code, len(b.charges)) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (
                (
                    await s.execute(
                        select(
                            _Event.door_event_id,
                            _Event.category,
                            _Event.code,
                            _Event.amount,
                            _Event.active,
                            _Event.recorded_at,
                        ).order_by(_Event.door_event_id)
                    )
                )
                .mappings()
                .all()
            )
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._session_factory is not None
        dicts = df.to_dicts()
        chunk_size = PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_Event), dicts[i : i + chunk_size])
        return df.height

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._session_factory is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[dict[str, Any]] = []
        to_insert: list[dict[str, Any]] = []

        async with self._session_factory() as s, s.begin():
            existing = {
                item.sku: item
                for item in (
                    await s.scalars(select(_FeedItem).where(_FeedItem.sku.in_(skus)))
                ).all()
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                    to_update.append(
                        {
                            "rate_feed_id": prev.rate_feed_id,
                            "label": row.label,
                            "rate": row.rate,
                            "active": row.active,
                        }
                    )
                else:
                    deltas.append(("INSERT", row.sku, None, row.rate))
                    to_insert.append(
                        {
                            "sku": row.sku,
                            "label": row.label,
                            "rate": row.rate,
                            "active": row.active,
                        }
                    )
            if to_update:
                await s.execute(sa.update(_FeedItem), to_update)
            if to_insert:
                await s.execute(insert(_FeedItem), to_insert)

        return deltas

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                select(
                    sa.func.set_config("role", RLS_ROLE, True),
                    sa.func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = (
                await s.scalars(select(_TenantItem).order_by(_TenantItem.front_desk_note_id))
            ).all()
            new_bal = await s.scalar(
                sa.update(_TenantItem)
                .where(_TenantItem.code == target_code)
                .values(balance=_TenantItem.balance + delta)
                .returning(_TenantItem.balance)
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            bookings = (
                await s.scalars(
                    select(_Booking)
                    .options(selectinload(_Booking.charges))
                    .order_by(_Booking.checkout_booking_id)
                )
            ).all()
        return TA_BOOKINGS_NESTED.dump_json(bookings)

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._session_factory is not None
        events_df = await self.export_events_to_polars()
        dicts = duckdb_aggregate_dicts(events_df, buckets_per_cat)
        stmt = pg_insert(_SkuSummary).values(dicts)
        upsert = stmt.on_conflict_do_update(
            index_elements=[_SkuSummary.bucket_key],
            set_={
                "event_count": stmt.excluded.event_count,
                "total_amount": stmt.excluded.total_amount,
                "avg_amount": stmt.excluded.avg_amount,
            },
        ).returning(_SkuSummary.bucket_key, _SkuSummary.event_count, _SkuSummary.total_amount)
        async with self._session_factory() as s, s.begin():
            rows = (await s.execute(upsert)).all()
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
