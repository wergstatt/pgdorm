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


class DoorEvent(pg.Table, schema="bench_pgdorm"):
    door_event_id: Col[int] = pg.pk(default=pg.identity())
    category: Col[str]
    code: Col[pg.Int4]
    amount: Col[Decimal] = pg.col(precision=12, scale=2)
    active: Col[bool]
    recorded_at: Col[datetime]


class CheckoutBooking(pg.Table, schema="bench_pgdorm"):
    checkout_booking_id: Col[int] = pg.pk(default=pg.identity())
    reference_code: Col[str]
    guest_name: Col[str]
    nights: Col[pg.Int4]
    total_eur: Col[Decimal] = pg.col(precision=12, scale=2)


class CheckoutCharge(pg.Table, schema="bench_pgdorm"):
    checkout_charge_id: Col[int] = pg.pk(default=pg.identity())
    checkout_booking_id: Col[int] = pg.fk(CheckoutBooking, on_delete=pg.enums.OnDelete.CASCADE)
    description: Col[str]
    quantity: Col[pg.Int4]
    unit_price: Col[Decimal] = pg.col(precision=12, scale=2)


class RateFeed(pg.Table, schema="bench_pgdorm"):
    rate_feed_id: Col[int] = pg.pk(default=pg.identity())
    sku: Col[str] = pg.col(unique=True)
    label: Col[str]
    rate: Col[Decimal] = pg.col(precision=10, scale=2)
    active: Col[bool]


class StageRateFeed(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    sku: Col[str]
    label: Col[str]
    rate: Col[Decimal] = pg.col(precision=10, scale=2)
    active: Col[bool]


class FrontDeskNote(pg.Table, schema="bench_pgdorm"):
    front_desk_note_id: Col[int] = pg.pk(default=pg.identity())
    tenant_id: Col[str]
    code: Col[str] = pg.col(unique=True)
    balance: Col[Decimal] = pg.col(precision=12, scale=2)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Index(cls.tenant_id, cls.code),)


class RevenueSummary(pg.Table, schema="bench_pgdorm"):
    revenue_summary_id: Col[int] = pg.pk(default=pg.identity())
    bucket_key: Col[str] = pg.col(unique=True)
    event_count: Col[pg.Int4]
    total_amount: Col[Decimal] = pg.col(precision=14, scale=2)
    avg_amount: Col[Decimal] = pg.col(precision=12, scale=2)


