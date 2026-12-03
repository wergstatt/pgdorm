"""SQLDataclass (sync SQLAlchemy 2 Core + psycopg v3) benchmark adapter."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import polars as pl
import sqldataclass
from pydantic import TypeAdapter
from sqlalchemy import Engine, create_engine, delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqldataclass import SQLDataclass, insert_many, load_all

from bench.adapters._common import (
    booking_dicts,
    charge_dicts,
    duckdb_aggregate_dicts,
    event_dicts,
    feed_item_dicts,
    rls_setup_ddl,
    summary_dicts,
    tenant_item_dicts,
)
from bench.adapters.sqldataclass_models import (
    SdBooking,
    SdCharge,
    SdEvent,
    SdFeedItem,
    SdSkuSummary,
    SdTenantItem,
)
from bench.adapters.stay_sqldataclass import SdStayMixin
from bench.adapters.workflow_sqldataclass import SdWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter, SummaryRow
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    SummaryInput,
    TenantItemInput,
)

_EVENT_LIST_ADAPTER = TypeAdapter(list[SdEvent])
_BOOKING_LIST_ADAPTER = TypeAdapter(list[SdBooking])
_PG_MAX_PARAMS = 60_000


def _psycopg_dsn(dsn: str) -> str:
    if dsn.startswith("postgresql://"):
        return "postgresql+psycopg://" + dsn.removeprefix("postgresql://")
    return dsn


class SqlDataclassAdapter(SdWorkflowMixin, SdStayMixin, OrmAdapter):
    name = "sqldataclass"
    label = "SQLDataclass"
    driver = "psycopg3 (sync)"
    sync_orm = True

    def __init__(self) -> None:
        self._engine: Engine | None = None
        self._schema = ""

    def version(self) -> str:
        return str(sqldataclass.__version__)

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._engine = create_engine(
            _psycopg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"options": f"-c search_path={schema}"},
        )
        SQLDataclass.bind(self._engine)

    async def setup_schema(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            conn.exec_driver_sql(f'CREATE SCHEMA "{self._schema}"')
            conn.exec_driver_sql(f'SET search_path TO "{self._schema}"')
            SQLDataclass.metadata.create_all(conn)
            for stmt in rls_setup_ddl(self._schema):
                conn.exec_driver_sql(stmt)

    async def close(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None

    async def clear_events(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.execute(delete(SdEvent.__table__))

    async def clear_bookings(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.execute(delete(SdCharge.__table__))
            conn.execute(delete(SdBooking.__table__))

    async def clear_feed_items(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.execute(delete(SdFeedItem.__table__))

    async def clear_tenant_items(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.execute(delete(SdTenantItem.__table__))

    async def clear_summaries(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            conn.execute(delete(SdSkuSummary.__table__))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._engine is not None
        with self._engine.begin() as conn:
            bid = int(
                conn.execute(
                    insert(SdBooking.__table__)
                    .values(
                        reference_code=booking.reference_code,
                        guest_name=booking.guest_name,
                        nights=booking.nights,
                        total_eur=booking.total_eur,
                    )
                    .returning(SdBooking.__table__.c.checkout_booking_id)
                ).scalar_one()
            )
            insert_many(
                conn,
                SdCharge,
                [
                    {
                        "checkout_booking_id": bid,
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in charges
                ],
            )
        return bid, len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._engine is not None
        payload = event_dicts(rows)
        chunk = max(1, _PG_MAX_PARAMS // 5)
        with self._engine.begin() as conn:
            for i in range(0, len(payload), chunk):
                insert_many(conn, SdEvent, payload[i : i + chunk])
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._engine is not None
        with self._engine.connect() as conn:
            return int(
                conn.execute(
                    select(func.count())
                    .select_from(SdEvent.__table__)
                    .where(SdEvent.__table__.c.code.in_(codes))
                ).scalar_one()
            )

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._engine is not None
        with self._engine.connect() as conn:
            return load_all(
                conn,
                select(SdEvent.__table__).order_by(SdEvent.__table__.c.door_event_id),
                SdEvent,
            )

    async def api_json_events(self, limit: int) -> bytes:
        assert self._engine is not None
        with self._engine.connect() as conn:
            rows = load_all(
                conn,
                select(SdEvent.__table__).order_by(SdEvent.__table__.c.door_event_id).limit(limit),
                SdEvent,
            )
        return _EVENT_LIST_ADAPTER.dump_json(rows)

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            ids = list(
                conn.execute(
                    insert(SdBooking.__table__).returning(
                        SdBooking.__table__.c.checkout_booking_id
                    ),
                    booking_dicts(items),
                ).scalars()
            )
            insert_many(conn, SdCharge, charge_dicts(ids, items))

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._engine is not None
        with self._engine.connect() as conn:
            bookings = SdBooking.load_all(conn, order_by=SdBooking.__table__.c.checkout_booking_id)
        return [(b.reference_code, len(b.charges)) for b in bookings]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._engine is not None
        with self._engine.connect() as conn:
            rows = load_all(
                conn,
                select(SdEvent.__table__).order_by(SdEvent.__table__.c.door_event_id),
                SdEvent,
            )
        return pl.DataFrame(
            {
                "category": [r.category for r in rows],
                "code": pl.Series([r.code for r in rows], dtype=pl.Int32),
                "amount": pl.Series([r.amount for r in rows], dtype=pl.Decimal(12, 2)),
                "active": [r.active for r in rows],
                "recorded_at": pl.Series(
                    [r.recorded_at for r in rows], dtype=pl.Datetime("us", "UTC")
                ),
            }
        )

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._engine is not None
        payload = df.to_dicts()
        chunk = max(1, _PG_MAX_PARAMS // 5)
        with self._engine.begin() as conn:
            for i in range(0, len(payload), chunk):
                insert_many(conn, SdEvent, payload[i : i + chunk])
        return df.height

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            insert_many(conn, SdFeedItem, feed_item_dicts(rows))

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._engine is not None
        tbl = SdFeedItem.__table__
        skus = [r.sku for r in feed]
        with self._engine.begin() as conn:
            existing = {
                row.sku: row.rate
                for row in conn.execute(
                    select(tbl.c.sku, tbl.c.rate).where(tbl.c.sku.in_(skus))
                ).all()
            }
            stmt = pg_insert(tbl).values(feed_item_dicts(feed))
            stmt = stmt.on_conflict_do_update(
                index_elements=[tbl.c.sku],
                set_={"label": stmt.excluded.label, "rate": stmt.excluded.rate},
            )
            conn.execute(stmt)
        return [
            ("UPDATE" if r.sku in existing else "INSERT", r.sku, existing.get(r.sku), r.rate)
            for r in feed
        ]

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            insert_many(conn, SdTenantItem, tenant_item_dicts(rows))

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        tbl = SdTenantItem.__table__
        with self._engine.begin() as conn:
            conn.execute(text(f"SET LOCAL ROLE {RLS_ROLE}"))
            conn.execute(text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": tenant_id})
            items = load_all(conn, select(tbl).order_by(tbl.c.front_desk_note_id), SdTenantItem)
            new_bal = Decimal(
                conn.execute(
                    update(tbl)
                    .where(tbl.c.code == target_code)
                    .values(balance=tbl.c.balance + delta)
                    .returning(tbl.c.balance)
                ).scalar_one()
            )
        return len(items), new_bal

    async def nested_json_bookings(self) -> bytes:
        assert self._engine is not None
        with self._engine.connect() as conn:
            bookings = SdBooking.load_all(conn, order_by=SdBooking.__table__.c.checkout_booking_id)
        return _BOOKING_LIST_ADAPTER.dump_json(bookings)

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._engine is not None
        if rows:
            with self._engine.begin() as conn:
                insert_many(conn, SdSkuSummary, summary_dicts(rows))

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        events_df = await self.export_events_to_polars()
        rows = duckdb_aggregate_dicts(events_df, buckets_per_cat)
        assert self._engine is not None
        tbl = SdSkuSummary.__table__
        with self._engine.begin() as conn:
            stmt = pg_insert(tbl).values(rows)
            stmt = stmt.on_conflict_do_update(
                index_elements=[tbl.c.bucket_key],
                set_={
                    "event_count": stmt.excluded.event_count,
                    "total_amount": stmt.excluded.total_amount,
                    "avg_amount": stmt.excluded.avg_amount,
                },
            )
            conn.execute(stmt)
            out = conn.execute(
                select(tbl.c.bucket_key, tbl.c.event_count, tbl.c.total_amount).order_by(
                    tbl.c.bucket_key
                )
            ).all()
        return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in out]
