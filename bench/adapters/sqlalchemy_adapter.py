"""SQLAlchemy 2.1 (asyncio + asyncpg) benchmark adapter."""

from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    Boolean,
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
    select,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from bench.adapters._sa_base import SqlAlchemyFamilyBase
from bench.adapters.everyday_sa import SaEverydayMixin
from bench.adapters.load_sa import SaCoreLoadMixin
from bench.adapters.pg_native_sa import SaNativeMixin
from bench.adapters.stay_sa import (
    SaBooking,
    SaCharge,
    SaDormitory,
    SaGuest,
    SaPayment,
    SaRegion,
    SaRoom,
    SaRoomAssignment,
    SaStayMixin,
    StaySaBase,
)
from bench.adapters.workflow_sa import SaWorkflowMixin
from bench.base import RLS_ROLE


class _Base(DeclarativeBase):
    pass


class _Event(_Base):
    __tablename__ = "door_event"
    __table_args__ = (
        Index("idx_sa_door_event_keyset", sa.desc("recorded_at"), sa.desc("door_event_id")),
    )

    door_event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[int] = mapped_column(Integer, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class _Booking(_Base):
    __tablename__ = "checkout_booking"

    checkout_booking_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    reference_code: Mapped[str] = mapped_column(Text, nullable=False)
    guest_name: Mapped[str] = mapped_column(Text, nullable=False)
    nights: Mapped[int] = mapped_column(Integer, nullable=False)
    total_eur: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    charges: Mapped[list[_Charge]] = relationship(back_populates="booking")


class _Charge(_Base):
    __tablename__ = "checkout_charge"

    checkout_charge_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    checkout_booking_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("checkout_booking.checkout_booking_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)

    booking: Mapped[_Booking] = relationship(back_populates="charges")


class _FeedItem(_Base):
    __tablename__ = "rate_feed"

    rate_feed_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class _RoomStock(_Base):
    __tablename__ = "room_stock"

    room_stock_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    sku: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    free: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)


class _TenantItem(_Base):
    __tablename__ = "front_desk_note"
    __table_args__ = (Index("idx_front_desk_note_tenant_code", "tenant_id", "code"),)

    front_desk_note_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=True
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    balance: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)


_TX_BOOKING_CTE = (
    insert(_Booking)
    .values(
        reference_code=bindparam("ref", type_=Text),
        guest_name=bindparam("guest", type_=Text),
        nights=bindparam("nights", type_=Integer),
        total_eur=bindparam("total", type_=Numeric(12, 2)),
    )
    .returning(_Booking.checkout_booking_id)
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
    insert(_Charge.__table__)
    .from_select(
        ["checkout_booking_id", "description", "quantity", "unit_price"],
        select(
            _TX_BOOKING_CTE.c.checkout_booking_id,
            _TX_CHARGES_UNNEST.c.description,
            _TX_CHARGES_UNNEST.c.quantity,
            _TX_CHARGES_UNNEST.c.unit_price,
        ).select_from(_TX_BOOKING_CTE.join(_TX_CHARGES_UNNEST, sa.true())),
    )
    .returning(_Charge.__table__.c.checkout_charge_id)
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
_BULK_INSERT_EVENTS_STMT = insert(_Event.__table__).from_select(
    ["category", "code", "amount", "active", "recorded_at"],
    select(
        _EVENTS_UNNEST.c.category,
        _EVENTS_UNNEST.c.code,
        _EVENTS_UNNEST.c.amount,
        _EVENTS_UNNEST.c.active,
        _EVENTS_UNNEST.c.recorded_at,
    ),
)
_IN_LOOKUP_EVENTS_STMT = select(_Event).where(
    _Event.code == any_(bindparam("codes", type_=ARRAY(Integer)))
)
_BULK_READ_EVENTS_STMT = select(_Event).order_by(_Event.door_event_id)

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
    select(_FeedItem.rate_feed_id, _FeedItem.sku, _FeedItem.rate)
    .where(_FeedItem.sku == any_(_MERGE_SKUS_BP))
    .cte("existing")
)
_MERGE_UPD_CTE = (
    update(_FeedItem)
    .values(
        label=_MERGE_INC_CTE.c.label,
        rate=_MERGE_INC_CTE.c.rate,
        active=_MERGE_INC_CTE.c.active,
    )
    .where(
        _FeedItem.rate_feed_id == _MERGE_EX_CTE.c.rate_feed_id,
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
    insert(_FeedItem.__table__)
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
        _FeedItem.__table__.c.sku,
        cast(literal(None), Numeric(10, 2)).label("old_rate"),
        _FeedItem.__table__.c.rate.label("new_rate"),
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
        _Charge.checkout_booking_id,
        func.json_agg(
            aggregate_order_by(
                func.json_build_object(
                    "checkout_charge_id",
                    _Charge.checkout_charge_id,
                    "description",
                    _Charge.description,
                    "quantity",
                    _Charge.quantity,
                    "unit_price",
                    _Charge.unit_price,
                ),
                _Charge.checkout_charge_id,
            )
        ).label("charges_json"),
    )
    .group_by(_Charge.checkout_booking_id)
    .cte("c_agg")
)
_NESTED_JSON_BOOKINGS_STMT = select(
    cast(
        func.coalesce(
            func.json_agg(
                aggregate_order_by(
                    func.json_build_object(
                        "checkout_booking_id",
                        _Booking.checkout_booking_id,
                        "reference_code",
                        _Booking.reference_code,
                        "guest_name",
                        _Booking.guest_name,
                        "nights",
                        _Booking.nights,
                        "total_eur",
                        _Booking.total_eur,
                        "charges",
                        func.coalesce(_CHARGES_AGG_CTE.c.charges_json, func.json_build_array()),
                    ),
                    _Booking.checkout_booking_id,
                )
            ),
            func.json_build_array(),
        ),
        Text,
    )
).select_from(
    _Booking.__table__.outerjoin(
        _CHARGES_AGG_CTE,
        _CHARGES_AGG_CTE.c.checkout_booking_id == _Booking.checkout_booking_id,
    )
)


