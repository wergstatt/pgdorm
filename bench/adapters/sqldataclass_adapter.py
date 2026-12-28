"""SQLDataclass (Pydantic dataclasses + SQLAlchemy Core + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
import sqldataclass
from pydantic import TypeAdapter
from sqlalchemy import BigInteger, DateTime, Index, Numeric, delete, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqldataclass import Field, SQLDataclass

from bench.adapters._common import (
    TA_BOOKINGS_NESTED,
    BookingNestedOut,
    ChargeOut,
    booking_dicts,
    charge_dicts,
    event_dicts,
    feed_item_dicts,
    rls_setup_ddl,
    tenant_item_dicts,
)
from bench.adapters._sa_base import PG_MAX_PARAMS, asyncpg_dsn
from bench.adapters.pg_native_sqldataclass import SdcNativeMixin
from bench.adapters.stay_sqldataclass import SdcBase, SdcStayMixin
from bench.adapters.workflow_sqldataclass import SdcWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput, TenantItemInput


class _SDCEvent(SdcBase, table=True):
    __tablename__ = "door_event"

    door_event_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    category: str
    code: int
    amount: Decimal = Field(sa_type=Numeric(12, 2))
    active: bool
    recorded_at: datetime = Field(sa_type=DateTime(timezone=True))


class _SDCBooking(SdcBase, table=True):
    __tablename__ = "checkout_booking"

    checkout_booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal = Field(sa_type=Numeric(12, 2))


class _SDCCharge(SdcBase, table=True):
    __tablename__ = "checkout_charge"

    checkout_charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    checkout_booking_id: int = Field(
        foreign_key="checkout_booking.checkout_booking_id", index=True, sa_type=BigInteger
    )
    description: str
    quantity: int
    unit_price: Decimal = Field(sa_type=Numeric(12, 2))


class _SDCFeedItem(SdcBase, table=True):
    __tablename__ = "rate_feed"

    rate_feed_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    sku: str = Field(unique=True)
    label: str
    rate: Decimal = Field(sa_type=Numeric(10, 2))
    active: bool


class _SDCTenantItem(SdcBase, table=True):
    __tablename__ = "front_desk_note"
    __table_args__ = (Index("idx_sdc_front_desk_note_tenant_code", "tenant_id", "code"),)

    front_desk_note_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    tenant_id: str
    code: str = Field(unique=True)
    balance: Decimal = Field(sa_type=Numeric(12, 2))


_TA_SDC_EVENTS = TypeAdapter(list[_SDCEvent])


class SqlDataclassAdapter(SdcNativeMixin, SdcWorkflowMixin, SdcStayMixin, OrmAdapter):
    name = "sqldataclass"
    label = "SQLDataclass"
    driver = "asyncpg"
    _feed_item_tbl = _SDCFeedItem.__table__

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._schema = ""

    def version(self) -> str:
        return sqldataclass.__version__

    async def connect(self, dsn: str, schema: str) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            asyncpg_dsn(dsn),
            pool_size=4,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )

    async def setup_schema(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{self._schema}" CASCADE')
            await conn.exec_driver_sql(f'CREATE SCHEMA "{self._schema}"')
            await conn.exec_driver_sql(f'SET search_path TO "{self._schema}"')
            await conn.run_sync(SQLDataclass.metadata.create_all)
            for stmt in rls_setup_ddl(self._schema):
                await conn.exec_driver_sql(stmt)

    async def close(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None

    async def clear_events(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_SDCEvent.__table__))

    async def clear_bookings(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_SDCCharge.__table__))
            await conn.execute(delete(_SDCBooking.__table__))

    async def clear_feed_items(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_SDCFeedItem.__table__))

    async def clear_tenant_items(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_SDCTenantItem.__table__))

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._engine is not None
        tb = _SDCBooking.__table__
        async with self._engine.begin() as conn:
            ids = (
                await conn.scalars(
                    insert(tb).returning(tb.c.checkout_booking_id),
                    booking_dicts(items),
                )
            ).all()
            await conn.execute(insert(_SDCCharge.__table__), charge_dicts(ids, items))

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(insert(_SDCFeedItem.__table__), feed_item_dicts(rows))

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(insert(_SDCTenantItem.__table__), tenant_item_dicts(rows))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._engine is not None
        tb, tc = _SDCBooking.__table__, _SDCCharge.__table__
        async with self._engine.begin() as conn:
            bid = await conn.scalar(
                insert(tb)
                .values(
                    reference_code=booking.reference_code,
                    guest_name=booking.guest_name,
                    nights=booking.nights,
                    total_eur=booking.total_eur,
                )
                .returning(tb.c.checkout_booking_id)
            )
            assert bid is not None
            await conn.execute(
                insert(tc),
                [
                    {
                        "checkout_booking_id": int(bid),
                        "description": c.description,
                        "quantity": c.quantity,
                        "unit_price": c.unit_price,
                    }
                    for c in charges
                ],
            )
        return int(bid), len(charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._engine is not None
        dicts = event_dicts(rows)
        chunk_size = PG_MAX_PARAMS // 5
        async with self._engine.begin() as conn:
            for i in range(0, len(dicts), chunk_size):
                await conn.execute(insert(_SDCEvent.__table__), dicts[i : i + chunk_size])
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._engine is not None
        te = _SDCEvent.__table__
        async with self._engine.connect() as conn:
            rows = [
                _SDCEvent(**dict(r))
                for r in (await conn.execute(select(te).where(te.c.code.in_(codes)))).mappings()
            ]
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._engine is not None
        te = _SDCEvent.__table__
        async with self._engine.connect() as conn:
            return [
                _SDCEvent(**dict(r))
                for r in (await conn.execute(select(te).order_by(te.c.door_event_id))).mappings()
            ]

    async def api_json_events(self, limit: int) -> bytes:
        assert self._engine is not None
        te = _SDCEvent.__table__
        async with self._engine.connect() as conn:
            rows = [
                _SDCEvent(**dict(r))
                for r in (
                    await conn.execute(select(te).order_by(te.c.door_event_id).limit(limit))
                ).mappings()
            ]
        return _TA_SDC_EVENTS.dump_json(rows)

    async def load_bookings_with_charges(self) -> list[tuple[str, int]]:
        assert self._engine is not None
        tb, tc = _SDCBooking.__table__, _SDCCharge.__table__
        async with self._engine.connect() as conn:
            bookings = [
                _SDCBooking(**dict(r))
                for r in (
                    await conn.execute(select(tb).order_by(tb.c.checkout_booking_id))
                ).mappings()
            ]
            bk_ids = [b.checkout_booking_id for b in bookings if b.checkout_booking_id is not None]
            ch_map: dict[int, list[_SDCCharge]] = {}
            for r in (
                await conn.execute(
                    select(tc)
                    .where(tc.c.checkout_booking_id.in_(bk_ids))
                    .order_by(tc.c.checkout_charge_id)
                )
            ).mappings():
                ch = _SDCCharge(**dict(r))
                ch_map.setdefault(ch.checkout_booking_id, []).append(ch)
        return [
            (b.reference_code, len(ch_map.get(int(b.checkout_booking_id or 0), [])))
            for b in bookings
        ]

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._engine is not None
        tf = _SDCFeedItem.__table__
        skus = [r.sku for r in feed]
        deltas: list[MergeDelta] = []
        to_update: list[dict[str, Any]] = []
        to_insert: list[dict[str, Any]] = []

        async with self._engine.begin() as conn:
            existing = {
                str(r["sku"]): _SDCFeedItem(**dict(r))
                for r in (await conn.execute(select(tf).where(tf.c.sku.in_(skus)))).mappings()
            }
            for row in feed:
                if (prev := existing.get(row.sku)) is not None:
                    deltas.append(("UPDATE", row.sku, prev.rate, row.rate))
                    to_update.append(
                        {
                            "b_id": prev.rate_feed_id,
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
                await conn.execute(
                    sa.update(tf)
                    .where(tf.c.rate_feed_id == sa.bindparam("b_id"))
                    .values(
                        label=sa.bindparam("label"),
                        rate=sa.bindparam("rate"),
                        active=sa.bindparam("active"),
                    ),
                    to_update,
                )
            if to_insert:
                await conn.execute(insert(tf), to_insert)

        return deltas

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        tt = _SDCTenantItem.__table__
        async with self._engine.begin() as conn:
            await conn.execute(
                sa.select(
                    sa.func.set_config("role", RLS_ROLE, True),
                    sa.func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = [
                _SDCTenantItem(**dict(r))
                for r in (
                    await conn.execute(select(tt).order_by(tt.c.front_desk_note_id))
                ).mappings()
            ]
            new_bal = await conn.scalar(
                sa.update(tt)
                .where(tt.c.code == target_code)
                .values(balance=tt.c.balance + delta)
                .returning(tt.c.balance)
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._engine is not None
        tb, tc = _SDCBooking.__table__, _SDCCharge.__table__
        async with self._engine.connect() as conn:
            bookings = [
                _SDCBooking(**dict(r))
                for r in (
                    await conn.execute(select(tb).order_by(tb.c.checkout_booking_id))
                ).mappings()
            ]
            bk_ids = [b.checkout_booking_id for b in bookings if b.checkout_booking_id is not None]
            ch_map: dict[int, list[_SDCCharge]] = {}
            for r in (
                await conn.execute(
                    select(tc)
                    .where(tc.c.checkout_booking_id.in_(bk_ids))
                    .order_by(tc.c.checkout_charge_id)
                )
            ).mappings():
                ch = _SDCCharge(**dict(r))
                ch_map.setdefault(ch.checkout_booking_id, []).append(ch)
        payload = [
            BookingNestedOut(
                checkout_booking_id=int(b.checkout_booking_id or 0),
                reference_code=b.reference_code,
                guest_name=b.guest_name,
                nights=b.nights,
                total_eur=b.total_eur,
                charges=[
                    ChargeOut.model_validate(c)
                    for c in ch_map.get(int(b.checkout_booking_id or 0), [])
                ],
            )
            for b in bookings
        ]
        return TA_BOOKINGS_NESTED.dump_json(payload)
