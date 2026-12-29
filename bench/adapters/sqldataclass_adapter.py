"""SQLDataclass (Pydantic dataclasses + SQLAlchemy Core + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
import sqldataclass
from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    DateTime,
    Index,
    Integer,
    Numeric,
    Text,
    any_,
    bindparam,
    cast,
    delete,
    func,
    insert,
    literal,
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqldataclass import Field, SQLDataclass

from bench.adapters._common import (
    booking_dicts,
    charge_dicts,
    feed_item_dicts,
    rls_setup_ddl,
    tenant_item_dicts,
)
from bench.adapters._sa_base import asyncpg_dsn
from bench.adapters.load_sa import SaCoreLoadMixin
from bench.adapters.pg_native_sqldataclass import SdcNativeMixin
from bench.adapters.stay_sqldataclass import (
    SdcBase,
    SdcBooking,
    SdcCharge,
    SdcDormitory,
    SdcGuest,
    SdcPayment,
    SdcRegion,
    SdcRoom,
    SdcRoomAssignment,
    SdcStayMixin,
    autocommit_conn,
    load_sdc_rows,
)
from bench.adapters.workflow_sqldataclass import SdcWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta, OrmAdapter
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput, TenantItemInput


class _SDCEvent(SdcBase, table=True):
    __tablename__ = "door_event"
    __table_args__ = (
        Index("idx_sdc_door_event_keyset", sa.desc("recorded_at"), sa.desc("door_event_id")),
    )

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


class _SDCRoomStock(SdcBase, table=True):
    __tablename__ = "room_stock"

    room_stock_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    sku: str = Field(unique=True)
    free: int
    price: Decimal = Field(sa_type=Numeric(10, 2))


class _SDCTenantItem(SdcBase, table=True):
    __tablename__ = "front_desk_note"
    __table_args__ = (Index("idx_sdc_front_desk_note_tenant_code", "tenant_id", "code"),)

    front_desk_note_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger)
    tenant_id: str
    code: str = Field(unique=True)
    balance: Decimal = Field(sa_type=Numeric(12, 2))


_TB = _SDCBooking.__table__
_TC = _SDCCharge.__table__
_TE = _SDCEvent.__table__
_TF = _SDCFeedItem.__table__
_TT = _SDCTenantItem.__table__

_TX_BOOKING_CTE = (
    insert(_TB)
    .values(
        reference_code=bindparam("ref", type_=Text),
        guest_name=bindparam("guest", type_=Text),
        nights=bindparam("nights", type_=Integer),
        total_eur=bindparam("total", type_=Numeric(12, 2)),
    )
    .returning(_TB.c.checkout_booking_id)
    .cte("b")
)
_TX_CHARGES_UNNEST = (
    func.unnest(
        bindparam("descs", type_=ARRAY(Text)),
        bindparam("qtys", type_=ARRAY(Integer)),
        bindparam("prices", type_=ARRAY(Numeric(12, 2))),
    )
    .table_valued("description", "quantity", "unit_price")
    .render_derived(name="c")
)
_TX_CHARGES_CTE = (
    insert(_TC)
    .from_select(
        ["checkout_booking_id", "description", "quantity", "unit_price"],
        select(
            _TX_BOOKING_CTE.c.checkout_booking_id,
            _TX_CHARGES_UNNEST.c.description,
            _TX_CHARGES_UNNEST.c.quantity,
            _TX_CHARGES_UNNEST.c.unit_price,
        ).select_from(_TX_BOOKING_CTE.join(_TX_CHARGES_UNNEST, sa.true())),
    )
    .returning(_TC.c.checkout_charge_id)
    .cte("ins_c")
)
_TX_CHECKOUT_STMT = select(
    _TX_BOOKING_CTE.c.checkout_booking_id,
    select(func.count()).select_from(_TX_CHARGES_CTE).scalar_subquery(),
)

_EVENTS_UNNEST = (
    func.unnest(
        bindparam("categories", type_=ARRAY(Text)),
        bindparam("codes", type_=ARRAY(Integer)),
        bindparam("amounts", type_=ARRAY(Numeric(12, 2))),
        bindparam("actives", type_=ARRAY(Boolean)),
        bindparam("recorded_ats", type_=ARRAY(DateTime(timezone=True))),
    )
    .table_valued("category", "code", "amount", "active", "recorded_at")
    .render_derived(name="u")
)
_BULK_INSERT_EVENTS_STMT = insert(_TE).from_select(
    ["category", "code", "amount", "active", "recorded_at"],
    select(
        _EVENTS_UNNEST.c.category,
        _EVENTS_UNNEST.c.code,
        _EVENTS_UNNEST.c.amount,
        _EVENTS_UNNEST.c.active,
        _EVENTS_UNNEST.c.recorded_at,
    ),
)
_IN_LOOKUP_EVENTS_STMT = select(_TE).where(
    _TE.c.code == any_(bindparam("codes", type_=ARRAY(Integer)))
)
_BULK_READ_EVENTS_STMT = select(_TE).order_by(_TE.c.door_event_id)

_MERGE_SKUS_BP = bindparam("skus", type_=ARRAY(Text))
_MERGE_UNNEST = (
    func.unnest(
        _MERGE_SKUS_BP,
        bindparam("labels", type_=ARRAY(Text)),
        bindparam("rates", type_=ARRAY(Numeric(10, 2))),
        bindparam("actives", type_=ARRAY(Boolean)),
    )
    .table_valued("sku", "label", "rate", "active")
    .render_derived(name="i")
)
_MERGE_INC_CTE = select(
    _MERGE_UNNEST.c.sku,
    _MERGE_UNNEST.c.label,
    _MERGE_UNNEST.c.rate,
    _MERGE_UNNEST.c.active,
).cte("incoming")
_MERGE_EX_CTE = (
    select(_TF.c.rate_feed_id, _TF.c.sku, _TF.c.rate)
    .where(_TF.c.sku == any_(_MERGE_SKUS_BP))
    .cte("existing")
)
_MERGE_UPD_CTE = (
    update(_TF)
    .values(
        label=_MERGE_INC_CTE.c.label,
        rate=_MERGE_INC_CTE.c.rate,
        active=_MERGE_INC_CTE.c.active,
    )
    .where(
        _TF.c.rate_feed_id == _MERGE_EX_CTE.c.rate_feed_id,
        _MERGE_INC_CTE.c.sku == _MERGE_EX_CTE.c.sku,
    )
    .returning(
        literal("UPDATE", type_=Text).label("action"),
        _MERGE_EX_CTE.c.sku,
        _MERGE_EX_CTE.c.rate.label("old_rate"),
        _MERGE_INC_CTE.c.rate.label("new_rate"),
    )
    .cte("upd")
)
_MERGE_INS_CTE = (
    insert(_TF)
    .from_select(
        ["sku", "label", "rate", "active"],
        select(
            _MERGE_INC_CTE.c.sku,
            _MERGE_INC_CTE.c.label,
            _MERGE_INC_CTE.c.rate,
            _MERGE_INC_CTE.c.active,
        )
        .select_from(
            _MERGE_INC_CTE.outerjoin(_MERGE_EX_CTE, _MERGE_INC_CTE.c.sku == _MERGE_EX_CTE.c.sku)
        )
        .where(_MERGE_EX_CTE.c.sku.is_(None)),
    )
    .returning(
        literal("INSERT", type_=Text).label("action"),
        _TF.c.sku,
        cast(literal(None), Numeric(10, 2)).label("old_rate"),
        _TF.c.rate.label("new_rate"),
    )
    .cte("ins")
)
_MERGE_FEED_STMT = union_all(
    select(
        _MERGE_UPD_CTE.c.action,
        _MERGE_UPD_CTE.c.sku,
        _MERGE_UPD_CTE.c.old_rate,
        _MERGE_UPD_CTE.c.new_rate,
    ),
    select(
        _MERGE_INS_CTE.c.action,
        _MERGE_INS_CTE.c.sku,
        _MERGE_INS_CTE.c.old_rate,
        _MERGE_INS_CTE.c.new_rate,
    ),
)

_CHARGES_AGG_CTE = (
    select(
        _TC.c.checkout_booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "checkout_charge_id",
                    _TC.c.checkout_charge_id,
                    "description",
                    _TC.c.description,
                    "quantity",
                    _TC.c.quantity,
                    "unit_price",
                    _TC.c.unit_price,
                ),
                _TC.c.checkout_charge_id,
            )
        ).label("charges_json"),
    )
    .group_by(_TC.c.checkout_booking_id)
    .cte("c_agg")
)
_NESTED_JSON_BOOKINGS_STMT = select(
    cast(
        func.coalesce(
            func.json_agg(
                aggregate_order_by(
                    func.json_build_object(
                        "checkout_booking_id",
                        _TB.c.checkout_booking_id,
                        "reference_code",
                        _TB.c.reference_code,
                        "guest_name",
                        _TB.c.guest_name,
                        "nights",
                        _TB.c.nights,
                        "total_eur",
                        _TB.c.total_eur,
                        "charges",
                        func.coalesce(_CHARGES_AGG_CTE.c.charges_json, func.json_build_array()),
                    ),
                    _TB.c.checkout_booking_id,
                )
            ),
            func.json_build_array(),
        ),
        Text,
    )
).select_from(
    _TB.outerjoin(
        _CHARGES_AGG_CTE,
        _CHARGES_AGG_CTE.c.checkout_booking_id == _TB.c.checkout_booking_id,
    )
)


class SqlDataclassAdapter(
    SaCoreLoadMixin, SdcNativeMixin, SdcWorkflowMixin, SdcStayMixin, OrmAdapter
):
    name = "sqldataclass"
    label = "SQLDataclass"
    driver = "asyncpg"
    _feed_item_tbl = _TF
    _event_cls = _SDCEvent
    _use_sdc_stream = True

    def __init__(self) -> None:
        self._engine: AsyncEngine | None = None
        self._autocommit_engine: AsyncEngine | None = None
        self._session_factory: Any = None
        self._schema = ""
        self._load_tables = {
            "event": _TE,
            "booking": _TB,
            "charge": _TC,
            "feed": _TF,
            "stock": _SDCRoomStock.__table__,
            "stay_guest": SdcGuest.__table__,
            "stay_booking": SdcBooking.__table__,
            "stay_charge": SdcCharge.__table__,
            "stay_payment": SdcPayment.__table__,
            "stay_assign": SdcRoomAssignment.__table__,
            "stay_room": SdcRoom.__table__,
            "stay_dorm": SdcDormitory.__table__,
            "stay_region": SdcRegion.__table__,
        }

    def version(self) -> str:
        return sqldataclass.__version__

    async def connect(self, dsn: str, schema: str, *, max_size: int = 4) -> None:
        self._schema = schema
        self._engine = create_async_engine(
            asyncpg_dsn(dsn),
            pool_size=max_size,
            max_overflow=0,
            connect_args={"server_settings": {"search_path": schema}},
        )
        self._autocommit_engine = self._engine.execution_options(isolation_level="AUTOCOMMIT")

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
            await conn.execute(delete(_TE))

    async def clear_bookings(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TC))
            await conn.execute(delete(_TB))

    async def clear_feed_items(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TF))

    async def clear_tenant_items(self) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(delete(_TT))

    async def seed_bookings_with_charges(
        self, items: list[tuple[BookingInput, list[ChargeInput]]]
    ) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            ids = (
                await conn.scalars(
                    insert(_TB).returning(_TB.c.checkout_booking_id),
                    booking_dicts(items),
                )
            ).all()
            await conn.execute(insert(_TC), charge_dicts(ids, items))

    async def seed_feed_items(self, rows: list[FeedItemInput]) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(insert(_TF), feed_item_dicts(rows))

    async def seed_tenant_items(self, rows: list[TenantItemInput]) -> None:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(insert(_TT), tenant_item_dicts(rows))

    async def tx_checkout(
        self, booking: BookingInput, charges: list[ChargeInput]
    ) -> tuple[int, int]:
        assert self._engine is not None
        params = {
            "ref": booking.reference_code,
            "guest": booking.guest_name,
            "nights": booking.nights,
            "total": booking.total_eur,
            "descs": [c.description for c in charges],
            "qtys": [c.quantity for c in charges],
            "prices": [c.unit_price for c in charges],
        }
        async with autocommit_conn(self._engine) as conn:
            bid, n_charges = (await conn.execute(_TX_CHECKOUT_STMT, params)).one()
        return int(bid), int(n_charges)

    async def bulk_insert_events(self, rows: list[EventInput]) -> int:
        assert self._engine is not None
        params = {
            "categories": [r.category for r in rows],
            "codes": [r.code for r in rows],
            "amounts": [r.amount for r in rows],
            "actives": [r.active for r in rows],
            "recorded_ats": [r.recorded_at for r in rows],
        }
        async with autocommit_conn(self._engine) as conn:
            await conn.execute(_BULK_INSERT_EVENTS_STMT, params)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            rows = load_sdc_rows(
                await conn.execute(_IN_LOOKUP_EVENTS_STMT, {"codes": codes}), _SDCEvent
            )
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            return load_sdc_rows(await conn.execute(_BULK_READ_EVENTS_STMT), _SDCEvent)

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._engine is not None
        params = {
            "skus": [r.sku for r in feed],
            "labels": [r.label for r in feed],
            "rates": [r.rate for r in feed],
            "actives": [r.active for r in feed],
        }
        async with autocommit_conn(self._engine) as conn:
            rows = (await conn.execute(_MERGE_FEED_STMT, params)).all()
        return [(str(action), str(sku), old, new) for action, sku, old, new in rows]

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            await conn.execute(
                select(
                    func.set_config("role", RLS_ROLE, True),
                    func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = load_sdc_rows(
                await conn.execute(select(_TT).order_by(_TT.c.front_desk_note_id)), _SDCTenantItem
            )
            new_bal = await conn.scalar(
                update(_TT)
                .where(_TT.c.code == target_code)
                .values(balance=_TT.c.balance + delta)
                .returning(_TT.c.balance)
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            raw_json = await conn.scalar(_NESTED_JSON_BOOKINGS_STMT)
        return str(raw_json).encode("utf-8") if raw_json is not None else b"[]"
