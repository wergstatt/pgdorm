"""Iceaxe (PostgreSQL-only, Pydantic + asyncpg + Cython hydration) benchmark adapter."""

import importlib.metadata
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

import asyncpg
from iceaxe import (
    DBConnection,
    Field,
    IndexConstraint,
    PostgresDateTime,
    TableBase,
    UniqueConstraint,
    delete,
    select,
)
from iceaxe.postgres import PostgresForeignKey
from iceaxe.sql_types import ColumnType
from pydantic import BaseModel, TypeAdapter

from bench.adapters._common import rls_setup_ddl
from bench.adapters.pg_native_iceaxe import PG_NATIVE_SCHEMA_DDL, IxNativeMixin
from bench.adapters.stay_iceaxe import STAY_SCHEMA_DDL, IxStayMixin
from bench.adapters.workflow_iceaxe import IxWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import (
    BookingInput,
    ChargeInput,
    EventInput,
    FeedItemInput,
    TenantItemInput,
)


class _IxEvent(TableBase, autodetect=False):
    table_name = "door_event"

    door_event_id: int | None = Field(default=None, primary_key=True)
    category: str
    code: int
    amount: Decimal = Field(explicit_type=ColumnType.NUMERIC)
    active: bool
    recorded_at: datetime = Field(postgres_config=PostgresDateTime(timezone=True))


class _IxBooking(TableBase, autodetect=False):
    table_name = "checkout_booking"

    checkout_booking_id: int | None = Field(default=None, primary_key=True)
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal = Field(explicit_type=ColumnType.NUMERIC)


class _IxCharge(TableBase, autodetect=False):
    table_name = "checkout_charge"

    checkout_charge_id: int | None = Field(default=None, primary_key=True)
    checkout_booking_id: int = Field(
        foreign_key="checkout_booking.checkout_booking_id",
        index=True,
        postgres_config=PostgresForeignKey(on_delete="CASCADE"),
    )
    description: str
    quantity: int
    unit_price: Decimal = Field(explicit_type=ColumnType.NUMERIC)


class _IxFeedItem(TableBase, autodetect=False):
    table_name = "rate_feed"

    rate_feed_id: int | None = Field(default=None, primary_key=True)
    sku: str = Field(unique=True)
    label: str
    rate: Decimal = Field(explicit_type=ColumnType.NUMERIC)
    active: bool


class _IxTenantItem(TableBase, autodetect=False):
    table_name = "front_desk_note"
    table_args: ClassVar[list[UniqueConstraint | IndexConstraint]] = [
        IndexConstraint(columns=["tenant_id", "code"])
    ]

    front_desk_note_id: int | None = Field(default=None, primary_key=True)
    tenant_id: str
    code: str = Field(unique=True)
    balance: Decimal = Field(explicit_type=ColumnType.NUMERIC)


class _IxBookingNested(BaseModel):
    checkout_booking_id: int
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal
    charges: list[_IxCharge]


_TA_IX_EVENTS = TypeAdapter(list[_IxEvent])
_TA_IX_BOOKINGS_NESTED = TypeAdapter(list[_IxBookingNested])

