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
    Integer,
    Numeric,
    Text,
    delete,
    insert,
    select,
)
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload

from bench.base import MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput

_PG_MAX_PARAMS = 60_000


class _Base(DeclarativeBase):
    pass


class _Event(_Base):
    __tablename__ = "bench_event"

    bench_event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _Booking(_Base):
    __tablename__ = "bench_booking"

    bench_booking_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    reference_code: Mapped[str] = mapped_column(Text, nullable=False)
    guest_name: Mapped[str] = mapped_column(Text, nullable=False)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    total_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    charges: Mapped[list[_Charge]] = relationship(back_populates="booking")


class _Charge(_Base):
    __tablename__ = "bench_charge"

    bench_charge_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    bench_booking_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("bench_booking.bench_booking_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    booking: Mapped[_Booking] = relationship(back_populates="charges")


class _FeedItem(_Base):
    __tablename__ = "bench_feed_item"

    bench_feed_item_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    sku: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class _EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    bench_event_id: int
    category: str
    code: int
    amount: Decimal
    active: bool
    recorded_at: datetime


_TA_EVENTS = TypeAdapter(list[_EventOut])


def _asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn.removeprefix("postgresql://")
    return dsn


class SqlAlchemyAdapter(OrmAdapter):
    name = "sqlalchemy"
    label = "SQLAlchemy 2"
    driver = "asyncpg"

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._schema = ""

    def version(self) -> str:
        return sa.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            _asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._session_factory = async_sessionmaker(self._engine, expire_on_commit=False)

    async def setup_schema(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            await conn.exec_driver_sql(f'CREATE SCHEMA "{self._schema}"')
            await conn.exec_driver_sql(f'SET search_path TO "{self._schema}"')
            await conn.run_sync(_Base.metadata.create_all)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None

    async def clear_events(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(_Event))

    async def clear_bookings(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(_Charge))
            await s.execute(delete(_Booking))

    async def clear_feed_items(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(_FeedItem))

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
            return (await s.scalars(select(_Event).order_by(_Event.bench_event_id))).all()

    async def api_json_events(self, limit: int) -> bytes:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            rows = (
                await s.scalars(select(_Event).order_by(_Event.bench_event_id).limit(limit))
            ).all()
        return _TA_EVENTS.dump_json(rows)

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
                    insert(_Booking).returning(_Booking.bench_booking_id),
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
            await s.execute(insert(_Charge), charge_rows)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            bookings = (
                await s.scalars(
                    select(_Booking)
                    .options(selectinload(_Booking.charges))
                    .order_by(_Booking.bench_booking_id)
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
                            _Event.bench_event_id,
                            _Event.category,
                            _Event.code,
                            _Event.amount,
                            _Event.active,
                            _Event.recorded_at,
                        ).order_by(_Event.bench_event_id)
                    )
                )
                .mappings()
                .all()
            )
        return pl.DataFrame(rows)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._session_factory is not None
        dicts = df.to_dicts()
        chunk_size = _PG_MAX_PARAMS // 5
        async with self._session_factory() as s, s.begin():
            for i in range(0, len(dicts), chunk_size):
                await s.execute(insert(_Event), dicts[i : i + chunk_size])
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._session_factory is not None
        dicts = [{"sku": r.sku, "label": r.label, "rate": r.rate, "active": r.active} for r in rows]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(_FeedItem), dicts)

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
                await s.execute(sa.update(_FeedItem), to_update)
            if to_insert:
                await s.execute(insert(_FeedItem), to_insert)

        return deltas
