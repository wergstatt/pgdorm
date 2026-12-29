"""Shared asyncpg lifecycle, schema setup, reset, and seeding base for SQLAlchemy-family ORMs."""

from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Numeric,
    Text,
    any_,
    bindparam,
    delete,
    func,
    insert,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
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
    tenant_item_dicts,
)
from bench.base import MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    FeedUpdateInput,
    TenantItemInput,
)
from bench.pg_native_dataset import JobTaskInput, TariffQuoteInput

PG_MAX_PARAMS = 60_000


def build_goc_feed_stmt(tbl: Any) -> Any:
    """Build a 1-RTT single-snapshot UNNEST insert-or-select CTE for `rate_feed`."""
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


def build_bulk_update_feed_stmt(tbl: Any) -> Any:
    """Build a 1-RTT constant-shape UNNEST bulk UPDATE statement for `rate_feed`."""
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
    _tx_checkout_stmt: Any
    _bulk_insert_events_stmt: Any
    _merge_feed_stmt: Any
    _job_task_cls: Any
    _claim_job_stmt: Any
    _tariff_quote_cls: Any
    _stay_guest_cls: Any
    _stay_clear_order: tuple[Any, ...]
    _goc_feed_stmt: Any = None
    _bulk_update_feed_stmt: Any = None

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._autocommit_engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[Any] | None = None
        self._autocommit_session_factory: async_sessionmaker[Any] | None = None
        self._schema = ""

    async def connect(self, dsn: str, schema: str, *, max_size: int = 4) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            asyncpg_dsn(dsn),
            pool_size=max_size,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._autocommit_engine = self._engine.execution_options(isolation_level="AUTOCOMMIT")
        self._session_factory = async_sessionmaker(
            self._engine, class_=self._session_cls, expire_on_commit=False
        )
        self._autocommit_session_factory = async_sessionmaker(
            self._autocommit_engine, class_=self._session_cls, expire_on_commit=False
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
            self._autocommit_engine = None
            self._session_factory = None
            self._autocommit_session_factory = None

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

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._autocommit_session_factory is not None
        params = {
            "ref": booking.reference_code,
            "guest": booking.guest_name,
            "nights": booking.nights,
            "total": booking.total_eur,
            "descs": [c.description for c in charges],
            "qtys": [c.quantity for c in charges],
            "prices": [c.unit_price for c in charges],
        }
        async with self._autocommit_session_factory() as s:
            bid, n_charges = (await s.execute(self._tx_checkout_stmt, params)).one()
        return int(bid), int(n_charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._autocommit_session_factory is not None
        params = {
            "categories": [r.category for r in rows],
            "codes": [r.code for r in rows],
            "amounts": [r.amount for r in rows],
            "actives": [r.active for r in rows],
            "recorded_ats": [r.recorded_at for r in rows],
        }
        async with self._autocommit_session_factory() as s:
            await s.execute(self._bulk_insert_events_stmt, params)
        return len(rows)

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._autocommit_session_factory is not None
        params = {
            "skus": [r.sku for r in feed],
            "labels": [r.label for r in feed],
            "rates": [r.rate for r in feed],
            "actives": [r.active for r in feed],
        }
        async with self._autocommit_session_factory() as s:
            rows = (await s.execute(self._merge_feed_stmt, params)).all()
        return [(str(action), str(sku), old, new) for action, sku, old, new in rows]

    async def get_or_create_feed_items(self, batch: list[FeedItemInput]) -> list[tuple[int, str]]:
        assert self._autocommit_session_factory is not None
        stmt = self._goc_feed_stmt
        if stmt is None:
            stmt = build_goc_feed_stmt(self._feed_item_cls.__table__)
            self._goc_feed_stmt = stmt
        params = {
            "skus": [r.sku for r in batch],
            "labels": [r.label for r in batch],
            "rates": [r.rate for r in batch],
            "actives": [r.active for r in batch],
        }
        async with self._autocommit_session_factory() as s:
            rows = (await s.execute(stmt, params)).all()
        return [(int(rid), str(sku)) for rid, sku in rows]

    async def bulk_update_feed_items(self, updates: list[FeedUpdateInput]) -> int:
        assert self._autocommit_session_factory is not None
        stmt = self._bulk_update_feed_stmt
        if stmt is None:
            stmt = build_bulk_update_feed_stmt(self._feed_item_cls.__table__)
            self._bulk_update_feed_stmt = stmt
        params = {
            "ids": [u.rate_feed_id for u in updates],
            "labels": [u.label for u in updates],
            "rates": [u.rate for u in updates],
            "actives": [u.active for u in updates],
        }
        async with self._autocommit_session_factory() as s:
            await s.execute(stmt, params)
        return len(updates)

    async def clear_job_tasks(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._job_task_cls))

    async def seed_job_tasks(self, tasks: list[JobTaskInput]) -> None:
        assert self._session_factory is not None
        dicts = [
            {"queue_name": t.queue_name, "payload": t.payload, "state_code": t.state_code}
            for t in tasks
        ]
        async with self._session_factory() as s, s.begin():
            await s.execute(insert(self._job_task_cls), dicts)

    async def claim_job_batch(
        self, queue_name: str, worker_id: str, limit: int
    ) -> list[tuple[int, str]]:
        assert self._autocommit_session_factory is not None
        params = {"q_name": queue_name, "w_id": worker_id, "batch_limit": limit}
        async with self._autocommit_session_factory() as s:
            rows = (await s.execute(self._claim_job_stmt, params)).all()
        return [(int(tid), str(p)) for tid, p in rows]

    async def clear_tariff_data(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(delete(self._tariff_quote_cls))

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
                await s.execute(insert(self._tariff_quote_cls), q_dicts[i : i + chunk])

    async def clear_stay_graph(self) -> None:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            for cls in self._stay_clear_order:
                await s.execute(delete(cls))

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._autocommit_session_factory is not None
        guest_cls = self._stay_guest_cls
        out: list[str] = []
        async with self._autocommit_session_factory() as s:
            for gid in ids:
                row = await s.get(guest_cls, gid)
                assert row is not None
                out.append(f"{row.first_name} {row.last_name}")
        return out