_CORE_SCHEMA_DDL: tuple[str, ...] = (
    "CREATE TABLE door_event (door_event_id BIGSERIAL PRIMARY KEY, category TEXT NOT NULL, "
    "code INTEGER NOT NULL, amount NUMERIC(12, 2) NOT NULL, active BOOLEAN NOT NULL, "
    "recorded_at TIMESTAMPTZ NOT NULL)",
    "CREATE TABLE checkout_booking (checkout_booking_id BIGSERIAL PRIMARY KEY, "
    "reference_code TEXT NOT NULL, guest_name TEXT NOT NULL, nights INTEGER NOT NULL, "
    "total_eur NUMERIC(12, 2) NOT NULL)",
    "CREATE TABLE checkout_charge (checkout_charge_id BIGSERIAL PRIMARY KEY, "
    "checkout_booking_id BIGINT NOT NULL REFERENCES checkout_booking(checkout_booking_id) "
    "ON DELETE CASCADE, description TEXT NOT NULL, quantity INTEGER NOT NULL, "
    "unit_price NUMERIC(12, 2) NOT NULL)",
    "CREATE INDEX idx_checkout_charge_booking_id ON checkout_charge (checkout_booking_id)",
    "CREATE TABLE rate_feed (rate_feed_id BIGSERIAL PRIMARY KEY, sku TEXT NOT NULL UNIQUE, "
    "label TEXT NOT NULL, rate NUMERIC(10, 2) NOT NULL, active BOOLEAN NOT NULL)",
    "CREATE TABLE front_desk_note (front_desk_note_id BIGSERIAL PRIMARY KEY, "
    "tenant_id TEXT NOT NULL, code TEXT NOT NULL UNIQUE, balance NUMERIC(12, 2) NOT NULL)",
    "CREATE INDEX idx_front_desk_note_tenant_code ON front_desk_note (tenant_id, code)",
)

_SCHEMA_DDL: tuple[str, ...] = (*_CORE_SCHEMA_DDL, *STAY_SCHEMA_DDL, *PG_NATIVE_SCHEMA_DDL)


