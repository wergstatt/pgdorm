"""pgdorm (Rust PG v3 binary wire + PyO3 __slots__ + Arrow C Stream) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import duckdb
import polars as pl
import pyarrow as pa
from pydantic import TypeAdapter

import pgdorm as pg
import pgdorm.migrate as pgm
from bench.adapters.stay_pgdorm import STAY_TABLES, PgdormStayMixin
from bench.adapters.workflow_pgdorm import PgdormWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter, SummaryRow
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    SummaryInput,
    TenantItemInput,
    reverse_etl_duckdb_sql,
)
from pgdorm import Col


class BenchEvent(pg.Table):
    bench_event_id: Col[int] = pg.pk(default=pg.identity())
    category: Col[str]
    code: Col[pg.Int4]
    amount: Col[Decimal] = pg.col(precision=12, scale=2)
    active: Col[bool]
    recorded_at: Col[datetime]


class BenchBooking(pg.Table):
    bench_booking_id: Col[int] = pg.pk(default=pg.identity())
    reference_code: Col[str]
    guest_name: Col[str]
    nights: Col[pg.Int4]
    total_eur: Col[Decimal] = pg.col(precision=12, scale=2)


class BenchCharge(pg.Table):
    bench_charge_id: Col[int] = pg.pk(default=pg.identity())
    bench_booking_id: Col[int] = pg.fk(BenchBooking, on_delete=pg.enums.OnDelete.CASCADE)
    description: Col[str]
    quantity: Col[pg.Int4]
    unit_price: Col[Decimal] = pg.col(precision=12, scale=2)


class BenchFeedItem(pg.Table):
    bench_feed_item_id: Col[int] = pg.pk(default=pg.identity())
    sku: Col[str] = pg.col(unique=True)
    label: Col[str]
    rate: Col[Decimal] = pg.col(precision=10, scale=2)
    active: Col[bool]


class BenchFeedStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[str]
    label: Col[str]
    rate: Col[Decimal] = pg.col(precision=10, scale=2)
    active: Col[bool]


class BenchTenantItem(pg.Table):
    bench_tenant_item_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str]
    code: Col[str] = pg.col(unique=True)
    balance: Col[Decimal] = pg.col(precision=12, scale=2)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.tenant_id, cls.code),)


class BenchSkuSummary(pg.Table):
    bench_sku_summary_id: Col[int] = pg.pk(default=pg.identity())
    bucket_key: Col[str] = pg.col(unique=True)
    event_count: Col[pg.Int4]
    total_amount: Col[Decimal] = pg.col(precision=14, scale=2)
    avg_amount: Col[Decimal] = pg.col(precision=12, scale=2)


class BenchSummaryStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    bucket_key: Col[str]
    event_count: Col[pg.Int4]
    total_amount: Col[Decimal] = pg.col(precision=14, scale=2)
    avg_amount: Col[Decimal] = pg.col(precision=12, scale=2)


_PREP_BOOKING = pg.prepare(
    lambda ref, guest, nights, total: (
        pg.insert(BenchBooking)
        .values(BenchBooking(reference_code=ref, guest_name=guest, nights=nights, total_eur=total))
        .returning(BenchBooking)
    )
)
_PREP_CHARGE = pg.prepare(
    lambda desc, qty, price: (
        pg.insert(BenchCharge)
        .values(
            BenchCharge(
                bench_booking_id=pg.currval(BenchBooking.bench_booking_id),
                description=desc,
                quantity=qty,
                unit_price=price,
            )
        )
        .returning(BenchCharge)
    )
)
_NESTED_BOOKINGS_STMT = pg.lateral_jsonb(
    BenchBooking,
    BenchCharge,
    on=(BenchBooking.bench_booking_id, BenchCharge.bench_booking_id),
    fields=[
        BenchCharge.bench_charge_id,
        BenchCharge.description,
        BenchCharge.quantity,
        BenchCharge.unit_price,
    ],
    alias="charges",
    parent_cols=(
        BenchBooking.bench_booking_id,
        BenchBooking.reference_code,
        BenchBooking.guest_name,
        BenchBooking.nights,
        BenchBooking.total_eur,
    ),
    child_order_by=(BenchCharge.bench_charge_id.asc(),),
).order_by(BenchBooking.bench_booking_id.asc())
_MERGE_SUMMARY_STMT = (
    pg.merge(BenchSkuSummary)
    .using(BenchSummaryStage)
    .on(BenchSkuSummary.bucket_key)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        BenchSkuSummary.bucket_key,
        BenchSkuSummary.event_count,
        BenchSkuSummary.total_amount,
    )
)

_TA_EVENTS = TypeAdapter(list[BenchEvent])
_CHARGES_REL = pg.SplitRelation(
    name="charges",
    child_table=BenchCharge,
    child_fk=BenchCharge.bench_booking_id,
    parent_key=BenchBooking.bench_booking_id,
    order_by=(BenchCharge.bench_charge_id.asc(),),
)
_MERGE_FEED_STMT = (
    pg.merge(BenchFeedItem)
    .using(BenchFeedStage)
    .on(BenchFeedItem.sku)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        pg.merge_action(),
        BenchFeedItem.sku,
        pg.old(BenchFeedItem.rate),
        pg.new(BenchFeedItem.rate),
    )
)


class PgdormAdapter(PgdormWorkflowMixin, PgdormStayMixin, OrmAdapter):
    name = "pgdorm"
    label = "pgdorm"
    driver = "pgdorm-wire (Rust)"

    def __init__(self) -> None:
        self._pool: pg.Pool | None = None
        self._schema = ""

    def version(self) -> str:
        return pg.engine_version()

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._pool = await pg.Pool.connect(dsn, max_size=4, search_path=schema)

    async def setup_schema(self) -> None:
        assert self._pool is not None
        await self._pool.drop_schema(self._schema, cascade=True)
        await self._pool.create_schema(self._schema)
        await self._pool.create_all(BenchEvent, BenchBooking, BenchCharge, BenchFeedItem)
        await self._pool.create_all(BenchTenantItem, BenchSkuSummary, *STAY_TABLES)
        await pgm.apply_ddl(
            self._pool,
            pgm.grant_schema(self._schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.SCHEMA_USAGE),
            pgm.grant_schema(self._schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_TABLES),
            pgm.grant_schema(self._schema, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_SEQUENCES),
            pgm.enable_rls(BenchTenantItem, force=True),
            pgm.create_policy(
                BenchTenantItem,
                name="tenant_isolation",
                using=BenchTenantItem.tenant_id
                == pg.func("current_setting", "app.tenant_id", True, returns=str),
                with_check=BenchTenantItem.tenant_id
                == pg.func("current_setting", "app.tenant_id", True, returns=str),
            ),
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def clear_events(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(BenchEvent).allow_full_table(reason="benchmark reset"))

    async def clear_bookings(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(BenchCharge).allow_full_table(reason="benchmark reset"))
        await self._pool.execute(pg.delete(BenchBooking).allow_full_table(reason="benchmark reset"))

    async def clear_feed_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pg.delete(BenchFeedItem).allow_full_table(reason="benchmark reset")
        )

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._pool is not None
        # BEGIN + INSERT booking + 3x INSERT charge (currval) + COMMIT fused into 1 RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_booking = pipe.add(
                pg.insert(BenchBooking).values(booking, by_name=True).returning(BenchBooking)
            )
            charge_handles = [
                pipe.add(
                    pg.insert(BenchCharge)
                    .values(
                        c,
                        by_name=True,
                        bench_booking_id=pg.currval(BenchBooking.bench_booking_id),
                    )
                    .returning(BenchCharge)
                )
                for c in charges
            ]
        created_booking = h_booking.one()
        return created_booking.bench_booking_id, len(charge_handles)

    async def tx_checkout_prepared(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._pool is not None
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_booking = pipe.add(
                _PREP_BOOKING.bind(
                    ref=booking.reference_code,
                    guest=booking.guest_name,
                    nights=booking.nights,
                    total=booking.total_eur,
                )
            )
            charge_handles = [
                pipe.add(
                    _PREP_CHARGE.bind(
                        desc=c.description,
                        qty=c.quantity,
                        price=c.unit_price,
                    )
                )
                for c in charges
            ]
        created_booking = h_booking.one()
        return created_booking.bench_booking_id, len(charge_handles)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._pool is not None
        return await self._pool.execute(pg.insert_many(BenchEvent, rows, by_name=True))

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._pool is not None
        rows = await self._pool.all(pg.select(BenchEvent).where(BenchEvent.code.in_any(codes)))
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc()))

    async def api_json_events(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc()).limit(limit)
        )

    async def api_json_server(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc()).limit(limit),
            mode=pg.enums.JsonMode.SERVER,
        )

    async def api_json_events_pydantic(self, limit: int) -> bytes:
        assert self._pool is not None
        rows = await self._pool.all(
            pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc()).limit(limit)
        )
        return _TA_EVENTS.dump_json(rows)

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            bookings = await tx.all(
                pg.insert_many(BenchBooking, [b for b, _ in items], by_name=True).returning(
                    BenchBooking
                )
            )
            charges = [
                BenchCharge(
                    bench_booking_id=b_obj.bench_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_obj, (_, chs) in zip(bookings, items, strict=True)
                for c in chs
            ]
            await tx.execute(pg.insert_many(BenchCharge, charges))

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._pool is not None
        res = await self._pool.split_load(
            pg.select(BenchBooking).order_by(BenchBooking.bench_booking_id.asc()),
            relations=(_CHARGES_REL,),
        )
        return [
            (b.reference_code, len(res.for_parent(_CHARGES_REL, b.bench_booking_id)))
            for b in res.parents
        ]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._pool is not None
        stream = await self._pool.copy_to_arrow(
            pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc())
        )
        return pl.DataFrame(stream)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._pool is not None
        return await self._pool.copy_from_arrow(BenchEvent, df)

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(BenchFeedItem, rows, by_name=True))

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._pool is not None
        # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE +
        # MERGE ... RETURNING OLD/NEW + COMMIT all execute in 1 single RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.stage(
                BenchFeedStage, feed, by_name=True, index_on=(BenchFeedStage.sku,), analyze=True
            )
            h_deltas = pipe.add(_MERGE_FEED_STMT)
        return [(str(a), str(sku), old, new) for a, sku, old, new in h_deltas.all()]

    async def clear_tenant_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(
            pg.delete(BenchTenantItem).allow_full_table(reason="benchmark reset")
        )

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(BenchTenantItem, rows, by_name=True))

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._pool is not None
        # BEGIN + set_config(role, tenant) + SELECT (RLS-filtered) + UPDATE + COMMIT in 1 RTT.
        async with (
            self._pool.transaction(
                local_settings={"role": RLS_ROLE, "app.tenant_id": tenant_id}
            ) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h_rows = pipe.add(
                pg.select(BenchTenantItem).order_by(BenchTenantItem.bench_tenant_item_id.asc())
            )
            h_upd = pipe.add(
                pg.update(BenchTenantItem)
                .set(balance=BenchTenantItem.balance + delta)
                .where(BenchTenantItem.code == target_code)
                .returning(BenchTenantItem.balance)
            )
        (new_bal,) = h_upd.one()
        return len(h_rows.all()), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._pool is not None
        return await self._pool.json(_NESTED_BOOKINGS_STMT)

    async def clear_summaries(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(BenchSkuSummary).allow_full_table(reason="bench reset"))

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(BenchSkuSummary, rows, by_name=True))

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._pool is not None
        stmt = pg.select(BenchEvent).order_by(BenchEvent.bench_event_id.asc())
        events_arrow = pa.table(await self._pool.copy_to_arrow(stmt))
        with duckdb.connect() as con:
            events_rel = con.from_arrow(events_arrow)
            curated = con.sql(reverse_etl_duckdb_sql(buckets_per_cat))
            assert events_rel is not None
            async with self._pool.transaction() as tx:
                await tx.stage(BenchSummaryStage, [], analyze=False)
                await tx.copy_from_arrow(BenchSummaryStage, curated)
                async with tx.pipeline(commit=True) as pipe:
                    h_merged = pipe.add(_MERGE_SUMMARY_STMT)
            return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in h_merged.all()]
