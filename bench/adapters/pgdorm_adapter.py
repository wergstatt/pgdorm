"""pgdorm (Rust PG v3 binary wire + PyO3 __slots__) benchmark adapter."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import TypeAdapter

import pgdorm as pgd
import pgdorm.migrate as pgdm
from bench.adapters.pg_native_pgdorm import PG_NATIVE_TABLES, PgdormNativeMixin
from bench.adapters.stay_pgdorm import STAY_TABLES, PgdormStayMixin
from bench.adapters.workflow_pgdorm import PgdormWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    TenantItemInput,
)
from pgdorm import Col


class DoorEvent(pgd.Table, schema="bench_pgdorm"):
    door_event_id: Col[int] = pgd.pk()
    category: Col[str]
    code: Col[pgd.Int4]
    amount: Col[Annotated[Decimal, pgd.Numeric(12, 2)]] = pgd.col()
    active: Col[bool]
    recorded_at: Col[datetime]


class CheckoutBooking(pgd.Table, schema="bench_pgdorm"):
    checkout_booking_id: Col[int] = pgd.pk()
    reference_code: Col[str]
    guest_name: Col[str]
    nights: Col[pgd.Int4]
    total_eur: Col[Annotated[Decimal, pgd.Numeric(12, 2)]] = pgd.col()


class CheckoutCharge(pgd.Table, schema="bench_pgdorm"):
    checkout_charge_id: Col[int] = pgd.pk()
    checkout_booking_id: Col[int] = pgd.fk(CheckoutBooking, on_delete=pgd.enums.OnDelete.CASCADE)
    description: Col[str]
    quantity: Col[pgd.Int4]
    unit_price: Col[Annotated[Decimal, pgd.Numeric(12, 2)]] = pgd.col()


class RateFeed(pgd.Table, schema="bench_pgdorm"):
    rate_feed_id: Col[int] = pgd.pk()
    sku: Col[str] = pgd.col(unique=True)
    label: Col[str]
    rate: Col[Annotated[Decimal, pgd.Numeric(10, 2)]] = pgd.col()
    active: Col[bool]


class StageRateFeed(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    sku: Col[str]
    label: Col[str]
    rate: Col[Annotated[Decimal, pgd.Numeric(10, 2)]] = pgd.col()
    active: Col[bool]


class FrontDeskNote(pgd.Table, schema="bench_pgdorm"):
    front_desk_note_id: Col[int] = pgd.pk()
    tenant_id: Col[str]
    code: Col[str] = pgd.col(unique=True)
    balance: Col[Annotated[Decimal, pgd.Numeric(12, 2)]] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (pgd.Index(cls.tenant_id, cls.code),)


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingWithCharges:
    checkout_booking_id: int
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal
    charges: list[CheckoutCharge]


BENCH_ERD_TABLES: tuple[type[pgd.Table], ...] = (
    *STAY_TABLES,
    DoorEvent,
    CheckoutBooking,
    CheckoutCharge,
    RateFeed,
    FrontDeskNote,
)


_PREP_BOOKING = pgd.prepare(
    lambda ref, guest, nights, total: (
        pgd.insert(CheckoutBooking)
        .values(
            CheckoutBooking(reference_code=ref, guest_name=guest, nights=nights, total_eur=total)
        )
        .returning(CheckoutBooking)
    )
)
_PREP_CHARGE = pgd.prepare(
    lambda desc, qty, price: (
        pgd.insert(CheckoutCharge)
        .values(
            CheckoutCharge(
                checkout_booking_id=pgd.currval(CheckoutBooking.checkout_booking_id),
                description=desc,
                quantity=qty,
                unit_price=price,
            )
        )
        .returning(CheckoutCharge)
    )
)
_BOOKINGS_WITH_CHARGES_STMT = (
    pgd.select(CheckoutBooking)
    .include(
        CheckoutCharge,
        alias="charges",
        order_by=(CheckoutCharge.checkout_charge_id.asc(),),
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)
_CHARGES_JSON = pgd.coalesce(
    pgd.jsonb_agg(
        pgd.json_object(
            checkout_charge_id=CheckoutCharge.checkout_charge_id,
            description=CheckoutCharge.description,
            quantity=CheckoutCharge.quantity,
            unit_price=CheckoutCharge.unit_price,
        ),
        order_by=[CheckoutCharge.checkout_charge_id.asc()],
    ),
    pgd.lit("[]", pg_type="jsonb"),
).alias("charges")
_CHARGES_JSON_LATERAL = pgd.lateral(
    pgd.select(CheckoutCharge)
    .columns(_CHARGES_JSON)
    .where(CheckoutCharge.checkout_booking_id == CheckoutBooking.checkout_booking_id),
    alias="c_agg",
)
_NESTED_JSON_BOOKINGS_STMT = (
    pgd.select(CheckoutBooking)
    .join_lateral(_CHARGES_JSON_LATERAL, kind=pgd.enums.LateralJoinKind.LEFT)
    .columns(
        CheckoutBooking.checkout_booking_id,
        CheckoutBooking.reference_code,
        CheckoutBooking.guest_name,
        CheckoutBooking.nights,
        CheckoutBooking.total_eur,
        _CHARGES_JSON_LATERAL[_CHARGES_JSON],
    )
    .order_by(CheckoutBooking.checkout_booking_id.asc())
)
_TA_EVENTS = TypeAdapter(list[DoorEvent])
_MERGE_FEED_STMT = (
    pgd.merge(RateFeed)
    .using(StageRateFeed)
    .on(RateFeed.sku)
    .when_matched_update(by_name=True)
    .when_not_matched_insert(by_name=True)
    .returning(
        pgd.merge_action(),
        RateFeed.sku,
        pgd.old(RateFeed.rate),
        pgd.new(RateFeed.rate),
    )
)


class PgdormAdapter(PgdormNativeMixin, PgdormWorkflowMixin, PgdormStayMixin, OrmAdapter):
    name = "pgdorm"
    label = "pgdorm"
    driver = "pgdorm-wire (Rust)"

    def __init__(self) -> None:
        self._pool: pgd.Pool | None = None
        self._schema = ""

    def version(self) -> str:
        return pgd.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._pool = await pgd.Pool.connect(dsn, max_size=4, search_path=schema)

    async def setup_schema(self) -> None:
        assert self._pool is not None
        await self._pool.drop_schema(self._schema, cascade=True)
        await self._pool.create_schema(self._schema)
        await self._pool.create_all(DoorEvent, CheckoutBooking, CheckoutCharge, RateFeed)
        await self._pool.create_all(FrontDeskNote, *STAY_TABLES, *PG_NATIVE_TABLES)
        pred = FrontDeskNote.tenant_id == pgd.func(
            "current_setting", "app.tenant_id", True, returns=str
        )
        pol = pgdm.CreatePolicy(
            table=FrontDeskNote,
            name="tenant_isolation",
            using=pred,
            with_check=pred,
        )
        await pgdm.apply_ddl(
            self._pool,
            pgdm.EnableRls(table=FrontDeskNote, force=True),
            pol,
            schema=self._schema,
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    async def clear_events(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(DoorEvent).allow_full_table(reason="benchmark reset"))

    async def clear_bookings(self) -> None:
        assert self._pool is not None
        for tbl in (CheckoutCharge, CheckoutBooking):
            await self._pool.execute(pgd.delete(tbl).allow_full_table(reason="benchmark reset"))

    async def clear_feed_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(RateFeed).allow_full_table(reason="benchmark reset"))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._pool is not None
        # BEGIN + INSERT booking + 3x INSERT charge (currval) + COMMIT fused into 1 RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            h_booking = pipe.add(
                pgd.insert(CheckoutBooking).values(booking, by_name=True).returning(CheckoutBooking)
            )
            bid_val = pgd.currval(CheckoutBooking.checkout_booking_id)
            charge_handles = [
                pipe.add(
                    pgd.insert(CheckoutCharge)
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
        return await self._pool.execute(pgd.insert_many(DoorEvent, rows, by_name=True))

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._pool is not None
        rows = await self._pool.all(pgd.select(DoorEvent).where(DoorEvent.code.in_any(codes)))
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._pool is not None
        return await self._pool.all(pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()))

    async def api_json_events(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
        )

    async def api_json_server(self, limit: int) -> bytes:
        assert self._pool is not None
        return await self._pool.json(
            pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit),
            mode=pgd.enums.JsonMode.SERVER,
        )

    async def api_json_events_pydantic(self, limit: int) -> bytes:
        assert self._pool is not None
        rows = await self._pool.all(
            pgd.select(DoorEvent).order_by(DoorEvent.door_event_id.asc()).limit(limit)
        )
        return _TA_EVENTS.dump_json(rows)

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            bookings = await tx.all(
                pgd.insert_many(CheckoutBooking, [b for b, _ in items], by_name=True).returning(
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
            await tx.execute(pgd.insert_many(CheckoutCharge, charges))

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._pool is not None
        rows = await self._pool.all(_BOOKINGS_WITH_CHARGES_STMT.into(_BookingWithCharges))
        return [(b.reference_code, len(b.charges)) for b in rows]

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.insert_many(RateFeed, rows, by_name=True))

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._pool is not None
        # BEGIN + CREATE TEMP TABLE (ON COMMIT DROP) + UNNEST + INDEX + ANALYZE +
        # MERGE ... RETURNING OLD/NEW + COMMIT all execute in 1 single RTT.
        async with self._pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.stage(
                StageRateFeed,
                feed,
                pgd.StageOptions(by_name=True, index_on=(StageRateFeed.sku,), analyze=True),
            )
            h_deltas = pipe.add(_MERGE_FEED_STMT)
        return [(str(a), str(sku), old, new) for a, sku, old, new in h_deltas.all()]

    async def clear_tenant_items(self) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.delete(FrontDeskNote).allow_full_table(reason="bench reset"))

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._pool is not None
        await self._pool.execute(pgd.insert_many(FrontDeskNote, rows, by_name=True))

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._pool is not None
        # BEGIN + set_config(role, tenant) + SELECT (RLS-filtered) + UPDATE + COMMIT in 1 RTT.
        async with (
            self._pool.transaction(
                pgd.TxOptions(local_settings={"app.tenant_id": tenant_id}),
                role=pgd.Role(RLS_ROLE),
            ) as tx,
            tx.pipeline(commit=True) as pipe,
        ):
            h_rows = pipe.add(
                pgd.select(FrontDeskNote).order_by(FrontDeskNote.front_desk_note_id.asc())
            )
            h_upd = pipe.add(
                pgd.update(FrontDeskNote)
                .set(balance=FrontDeskNote.balance + delta)
                .where(FrontDeskNote.code == target_code)
                .returning(FrontDeskNote.balance)
            )
        (new_bal,) = h_upd.one()
        return len(h_rows.all()), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._pool is not None
        return await self._pool.json(_NESTED_JSON_BOOKINGS_STMT)