class IceaxeAdapter(IxNativeMixin, IxWorkflowMixin, IxStayMixin, OrmAdapter):
    name = "iceaxe"
    label = "Iceaxe"
    driver = "asyncpg + Cython"
    _feed_item_cls = _IxFeedItem

    def __init__(self) -> None:
        self._conn: DBConnection | None = None
        self._schema = ""

    def version(self) -> str:
        return importlib.metadata.version("iceaxe")

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        raw = await asyncpg.connect(dsn, server_settings={"search_path": schema})
        self._conn = DBConnection(raw)

    async def setup_schema(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.conn.execute(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            await self._conn.conn.execute(f'CREATE SCHEMA "{self._schema}"')
            await self._conn.conn.execute(f'SET search_path TO "{self._schema}"')
            for ddl in _SCHEMA_DDL:
                await self._conn.conn.execute(ddl)
            for stmt in rls_setup_ddl(self._schema):
                await self._conn.conn.execute(stmt)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def clear_events(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(_IxEvent))

    async def clear_bookings(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(_IxCharge))
            await self._conn.exec(delete(_IxBooking))

    async def clear_feed_items(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(_IxFeedItem))

    async def clear_tenant_items(self) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.exec(delete(_IxTenantItem))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._conn is not None
        async with self._conn.transaction():
            bk = _IxBooking(
                reference_code=booking.reference_code,
                guest_name=booking.guest_name,
                nights=booking.nights,
                total_eur=booking.total_eur,
            )
            await self._conn.insert([bk])
            assert bk.checkout_booking_id is not None
            await self._conn.insert(
                [
                    _IxCharge(
                        checkout_booking_id=bk.checkout_booking_id,
                        description=c.description,
                        quantity=c.quantity,
                        unit_price=c.unit_price,
                    )
                    for c in charges
                ]
            )
        return int(bk.checkout_booking_id), len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._conn is not None
        objs = [
            _IxEvent(
                category=r.category,
                code=r.code,
                amount=r.amount,
                active=r.active,
                recorded_at=r.recorded_at,
            )
            for r in rows
        ]
        await self._conn.insert(objs)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._conn is not None
        rows = await self._conn.exec(select(_IxEvent).where(_IxEvent.code.in_(codes)))
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._conn is not None
        return await self._conn.exec(select(_IxEvent).order_by(_IxEvent.door_event_id))

    async def api_json_events(self, limit: int) -> bytes:
        assert self._conn is not None
        rows = await self._conn.exec(select(_IxEvent).order_by(_IxEvent.door_event_id).limit(limit))
        return _TA_IX_EVENTS.dump_json(rows)

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._conn is not None
        async with self._conn.transaction():
            bk_objs = [
                _IxBooking(
                    reference_code=b.reference_code,
                    guest_name=b.guest_name,
                    nights=b.nights,
                    total_eur=b.total_eur,
                )
                for b, _ in items
            ]
            await self._conn.insert(bk_objs)
            ch_objs = [
                _IxCharge(
                    checkout_booking_id=int(bk.checkout_booking_id or 0),
                    description=c.description,
                    quantity=c.quantity,
                    unit_price=c.unit_price,
                )
                for bk, (_, charges) in zip(bk_objs, items, strict=True)
                for c in charges
            ]
            await self._conn.insert(ch_objs)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._conn is not None
        bookings = await self._conn.exec(
            select(_IxBooking).order_by(_IxBooking.checkout_booking_id)
        )
        if not bookings:
            return []
        bk_ids = [int(b.checkout_booking_id or 0) for b in bookings]
        charges = await self._conn.exec(
            select(_IxCharge)
            .where(_IxCharge.checkout_booking_id.in_(bk_ids))
            .order_by(_IxCharge.checkout_charge_id)
        )
        counts: dict[int, int] = {}
        for ch in charges:
            counts[ch.checkout_booking_id] = counts.get(ch.checkout_booking_id, 0) + 1
        return [
            (b.reference_code, counts.get(int(b.checkout_booking_id or 0), 0)) for b in bookings
        ]

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._conn is not None
        await self._conn.insert(
            [_IxFeedItem(sku=r.sku, label=r.label, rate=r.rate, active=r.active) for r in rows]
        )

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._conn is not None
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[_IxFeedItem] = []
        to_insert: list[_IxFeedItem] = []

        async with self._conn.transaction():
            existing = {
                item.sku: item
                for item in await self._conn.exec(
                    select(_IxFeedItem).where(_IxFeedItem.sku.in_(skus))
                )
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                    prev.label = row.label
                    prev.rate = row.rate
                    prev.active = row.active
                    to_update.append(prev)
                else:
                    deltas.append(("INSERT", row.sku, None, row.rate))
                    to_insert.append(
                        _IxFeedItem(sku=row.sku, label=row.label, rate=row.rate, active=row.active)
                    )
            if to_update:
                await self._conn.update(to_update)
            if to_insert:
                await self._conn.insert(to_insert)

        return deltas

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._conn is not None
        await self._conn.insert(
            [_IxTenantItem(tenant_id=r.tenant_id, code=r.code, balance=r.balance) for r in rows]
        )

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._conn is not None
        async with self._conn.transaction():
            await self._conn.conn.execute(
                "SELECT set_config('role', $1, true), set_config('app.tenant_id', $2, true)",
                RLS_ROLE,
                tenant_id,
            )
            rows = await self._conn.exec(
                select(_IxTenantItem).order_by(_IxTenantItem.front_desk_note_id)
            )
            target = next(r for r in rows if r.code == target_code)
            target.balance = target.balance + delta
            await self._conn.update([target])
        return len(rows), Decimal(target.balance)

    async def nested_json_bookings(self) -> bytes:
        assert self._conn is not None
        bookings = await self._conn.exec(
            select(_IxBooking).order_by(_IxBooking.checkout_booking_id)
        )
        if not bookings:
            return b"[]"
        bk_ids = [int(b.checkout_booking_id or 0) for b in bookings]
        charges = await self._conn.exec(
            select(_IxCharge)
            .where(_IxCharge.checkout_booking_id.in_(bk_ids))
            .order_by(_IxCharge.checkout_charge_id)
        )
        by_bk: dict[int, list[_IxCharge]] = {}
        for ch in charges:
            by_bk.setdefault(ch.checkout_booking_id, []).append(ch)
        wrapped = [
            _IxBookingNested(
                checkout_booking_id=int(b.checkout_booking_id or 0),
                reference_code=b.reference_code,
                guest_name=b.guest_name,
                nights=b.nights,
                total_eur=b.total_eur,
                charges=by_bk.get(int(b.checkout_booking_id or 0), []),
            )
            for b in bookings
        ]
        return _TA_IX_BOOKINGS_NESTED.dump_json(wrapped)