class SqlAlchemyAdapter(
    SaEverydayMixin,
    SaCoreLoadMixin,
    SaNativeMixin,
    SaWorkflowMixin,
    SaStayMixin,
    SqlAlchemyFamilyBase,
):
    name = "sqlalchemy"
    label = "SQLAlchemy 2"
    _metadata = _Base.metadata
    _stay_metadata = StaySaBase.metadata
    _event_cls = _Event
    _booking_cls = _Booking
    _charge_cls = _Charge
    _feed_item_cls = _FeedItem
    _tenant_item_cls = _TenantItem
    _stock_cls = _RoomStock
    _tx_checkout_stmt = _TX_CHECKOUT_STMT
    _bulk_insert_events_stmt = _BULK_INSERT_EVENTS_STMT
    _merge_feed_stmt = _MERGE_FEED_STMT

    def __init__(self) -> None:
        super().__init__()
        self._load_tables = {
            "event": _Event.__table__,
            "booking": _Booking.__table__,
            "charge": _Charge.__table__,
            "feed": _FeedItem.__table__,
            "stock": _RoomStock.__table__,
            "stay_guest": SaGuest.__table__,
            "stay_booking": SaBooking.__table__,
            "stay_charge": SaCharge.__table__,
            "stay_payment": SaPayment.__table__,
            "stay_assign": SaRoomAssignment.__table__,
            "stay_room": SaRoom.__table__,
            "stay_dorm": SaDormitory.__table__,
            "stay_region": SaRegion.__table__,
        }

    def version(self) -> str:
        return sa.__version__

    async def in_lookup_events(self, codes: list[int]) -> int:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            rows = (await s.scalars(_IN_LOOKUP_EVENTS_STMT, {"codes": codes})).all()
        return len(rows)

    async def bulk_read_events(self) -> Sequence[Any]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            return (await s.scalars(_BULK_READ_EVENTS_STMT)).all()

    async def rls_tenant_request(
        self, tenant_id: str, target_code: str, delta: Decimal
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            await s.execute(
                select(
                    sa.func.set_config("role", RLS_ROLE, True),
                    sa.func.set_config("app.tenant_id", tenant_id, True),
                )
            )
            rows = (
                await s.scalars(select(_TenantItem).order_by(_TenantItem.front_desk_note_id))
            ).all()
            new_bal = await s.scalar(
                sa.update(_TenantItem)
                .where(_TenantItem.code == target_code)
                .values(balance=_TenantItem.balance + delta)
                .returning(_TenantItem.balance)
            )
        assert new_bal is not None
        return len(rows), Decimal(new_bal)

    async def nested_json_bookings(self) -> bytes:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            raw_json = await s.scalar(_NESTED_JSON_BOOKINGS_STMT)
        return str(raw_json).encode("utf-8") if raw_json is not None else b"[]"
