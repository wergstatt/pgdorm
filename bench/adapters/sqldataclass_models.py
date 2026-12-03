"""SQLDataclass table models for all benchmark scenarios."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Numeric, Text
from sqldataclass import Field, JoinType, Relationship, SQLDataclass
from sqldataclass.model import SQLDataclassMeta


class _Py315Meta(SQLDataclassMeta):
    """PEP 649 shim: materialize __annotate_func__ into __annotations__ for sqldataclass 0.4.3."""

    def __new__(
        mcs,
        name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> type:
        ann_fn = namespace.get("__annotate_func__")
        if "__annotations__" not in namespace and callable(ann_fn):
            namespace["__annotations__"] = ann_fn(1)
        return super().__new__(mcs, name, bases, namespace, **kwargs)


class _SdBase(SQLDataclass, metaclass=_Py315Meta):
    pass


class SdEvent(_SdBase, table=True):
    __tablename__ = "door_event"

    door_event_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    category: str = Field(sa_type=Text())
    code: int = Field(sa_type=Integer(), index=True)
    amount: Decimal = Field(sa_type=Numeric(12, 2))
    active: bool = Field(sa_type=Boolean())
    recorded_at: datetime = Field(sa_type=DateTime(timezone=True))


class SdCharge(_SdBase, table=True):
    __tablename__ = "checkout_charge"

    checkout_charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    checkout_booking_id: int = Field(
        foreign_key="checkout_booking.checkout_booking_id", sa_type=BigInteger(), index=True
    )
    description: str = Field(sa_type=Text())
    quantity: int = Field(sa_type=Integer())
    unit_price: Decimal = Field(sa_type=Numeric(12, 2))


class SdBooking(_SdBase, table=True):
    __tablename__ = "checkout_booking"

    checkout_booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    reference_code: str = Field(sa_type=Text())
    guest_name: str = Field(sa_type=Text())
    nights: int = Field(sa_type=Integer())
    total_eur: Decimal = Field(sa_type=Numeric(12, 2))
    charges: list[SdCharge] = Relationship()


class SdFeedItem(_SdBase, table=True):
    __tablename__ = "rate_feed"

    rate_feed_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    sku: str = Field(sa_type=Text(), unique=True)
    label: str = Field(sa_type=Text())
    rate: Decimal = Field(sa_type=Numeric(10, 2))
    active: bool = Field(sa_type=Boolean())


class SdTenantItem(_SdBase, table=True):
    __tablename__ = "front_desk_note"

    front_desk_note_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    tenant_id: str = Field(sa_type=Text(), index=True)
    code: str = Field(sa_type=Text(), unique=True)
    balance: Decimal = Field(sa_type=Numeric(12, 2))


class SdSkuSummary(_SdBase, table=True):
    __tablename__ = "revenue_summary"

    revenue_summary_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    bucket_key: str = Field(sa_type=Text(), unique=True)
    event_count: int = Field(sa_type=Integer())
    total_amount: Decimal = Field(sa_type=Numeric(14, 2))
    avg_amount: Decimal = Field(sa_type=Numeric(12, 2))


# ── Workload 11: 8-Table Elephant Dormitory Stay Graph ───────────────────────


class SdRegion(_SdBase, table=True):
    __tablename__ = "region"

    region_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    code: str = Field(sa_type=Text(), unique=True)
    name: str = Field(sa_type=Text())


class SdDormitory(_SdBase, table=True):
    __tablename__ = "dormitory"

    dormitory_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    region_id: int = Field(foreign_key="region.region_id", sa_type=BigInteger(), index=True)
    name: str = Field(sa_type=Text())
    region: SdRegion | None = Relationship(default=None, join_type=JoinType.INNER)


class SdRoom(_SdBase, table=True):
    __tablename__ = "room"

    room_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    dormitory_id: int = Field(
        foreign_key="dormitory.dormitory_id", sa_type=BigInteger(), index=True
    )
    number: str = Field(sa_type=Text())
    floor: int = Field(sa_type=Integer())
    dormitory: SdDormitory | None = Relationship(default=None, join_type=JoinType.INNER)


class SdGuest(_SdBase, table=True):
    __tablename__ = "guest"

    guest_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    first_name: str = Field(sa_type=Text())
    last_name: str = Field(sa_type=Text())
    loyalty_tier_id: int = Field(sa_type=Integer())


class SdRoomAssignment(_SdBase, table=True):
    __tablename__ = "room_assignment"

    room_assignment_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    booking_id: int = Field(foreign_key="booking.booking_id", sa_type=BigInteger(), index=True)
    room_id: int = Field(foreign_key="room.room_id", sa_type=BigInteger(), index=True)
    assigned_label: str = Field(sa_type=Text())
    room: SdRoom | None = Relationship(default=None, join_type=JoinType.INNER)


class SdStayCharge(_SdBase, table=True):
    __tablename__ = "charge"

    charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    booking_id: int = Field(foreign_key="booking.booking_id", sa_type=BigInteger(), index=True)
    description: str = Field(sa_type=Text())
    amount: Decimal = Field(sa_type=Numeric(12, 2))


class SdStayPayment(_SdBase, table=True):
    __tablename__ = "payment"

    payment_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    booking_id: int = Field(foreign_key="booking.booking_id", sa_type=BigInteger(), index=True)
    payment_method_id: int = Field(sa_type=Integer())
    amount: Decimal = Field(sa_type=Numeric(12, 2))


class SdStayBooking(_SdBase, table=True):
    __tablename__ = "booking"

    booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    guest_id: int = Field(foreign_key="guest.guest_id", sa_type=BigInteger(), index=True)
    reference_code: str = Field(sa_type=Text(), unique=True)
    status_id: int = Field(sa_type=Integer())
    nights: int = Field(sa_type=Integer())
    guest: SdGuest | None = Relationship(default=None, join_type=JoinType.INNER)
    charges: list[SdStayCharge] = Relationship()
    payments: list[SdStayPayment] = Relationship()
