"""Shared asyncpg lifecycle, schema setup, reset, and seeding base for SQLAlchemy-family ORMs."""

from typing import Any

from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from bench.adapters._common import (
    booking_dicts,
    charge_dicts,
    feed_item_dicts,
    rls_setup_ddl,
    summary_dicts,
    tenant_item_dicts,
)
from bench.base import OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    FeedItemInput,
    SummaryInput,
    TenantItemInput,
)

PG_MAX_PARAMS = 60_000


def asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+asyncpg://" + dsn.removeprefix("postgresql://")
    return dsn


class SqlAlchemyFamilyBase(OrmAdapter):
    """Shared connection, DDL, reset, and seed helpers for SQLAlchemy 2 & SQLModel adapters."""

    driver = "asyncpg"
    _metadata: Any
    _stay_metadata: Any = None
    _session_cls: type[AsyncSession] = AsyncSession
    _event_cls: Any
    _booking_cls: Any
    _charge_cls: Any
    _feed_item_cls: Any
    _tenant_item_cls: Any
    _sku_summary_cls: Any

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[Any] | None = None
        self._schema = ""

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._session_factory = async_sessionmaker(
            self._engine, class_=self._session_cls, expire_on_commit=False
        )

    async def setup_schema(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            await conn.exec_driver_sql(f'CREATE SCHEMA "{self._schema}"')
            await conn.exec_driver_sql(f'SET search_path TO "{self._schema}"')
            await conn.run_sync(self._metadata.create_all)
            if self._stay_metadata is not None:
                await conn.run_sync(self._stay_metadata.create_all)
            for stmt in rls_setup_ddl(self._schema):
                await conn.exec_driver_sql(stmt)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None

    async def clear_events(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._event_cls))

    async def clear_bookings(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._charge_cls))
            await s.execute(delete(self._booking_cls))

    async def clear_feed_items(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._feed_item_cls))

    async def clear_tenant_items(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._tenant_item_cls))

    async def clear_summaries(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._sku_summary_cls))

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            ids = (
                await s.scalars(
                    insert(self._booking_cls).returning(
                        self._booking_cls.__table__.c.checkout_booking_id
                    ),
                    booking_dicts(items),
                )
            ).all()
            await s.execute(insert(self._charge_cls), charge_dicts(ids, items))

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(self._feed_item_cls), feed_item_dicts(rows))

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(self._tenant_item_cls), tenant_item_dicts(rows))

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(self._sku_summary_cls), summary_dicts(rows))
