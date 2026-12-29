"""SQLModel (asyncio + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
import sqlmodel
from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    any_,
    bindparam,
    cast,
    func,
    insert,
    literal,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlmodel import Field, Relationship, SQLModel, col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from bench.adapters._sa_base import SqlAlchemyFamilyBase
from bench.adapters.pg_native_sqlmodel import SmNativeMixin
from bench.adapters.stay_sqlmodel import SmStayMixin
from bench.adapters.workflow_sqlmodel import SmWorkflowMixin
from bench.base import RLS_ROLE, MergeDelta
from bench.dataset import BookingInput, ChargeInput, EventInput, FeedItemInput


class _SMBase(SQLModel):
    pass


class _SMEvent(_SMBase, table=True):
    __tablename__ = "door_event"
    __table_args__ = (
        Index("idx_sm_door_event_keyset", sa.desc("recorded_at"), sa.desc("door_event_id")),
    )

    door_event_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    category: str
    code: int
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    active: bool
    recorded_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))


class _SMBooking(_SMBase, table=True):
    __tablename__ = "checkout_booking"

    checkout_booking_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    reference_code: str
    guest_name: str
    nights: int
    total_eur: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    charges: list[_SMCharge] = Relationship(back_populates="booking")


class _SMCharge(_SMBase, table=True):
    __tablename__ = "checkout_charge"

    checkout_charge_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    checkout_booking_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("checkout_booking.checkout_booking_id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    description: str
    quantity: int
    unit_price: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    booking: _SMBooking = Relationship(back_populates="charges")


class _SMFeedItem(_SMBase, table=True):
    __tablename__ = "rate_feed"

    rate_feed_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    sku: str = Field(unique=True)
    label: str
    rate: Decimal = Field(sa_column=Column(Numeric(10, 2), nullable=False))
    active: bool


class _SMTenantItem(_SMBase, table=True):
    __tablename__ = "front_desk_note"
    __table_args__ = (Index("idx_front_desk_note_tenant_code", "tenant_id", "code"),)

    front_desk_note_id: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    tenant_id: str
    code: str = Field(unique=True)
    balance: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))


_TX_BOOKING_CTE = (
    insert(_SMBooking.__table__)
    .values(
        reference_code=bindparam("ref", type_=Text),
        guest_name=bindparam("guest", type_=Text),
        nights=bindparam("nights", type_=Integer),
        total_eur=bindparam("total", type_=Numeric(12, 2)),
    )
    .returning(_SMBooking.__table__.c.checkout_booking_id)
    .cte("ins_b")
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
    insert(_SMCharge.__table__)
    .from_select(
        ["checkout_booking_id", "description", "quantity", "unit_price"],
        sa.select(
            _TX_BOOKING_CTE.c.checkout_booking_id,
            _TX_CHARGES_UNNEST.c.description,
            _TX_CHARGES_UNNEST.c.quantity,
            _TX_CHARGES_UNNEST.c.unit_price,
        ).select_from(_TX_BOOKING_CTE.join(_TX_CHARGES_UNNEST, sa.true())),
    )
    .returning(_SMCharge.__table__.c.checkout_charge_id)
    .cte("ins_c")
)
_TX_CHECKOUT_STMT = (
    sa.select(
        _TX_BOOKING_CTE.c.checkout_booking_id, func.count(_TX_CHARGES_CTE.c.checkout_charge_id)
    )
    .select_from(_TX_BOOKING_CTE.join(_TX_CHARGES_CTE, sa.true()))
    .group_by(_TX_BOOKING_CTE.c.checkout_booking_id)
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
_BULK_INSERT_EVENTS_STMT = insert(_SMEvent.__table__).from_select(
    ["category", "code", "amount", "active", "recorded_at"],
    sa.select(
        _EVENTS_UNNEST.c.category,
        _EVENTS_UNNEST.c.code,
        _EVENTS_UNNEST.c.amount,
        _EVENTS_UNNEST.c.active,
        _EVENTS_UNNEST.c.recorded_at,
    ),
)
_IN_LOOKUP_EVENTS_STMT = select(_SMEvent).where(
    col(_SMEvent.code) == any_(bindparam("codes", type_=ARRAY(Integer)))
)
_BULK_READ_EVENTS_STMT = select(_SMEvent).order_by(col(_SMEvent.door_event_id))

_FEED_TBL = _SMFeedItem.__table__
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
_MERGE_INC_CTE = sa.select(
    _MERGE_UNNEST.c.sku,
    _MERGE_UNNEST.c.label,
    _MERGE_UNNEST.c.rate,
    _MERGE_UNNEST.c.active,
).cte("incoming")
_MERGE_EX_CTE = (
    sa.select(_FEED_TBL.c.rate_feed_id, _FEED_TBL.c.sku, _FEED_TBL.c.rate)
    .where(_FEED_TBL.c.sku == any_(_MERGE_SKUS_BP))
    .cte("existing")
)
_MERGE_UPD_CTE = (
    update(_FEED_TBL)
    .values(
        label=_MERGE_INC_CTE.c.label,
        rate=_MERGE_INC_CTE.c.rate,
        active=_MERGE_INC_CTE.c.active,
    )
    .where(
        _FEED_TBL.c.rate_feed_id == _MERGE_EX_CTE.c.rate_feed_id,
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
    insert(_FEED_TBL)
    .from_select(
        ["sku", "label", "rate", "active"],
        sa.select(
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
        _FEED_TBL.c.sku,
        cast(literal(None), Numeric(10, 2)).label("old_rate"),
        _FEED_TBL.c.rate.label("new_rate"),
    )
    .cte("ins")
)
_MERGE_FEED_STMT = union_all(
    sa.select(
        _MERGE_UPD_CTE.c.action,
        _MERGE_UPD_CTE.c.sku,
        _MERGE_UPD_CTE.c.old_rate,
        _MERGE_UPD_CTE.c.new_rate,
    ),
    sa.select(
        _MERGE_INS_CTE.c.action,
        _MERGE_INS_CTE.c.sku,
        _MERGE_INS_CTE.c.old_rate,
        _MERGE_INS_CTE.c.new_rate,
    ),
)

_BK_TBL = _SMBooking.__table__
_CH_TBL = _SMCharge.__table__
_CHARGES_AGG_CTE = (
    sa.select(
        _CH_TBL.c.checkout_booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "checkout_charge_id",
                    _CH_TBL.c.checkout_charge_id,
                    "description",
                    _CH_TBL.c.description,
                    "quantity",
                    _CH_TBL.c.quantity,
                    "unit_price",
                    _CH_TBL.c.unit_price,
                ),
                _CH_TBL.c.checkout_charge_id.asc(),
            )
        ).label("charges"),
    )
    .group_by(_CH_TBL.c.checkout_booking_id)
    .cte("c_agg")
)
_NESTED_JSON_BOOKINGS_STMT = sa.select(
    cast(
        func.coalesce(
            func.json_agg(
                aggregate_order_by(
                    func.json_build_object(
                        "checkout_booking_id",
                        _BK_TBL.c.checkout_booking_id,
                        "reference_code",
                        _BK_TBL.c.reference_code,
                        "guest_name",
                        _BK_TBL.c.guest_name,
                        "nights",
                        _BK_TBL.c.nights,
                        "total_eur",
                        _BK_TBL.c.total_eur,
                        "charges",
                        func.coalesce(_CHARGES_AGG_CTE.c.charges, func.json_build_array()),
                    ),
                    _BK_TBL.c.checkout_booking_id.asc(),
                )
            ),
            func.json_build_array(),
        ),
        Text,
    )
).select_from(
    _BK_TBL.outerjoin(
        _CHARGES_AGG_CTE, _BK_TBL.c.checkout_booking_id == _CHARGES_AGG_CTE.c.checkout_booking_id
    )
)


class SqlModelAdapter(SmNativeMixin, SmWorkflowMixin, SmStayMixin, SqlAlchemyFamilyBase):
    name = "sqlmodel"
    label = "SQLModel"
    _metadata = SQLModel.metadata
    _session_cls = AsyncSession
    _event_cls = _SMEvent
    _booking_cls = _SMBooking
    _charge_cls = _SMCharge
    _feed_item_cls = _SMFeedItem
    _tenant_item_cls = _SMTenantItem

    def version(self) -> str:
        return sqlmodel.__version__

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
            bid, count = (await s.execute(_TX_CHECKOUT_STMT, params)).one()
        return int(bid), int(count)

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
            await s.execute(_BULK_INSERT_EVENTS_STMT, params)
        return len(rows)

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            rows = (await s.exec(_IN_LOOKUP_EVENTS_STMT, params={"codes": codes})).all()
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            return (await s.exec(_BULK_READ_EVENTS_STMT)).all()

    async def merge_feed_items(self, feed: list[FeedItemInput]) -> list[MergeDelta]:
        assert self._autocommit_session_factory is not None
        params = {
            "skus": [r.sku for r in feed],
            "labels": [r.label for r in feed],
            "rates": [r.rate for r in feed],
            "actives": [r.active for r in feed],
        }
        async with self._autocommit_session_factory() as s:
            rows = (await s.execute(_MERGE_FEED_STMT, params)).all()
        return [(str(a), str(sku), old, new) for a, sku, old, new in rows]

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                sa.select(
                    func.set_config("role", RLS_ROLE, True),
                    func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = (
                await s.exec(select(_SMTenantItem).order_by(col(_SMTenantItem.front_desk_note_id)))
            ).all()
            new_bal = await s.scalar(
                update(_SMTenantItem)
                .where(col(_SMTenantItem.code) == target_code)
                .values(balance=col(_SMTenantItem.balance) + delta)
                .returning(col(_SMTenantItem.balance))
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            payload = await s.scalar(_NESTED_JSON_BOOKINGS_STMT)
        if isinstance(payload, (bytes, bytearray)):
            return bytes(payload)
        if isinstance(payload, str):
            return payload.encode("utf-8")
        return b"[]"
