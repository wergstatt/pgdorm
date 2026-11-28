"""SQLModel (asyncio + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import polars as pl
import sqlalchemy as sa
import sqlmodel
from pydantic import TypeAdapter
from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Numeric, delete, insert
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlmodel import Field, Relationship, SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from bench.base import MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput

_PG_MAX_PARAMS = 60_000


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


_TA_SM_EVENTS = TypeAdapter(list[_SMEvent])


def _asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn.removeprefix("postgresql://")
    return dsn


class SqlModelAdapter(OrmAdapter):
    name = "sqlmodel"
    label = "SQLModel"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._schema = ""

    def version(self) -> str:
        return sqlmodel.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            _asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._session_factory = async_sessionmaker(
            self._engine, class_=AsyncSession, expire_on_commit=False
        )

    async def setup_schema(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            await conn.exec_driver_sql(f'CREATE SCHEMA "{self._schema}"')
            await conn.exec_driver_sql(f'SET search_path TO "{self._schema}"')
            await conn.run_sync(SQLModel.metadata.create_all)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None

    async def clear_events(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.exec(delete(_SMEvent))

    async def clear_bookings(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.exec(delete(_SMCharge))
            await s.exec(delete(_SMBooking))

    async def clear_feed_items(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.exec(delete(_SMFeedItem))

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
        dicts = [
            {
                "category": r.category,
                "code": r.code,
                "amount": r.amount,
                "active": r.active,
                "recorded_at": r.recorded_at,
            }
            for r in rows
        ]
        chunk_size = _PG_MAX_PARAMS // 5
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

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            booking_rows = [
                {
                    "reference_code": b.reference_code,
                    "guest_name": b.guest_name,
                    "nights": b.nights,
                    "total_eur": b.total_eur,
                }
                for b, _ in items
            ]
            ids = (
                await s.scalars(
                    insert(_SMBooking).returning(col(_SMBooking.bench_booking_id)),
                    booking_rows,
                )
            ).all()
            charge_rows = [
                {
                    "bench_booking_id": bid,
                    "description": c.description,
                    "quantity": c.quantity,
                    "unit_price": c.unit_price,
                }
                for bid, (_, charges) in zip(ids, items, strict=True)
                for c in charges
            ]
            await s.execute(insert(_SMCharge), charge_rows)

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
        chunk_size = _PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_SMEvent), dicts[i : i + chunk_size])
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._session_factory is not None
        dicts = [{"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in rows]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(_SMFeedItem), dicts)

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
