"""SQLDataclass table models for all 11 benchmark scenarios."""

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
    __tablename__ = "bench_event"

    bench_event_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    category: str = Field(sa_type=Text())
    code: int = Field(sa_type=Integer(), index=True)
    amount: Decimal = Field(sa_type=Numeric(12, 2))
    active: bool = Field(sa_type=Boolean())
    recorded_at: datetime = Field(sa_type=DateTime(timezone=True))


class SdCharge(_SdBase, table=True):
    __tablename__ = "bench_charge"

    bench_charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    bench_booking_id: int = Field(
        foreign_key="bench_booking.bench_booking_id", sa_type=BigInteger(), index=True
    )
    description: str = Field(sa_type=Text())
    quantity: int = Field(sa_type=Integer())
    unit_price: Decimal = Field(sa_type=Numeric(12, 2))


class SdBooking(_SdBase, table=True):
    __tablename__ = "bench_booking"

    bench_booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    reference_code: str = Field(sa_type=Text())
    guest_name: str = Field(sa_type=Text())
    nights: int = Field(sa_type=Integer())
    total_eur: Decimal = Field(sa_type=Numeric(12, 2))
    charges: list[SdCharge] = Relationship()


class SdFeedItem(_SdBase, table=True):
    __tablename__ = "bench_feed_item"

    bench_feed_item_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    sku: str = Field(sa_type=Text(), unique=True)
    label: str = Field(sa_type=Text())
    rate: Decimal = Field(sa_type=Numeric(10, 2))
    active: bool = Field(sa_type=Boolean())


class SdTenantItem(_SdBase, table=True):
    __tablename__ = "bench_tenant_item"

    bench_tenant_item_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    tenant_id: str = Field(sa_type=Text(), index=True)
    code: str = Field(sa_type=Text(), unique=True)
    balance: Decimal = Field(sa_type=Numeric(12, 2))


class SdSkuSummary(_SdBase, table=True):
    __tablename__ = "bench_sku_summary"

    bench_sku_summary_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    bucket_key: str = Field(sa_type=Text(), unique=True)
    event_count: int = Field(sa_type=Integer())
    total_amount: Decimal = Field(sa_type=Numeric(14, 2))
    avg_amount: Decimal = Field(sa_type=Numeric(12, 2))


# ── Workload 11: 7-Table Elephant Dormitory Stay Graph ───────────────────────


class SdStayRegion(_SdBase, table=True):
    __tablename__ = "stay_region"

    stay_region_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    code: str = Field(sa_type=Text(), unique=True)
    name: str = Field(sa_type=Text())


class SdStayDormitory(_SdBase, table=True):
    __tablename__ = "stay_dormitory"

    stay_dormitory_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    stay_region_id: int = Field(
        foreign_key="stay_region.stay_region_id", sa_type=BigInteger(), index=True
    )
    name: str = Field(sa_type=Text())
    region: SdStayRegion | None = Relationship(default=None, join_type=JoinType.INNER)


class SdStayRoom(_SdBase, table=True):
    __tablename__ = "stay_room"

    stay_room_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    stay_dormitory_id: int = Field(
        foreign_key="stay_dormitory.stay_dormitory_id", sa_type=BigInteger(), index=True
    )
    room_number: str = Field(sa_type=Text())
    floor: int = Field(sa_type=Integer())
    dormitory: SdStayDormitory | None = Relationship(default=None, join_type=JoinType.INNER)


class SdStayRoomAssignment(_SdBase, table=True):
    __tablename__ = "stay_room_assignment"

    stay_room_assignment_id: int | None = Field(
        default=None, primary_key=True, sa_type=BigInteger()
    )
    stay_room_id: int = Field(
        foreign_key="stay_room.stay_room_id", sa_type=BigInteger(), index=True
    )
    assigned_label: str = Field(sa_type=Text())
    room: SdStayRoom | None = Relationship(default=None, join_type=JoinType.INNER)


class SdStayGuest(_SdBase, table=True):
    __tablename__ = "stay_guest"

    stay_guest_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    name: str = Field(sa_type=Text())
    tier: str = Field(sa_type=Text())


class SdStayCharge(_SdBase, table=True):
    __tablename__ = "stay_charge"

    stay_charge_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    stay_booking_id: int = Field(
        foreign_key="stay_booking.stay_booking_id", sa_type=BigInteger(), index=True
    )
    description: str = Field(sa_type=Text())
    amount_eur: Decimal = Field(sa_type=Numeric(12, 2))


class SdStayPayment(_SdBase, table=True):
    __tablename__ = "stay_payment"

    stay_payment_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    stay_booking_id: int = Field(
        foreign_key="stay_booking.stay_booking_id", sa_type=BigInteger(), index=True
    )
    method: str = Field(sa_type=Text())
    paid_eur: Decimal = Field(sa_type=Numeric(12, 2))


class SdStayBooking(_SdBase, table=True):
    __tablename__ = "stay_booking"

    stay_booking_id: int | None = Field(default=None, primary_key=True, sa_type=BigInteger())
    stay_guest_id: int = Field(
        foreign_key="stay_guest.stay_guest_id", sa_type=BigInteger(), index=True
    )
    stay_room_assignment_id: int = Field(
        foreign_key="stay_room_assignment.stay_room_assignment_id", sa_type=BigInteger(), index=True
    )
    reference_code: str = Field(sa_type=Text(), unique=True)
    status: str = Field(sa_type=Text())
    nights: int = Field(sa_type=Integer())
    guest: SdStayGuest | None = Relationship(default=None, join_type=JoinType.INNER)
    room_assignment: SdStayRoomAssignment | None = Relationship(
        default=None, join_type=JoinType.INNER
    )
    charges: list[SdStayCharge] = Relationship()
    payments: list[SdStayPayment] = Relationship()
