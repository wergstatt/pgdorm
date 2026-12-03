"""SQLModel (asyncio + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import polars as pl
import sqlalchemy as sa
import sqlmodel
from pydantic import TypeAdapter
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, Numeric, insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import selectinload
from sqlmodel import Field, Relationship, SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from bench.adapters._common import (
    TA_BOOKINGS_NESTED,
    duckdb_aggregate_dicts,
    event_dicts,
)
from bench.adapters._sa_base import PG_MAX_PARAMS, SqlAlchemyFamilyBase
from bench.adapters.stay_sqlmodel import SmStayMixin
from bench.adapters.workflow_sqlmodel import SmWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, SummaryRow
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput


class _SMBase(SQLModel):
    pass


class _SMEvent(_SMBase, table=True):
    __tablename__ = "bench_event"

    bench_event_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    category: str
    code: int
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    active: bool
    recorded_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class _SMBooking(_SMBase, table=True):
    __tablename__ = "bench_booking"

    bench_booking_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    charges: list[_SMCharge] = Relationship(back_populates="booking")


class _SMCharge(_SMBase, table=True):
    __tablename__ = "bench_charge"

    bench_charge_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    bench_booking_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("bench_booking.bench_booking_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    description: str
    quantity: int
    unit_price: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    booking: _SMBooking = Relationship(back_populates="charges")


class _SMFeedItem(_SMBase, table=True):
    __tablename__ = "bench_feed_item"

    bench_feed_item_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    sku: str = Field(unique=True)
    label: str
    rate: Decimal = Field(sa_column=Column(Numeric(10, 2), nullable=False))
    active: bool


class _SMTenantItem(_SMBase, table=True):
    __tablename__ = "bench_tenant_item"
    __table_args__ = (Index("idx_bench_tenant_item_tenant_code", "tenant_id", "code"),)

    bench_tenant_item_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    tenant_id: str
    code: str = Field(unique=True)
    balance: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


class _SMSkuSummary(_SMBase, table=True):
    __tablename__ = "bench_sku_summary"

    bench_sku_summary_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    bucket_key: str = Field(unique=True)
    event_count: int
    total_amount: Decimal = Field(sa_column=Column(Numeric(14, 2), nullable=False))
    avg_amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


_TA_SM_EVENTS = TypeAdapter(list[_SMEvent])


class SqlModelAdapter(SmWorkflowMixin, SmStayMixin, SqlAlchemyFamilyBase):
    name = "sqlmodel"
    label = "SQLModel"
    _metadata = SQLModel.metadata
    _session_cls = AsyncSession
    _event_cls = _SMEvent
    _booking_cls = _SMBooking
    _charge_cls = _SMCharge
    _feed_item_cls = _SMFeedItem
    _tenant_item_cls = _SMTenantItem
    _sku_summary_cls = _SMSkuSummary

    def version(self) -> str:
        return sqlmodel.__version__

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            b = _SMBooking(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            s.add(b)
            await s.flush()
            assert b.bench_booking_id is not None
            for c in charges:
                s.add(
                    _SMCharge(
                        bench_booking_id=b.bench_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                )
        return b.bench_booking_id, len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._session_factory is not None
        dicts = event_dicts(rows)
        chunk_size = PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (await s.exec(select(_SMEvent).where(col(_SMEvent.code).in_(codes)))).all()
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            return (await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)))).all()

    async def api_json_events(self, limit: int) -> bytes:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (
                await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)).limit(limit))
            ).all()
        return _TA_SM_EVENTS.dump_json(rows)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            bookings = (
                await s.exec(
                    select(_SMBooking)
                    .options(selectinload(_SMBooking.charges))  # type: ignore[arg-type]
                    .order_by(col(_SMBooking.bench_booking_id))
                )
            ).all()
        return [(b.reference_code, len(b.charges)) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (await s.exec(select(_SMEvent).order_by(col(_SMEvent.bench_event_id)))).all()
        return pl.DataFrame([r.model_dump() for r in rows])

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._session_factory is not None
        dicts = df.to_dicts()
        chunk_size = PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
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
                    await s.exec(select(_SMFeedItem).where(col(_SMFeedItem.sku).in_(skus)))
                ).all()
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                    to_update.append(
                        {
                            "bench_feed_item_id": prev.bench_feed_item_id,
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
                await s.execute(sa.update(_SMFeedItem), to_update)
            if to_insert:
                await s.execute(insert(_SMFeedItem), to_insert)

        return deltas

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                sa.select(
                    sa.func.set_config("role", RLS_ROLE, True),
                    sa.func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = (
                await s.exec(
                    select(_SMTenantItem).order_by(col(_SMTenantItem.bench_tenant_item_id))
                )
            ).all()
            new_bal = await s.scalar(
                sa.update(_SMTenantItem)
                .where(col(_SMTenantItem.code) == target_code)
                .values(balance=col(_SMTenantItem.balance) + delta)
                .returning(col(_SMTenantItem.balance))
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            bookings = (
                await s.exec(
                    select(_SMBooking)
                    .options(selectinload(_SMBooking.charges))  # type: ignore[arg-type]
                    .order_by(col(_SMBooking.bench_booking_id))
                )
            ).all()
        return TA_BOOKINGS_NESTED.dump_json(bookings)

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._session_factory is not None
        events_df = await self.export_events_to_polars()
        dicts = duckdb_aggregate_dicts(events_df, buckets_per_cat)
        stmt = pg_insert(_SMSkuSummary).values(dicts)
        upsert = stmt.on_conflict_do_update(
            index_elements=[col(_SMSkuSummary.bucket_key)],
            set_={
                "event_count": stmt.excluded.event_count,
                "total_amount": stmt.excluded.total_amount,
                "avg_amount": stmt.excluded.avg_amount,
            },
        ).returning(
            col(_SMSkuSummary.bucket_key),
            col(_SMSkuSummary.event_count),
            col(_SMSkuSummary.total_amount),
        )
        async with self._session_factory() as s, s.begin():
            rows = (await s.execute(upsert)).all()
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in rows]