class StageRevenueSummary(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    bucket_key: Col[str]
    event_count: Col[pg.Int4]
    total_amount: Col[Decimal] = pg.col(precision=14, scale=2)
    avg_amount: Col[Decimal] = pg.col(precision=12, scale=2)


BENCH_ERD_TABLES: tuple[type[pg.Table], ...] = (
    *STAY_TABLES,
    DoorEvent,
    CheckoutBooking,
    CheckoutCharge,
    RateFeed,
    FrontDeskNote,
    RevenueSummary,
)


_PREP_BOOKING = pg.prepare(
    lambda ref, guest, nights, total: (
        pg.insert(CheckoutBooking)
        .values(
            CheckoutBooking(reference_code=ref, guest_name=guest, nights=nights, total_eur=total)
        )
        .returning(CheckoutBooking)
    )
)
_PREP_CHARGE = pg.prepare(
    lambda desc, qty, price: (
        pg.insert(CheckoutCharge)
        .values(
            CheckoutCharge(
                checkout_booking_id=pg.currval(CheckoutBooking.checkout_booking_id),
                description=desc,
                quantity=qty,
                unit_price=price,
            )
        )
        .returning(CheckoutCharge)
    )
)
_NESTED_PARENTS_STMT = (
    pg.select(CheckoutBooking)
    .columns(
        CheckoutBooking.checkout_booking_id,
        CheckoutBooking.reference_code,
        CheckoutBooking.guest_name,
        CheckoutBooking.nights,
        CheckoutBooking.total_eur,
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)
_NESTED_CHILDREN_STMT = (
    pg.select(CheckoutCharge)
    .columns(
        CheckoutCharge.checkout_charge_id,
        CheckoutCharge.checkout_booking_id,
        CheckoutCharge.description,
        CheckoutCharge.quantity,
        CheckoutCharge.unit_price,
    )
    .order_by(CheckoutCharge.checkout_charge_id.asc())
)

_NESTED_BOOKINGS_STMT = pg.lateral_json(
    CheckoutBooking,
    CheckoutCharge,
    on=(CheckoutBooking.checkout_booking_id, CheckoutCharge.checkout_booking_id),
    fields=[
        CheckoutCharge.checkout_charge_id,
        CheckoutCharge.description,
        CheckoutCharge.quantity,
        CheckoutCharge.unit_price,
    ],
    alias="charges",
    parent_cols=(
        CheckoutBooking.checkout_booking_id,
        CheckoutBooking.reference_code,
        CheckoutBooking.guest_name,
        CheckoutBooking.nights,
        CheckoutBooking.total_eur,
    ),
    child_order_by=(CheckoutCharge.checkout_charge_id.asc(),),
).order_by(CheckoutBooking.checkout_booking_id.asc())
_MERGE_SUMMARY_STMT = (
    pg.merge(RevenueSummary)
    .using(StageRevenueSummary)
    .on(RevenueSummary.bucket_key)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        RevenueSummary.bucket_key,
        RevenueSummary.event_count,
        RevenueSummary.total_amount,
    )
)

_TA_EVENTS = TypeAdapter(list[DoorEvent])
_CHARGES_REL = pg.SplitRelation(
    name="charges",
    child_table=CheckoutCharge,
    child_fk=CheckoutCharge.checkout_booking_id,
    parent_key=CheckoutBooking.checkout_booking_id,
    order_by=(CheckoutCharge.checkout_charge_id.asc(),),
)
_MERGE_FEED_STMT = (
    pg.merge(RateFeed)
    .using(StageRateFeed)
    .on(RateFeed.sku)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        pg.merge_action(),
        RateFeed.sku,
        pg.old(RateFeed.rate),
        pg.new(RateFeed.rate),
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
        await self._pool.create_all(DoorEvent, CheckoutBooking, CheckoutCharge, RateFeed)
        await self._pool.create_all(FrontDeskNote, RevenueSummary, *STAY_TABLES)
        gs, tbl = pgm.enums.GrantScope, FrontDeskNote.__pg_table__
        pred = "tenant_id = current_setting('app.tenant_id', true)"
        grants = [
            pgm.GrantSchema(schema=self._schema, role=RLS_ROLE, scope=s)
            for s in (gs.SCHEMA_USAGE, gs.ALL_TABLES, gs.ALL_SEQUENCES)
        ]
        pol = pgm.CreatePolicy(
            table=tbl, name="tenant_isolation", using_sql=pred, with_check_sql=pred
        )
        await pgm.apply_ddl(self._pool, *grants, pgm.EnableRls(table=tbl, force=True), pol)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def clear_events(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(DoorEvent).allow_full_table(reason="benchmark reset"))

    async def clear_bookings(self) -> None:
        assert self._pool is not None
        for tbl in (CheckoutCharge, CheckoutBooking):
            await self._pool.execute(pg.delete(tbl).allow_full_table(reason="benchmark reset"))

    async def clear_feed_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(RateFeed).allow_full_table(reason="benchmark reset"))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._pool is not None
        # BEGIN + INSERT booking + 3x INSERT charge (currval) + COMMIT fused into 1 RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_booking = pipe.add(
                pg.insert(CheckoutBooking).values(booking, by_name=True).returning(CheckoutBooking)
            )
            bid_val = pg.currval(CheckoutBooking.checkout_booking_id)
            charge_handles = [
                pipe.add(
                    pg.insert(CheckoutCharge)
                    .values(c, by_name=True, checkout_booking_id=bid_val)
                    .returning(CheckoutCharge)
                )
                for c in charges
            ]
        return h_booking.one().checkout_booking_id, len(charge_handles)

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
                pipe.add(_PREP_CHARGE.bind(desc=c.description, qty=c.quantity, price=c.unit_price))
                for c in charges
            ]
        created_booking = h_booking.one()
        return created_booking.checkout_booking_id, len(charge_handles)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._pool is not None
        return await self._pool.execute(pg.insert_many(DoorEvent, rows, by_name=True))

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._pool is not None
        rows = await self._pool.all(pg.select(DoorEvent).where(DoorEvent.code.in_any(codes)))
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()))

    async def api_json_events(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
        )

    async def api_json_server(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit),
            mode=pg.enums.JsonMode.SERVER,
        )

    async def api_json_events_pydantic(self, limit: int) -> bytes:
        assert self._pool is not None
        rows = await self._pool.all(
            pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
        )
        return _TA_EVENTS.dump_json(rows)

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            bookings = await tx.all(
                pg.insert_many(CheckoutBooking, [b for b, _ in items], by_name=True).returning(
                    CheckoutBooking
                )
            )
            charges = [
                CheckoutCharge(
                    checkout_booking_id=b_obj.checkout_booking_id,
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for b_obj, (_, chs) in zip(bookings, items, strict=True)
                for c in chs
            ]
            await tx.execute(pg.insert_many(CheckoutCharge, charges))

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._pool is not None
        res = await self._pool.split_load(
            pg.select(CheckoutBooking).order_by(CheckoutBooking.checkout_booking_id.asc()),
            relations=(_CHARGES_REL,),
        )
        return [
            (b.reference_code, len(res.for_parent(_CHARGES_REL, b.checkout_booking_id)))
            for b in res.parents
        ]

    async def export_events_to_polars(self) -> pl.DataFrame:
        assert self._pool is not None
        stream = await self._pool.copy_to_arrow(
            pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc())
        )
        return pl.DataFrame(stream)

    async def ingest_events_from_polars(self, df: pl.DataFrame) -> int:
        assert self._pool is not None
        return await self._pool.copy_from_arrow(DoorEvent, df)

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(RateFeed, rows, by_name=True))

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._pool is not None
        # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE +
        # MERGE ... RETURNING OLD/NEW + COMMIT all execute in 1 single RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.stage(
                StageRateFeed, feed, by_name=True, index_on=(StageRateFeed.sku,), analyze=True
            )
            h_deltas = pipe.add(_MERGE_FEED_STMT)
        return [(str(a), str(sku), old, new) for a, sku, old, new in h_deltas.all()]

    async def clear_tenant_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(FrontDeskNote).allow_full_table(reason="bench reset"))

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(FrontDeskNote, rows, by_name=True))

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
                pg.select(FrontDeskNote).order_by(FrontDeskNote.front_desk_note_id.asc())
            )
            h_upd = pipe.add(
                pg.update(FrontDeskNote)
                .set(balance=FrontDeskNote.balance + delta)
                .where(FrontDeskNote.code == target_code)
                .returning(FrontDeskNote.balance)
            )
        (new_bal,) = h_upd.one()
        return len(h_rows.all()), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._pool is not None
        return await self._pool.nested_json(
            _NESTED_PARENTS_STMT,
            _NESTED_CHILDREN_STMT,
            on=(CheckoutBooking.checkout_booking_id, CheckoutCharge.checkout_booking_id),
            alias="charges",
        )

    async def clear_summaries(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.delete(RevenueSummary).allow_full_table(reason="bench reset"))

    async def seed_summaries(self, rows: list[SummaryInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pg.insert_many(RevenueSummary, rows, by_name=True))

    async def reverse_etl_duckdb(self, buckets_per_cat: int) -> list[SummaryRow]:
        assert self._pool is not None
        stmt = pg.select(DoorEvent).order_by(DoorEvent.door_event_id.asc())
        events_arrow = pa.table(await self._pool.copy_to_arrow(stmt))
        with duckdb.connect() as con:
            events_rel = con.from_arrow(events_arrow)
            curated = con.sql(reverse_etl_duckdb_sql(buckets_per_cat))
            assert events_rel is not None
            async with self._pool.transaction() as tx:
                await tx.stage(StageRevenueSummary, [], analyze=False)
                await tx.copy_from_arrow(StageRevenueSummary, curated)
                async with tx.pipeline(commit=True) as pipe:
                    h_merged = pipe.add(_MERGE_SUMMARY_STMT)
            return [(str(k), int(cnt), Decimal(tot)) for k, cnt, tot in h_merged.all()]
