"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for Oxyde."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from oxyde import Field, Model, atomic

from bench.stay_graph import BookingStatus, StayGraphDataset

_PG_MAX_PARAMS = 60_000


class OxRegion(Model):
    region_id: int | None = Field(default=None, db_pk=True)
    code: str = Field(db_unique=True, db_type="TEXT")
    name: str = Field(db_type="TEXT")

    class Meta:
        is_table = True
        table_name = "region"


class OxDormitory(Model):
    dormitory_id: int | None = Field(default=None, db_pk=True)
    region: OxRegion | None = Field(
        default=None, db_column="region_id", db_nullable=False, db_index=True
    )
    name: str = Field(db_type="TEXT")

    class Meta:
        is_table = True
        table_name = "dormitory"


class OxRoom(Model):
    room_id: int | None = Field(default=None, db_pk=True)
    dormitory: OxDormitory | None = Field(
        default=None, db_column="dormitory_id", db_nullable=False, db_index=True
    )
    number: str = Field(db_type="TEXT")
    floor: int

    class Meta:
        is_table = True
        table_name = "room"


class OxGuest(Model):
    guest_id: int | None = Field(default=None, db_pk=True)
    first_name: str = Field(db_type="TEXT")
    last_name: str = Field(db_type="TEXT")
    loyalty_tier_id: int

    class Meta:
        is_table = True
        table_name = "guest"


class OxBooking(Model):
    booking_id: int | None = Field(default=None, db_pk=True)
    guest: OxGuest | None = Field(
        default=None, db_column="guest_id", db_nullable=False, db_index=True
    )
    reference_code: str = Field(db_unique=True, db_type="TEXT")
    status_id: int
    nights: int
    charges: list[OxCharge] = Field(db_reverse_fk="booking")
    payments: list[OxPayment] = Field(db_reverse_fk="booking")

    class Meta:
        is_table = True
        table_name = "booking"


class OxRoomAssignment(Model):
    room_assignment_id: int | None = Field(default=None, db_pk=True)
    booking: OxBooking | None = Field(
        default=None, db_column="booking_id", db_nullable=False, db_index=True
    )
    room: OxRoom | None = Field(default=None, db_column="room_id", db_nullable=False, db_index=True)
    assigned_label: str = Field(db_type="TEXT")

    class Meta:
        is_table = True
        table_name = "room_assignment"


class OxCharge(Model):
    charge_id: int | None = Field(default=None, db_pk=True)
    booking: OxBooking | None = Field(
        default=None, db_column="booking_id", db_nullable=False, db_index=True
    )
    description: str = Field(db_type="TEXT")
    amount: Decimal = Field(max_digits=12, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "charge"


class OxPayment(Model):
    payment_id: int | None = Field(default=None, db_pk=True)
    booking: OxBooking | None = Field(
        default=None, db_column="booking_id", db_nullable=False, db_index=True
    )
    payment_method_id: int
    amount: Decimal = Field(max_digits=12, decimal_places=2)

    class Meta:
        is_table = True
        table_name = "payment"


@dataclass(frozen=True, kw_only=True, slots=True)
class _OxStay:
    reference_code: str
    guest: OxGuest
    room_assignment: OxRoomAssignment
    charges: list[OxCharge]
    payments: list[OxPayment]


class OxStayMixin:
    async def clear_stay_graph(self) -> None:
        async with atomic():
            for cls in (
                OxPayment,
                OxCharge,
                OxRoomAssignment,
                OxBooking,
                OxGuest,
                OxRoom,
                OxDormitory,
                OxRegion,
            ):
                await cls.objects.query().delete()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        async with atomic():
            regs = await OxRegion.objects.bulk_create(
                [{"code": r.code, "name": r.name} for r in dataset.regions],
                batch_size=_PG_MAX_PARAMS // 2,
            )
            reg_ids = [int(r.region_id) for r in regs if r.region_id is not None]
            dorms = await OxDormitory.objects.bulk_create(
                [{"region_id": reg_ids[d.region_idx], "name": d.name} for d in dataset.dormitories],
                batch_size=_PG_MAX_PARAMS // 2,
            )
            dorm_ids = [int(d.dormitory_id) for d in dorms if d.dormitory_id is not None]
            rooms = await OxRoom.objects.bulk_create(
                [
                    {
                        "dormitory_id": dorm_ids[r.dormitory_idx],
                        "number": r.number,
                        "floor": r.floor,
                    }
                    for r in dataset.rooms
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )
            room_ids = [int(r.room_id) for r in rooms if r.room_id is not None]
            guests = await OxGuest.objects.bulk_create(
                [
                    {
                        "first_name": g.first_name,
                        "last_name": g.last_name,
                        "loyalty_tier_id": g.loyalty_tier_id,
                    }
                    for g in dataset.guests
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )
            guest_ids = [int(g.guest_id) for g in guests if g.guest_id is not None]
            bks = await OxBooking.objects.bulk_create(
                [
                    {
                        "guest_id": guest_ids[b.guest_idx],
                        "reference_code": b.reference_code,
                        "status_id": b.status_id,
                        "nights": b.nights,
                    }
                    for b in dataset.bookings
                ],
                batch_size=_PG_MAX_PARAMS // 4,
            )
            bk_ids = [int(b.booking_id) for b in bks if b.booking_id is not None]
            await OxRoomAssignment.objects.bulk_create(
                [
                    {
                        "booking_id": bk_ids[a.booking_idx],
                        "room_id": room_ids[a.room_idx],
                        "assigned_label": a.assigned_label,
                    }
                    for a in dataset.assignments
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )
            await OxCharge.objects.bulk_create(
                [
                    {
                        "booking_id": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount": c.amount,
                    }
                    for c in dataset.charges
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )
            await OxPayment.objects.bulk_create(
                [
                    {
                        "booking_id": bk_ids[p.booking_idx],
                        "payment_method_id": p.payment_method_id,
                        "amount": p.amount,
                    }
                    for p in dataset.payments
                ],
                batch_size=_PG_MAX_PARAMS // 3,
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        regions = await OxRegion.objects.filter(code__in=list(region_codes)).all()
        region_map = {int(r.region_id): r for r in regions if r.region_id is not None}
        if not region_map:
            return []
        dorms = await OxDormitory.objects.filter(region_id__in=list(region_map)).all()
        dorm_map: dict[int, OxDormitory] = {}
        for dorm in dorms:
            if dorm.dormitory_id is not None:
                dorm.region = region_map[int(dorm.region_id)]
                dorm_map[int(dorm.dormitory_id)] = dorm
        if not dorm_map:
            return []
        rooms = await OxRoom.objects.filter(dormitory_id__in=list(dorm_map)).all()
        room_map: dict[int, OxRoom] = {}
        for room in rooms:
            if room.room_id is not None:
                room.dormitory = dorm_map[int(room.dormitory_id)]
                room_map[int(room.room_id)] = room
        if not room_map:
            return []
        asns = await (
            OxRoomAssignment.objects.join("booking")
            .filter(
                room_id__in=list(room_map),
                booking__status_id=int(BookingStatus.CONFIRMED),
            )
            .order_by("booking_id")
            .all()
        )
        if not asns:
            return []
        bk_ids = [int(a.booking_id) for a in asns]
        guest_ids = list({int(a.booking.guest_id) for a in asns if a.booking is not None})
        guests = {
            int(g.guest_id): g
            for g in await OxGuest.objects.filter(guest_id__in=guest_ids).all()
            if g.guest_id is not None
        }
        ch_map: dict[int, list[OxCharge]] = {}
        for ch in await OxCharge.objects.filter(booking_id__in=bk_ids).all():
            ch_map.setdefault(int(ch.booking_id), []).append(ch)
        pm_map: dict[int, list[OxPayment]] = {}
        for pm in await OxPayment.objects.filter(booking_id__in=bk_ids).all():
            pm_map.setdefault(int(pm.booking_id), []).append(pm)
        out: list[_OxStay] = []
        for asn in asns:
            bk = asn.booking
            assert bk is not None
            asn.room = room_map[int(asn.room_id)]
            bid = int(asn.booking_id)
            out.append(
                _OxStay(
                    reference_code=bk.reference_code,
                    guest=guests[int(bk.guest_id)],
                    room_assignment=asn,
                    charges=ch_map.get(bid, []),
                    payments=pm_map.get(bid, []),
                )
            )
        return out

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        ids = await (
            OxGuest.objects.order_by("guest_id")
            .limit(limit)
            .values_list("guest_id", flat=True)
            .all()
        )
        return [int(v) for v in ids]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        out: list[str] = []
        for gid in ids:
            row = await OxGuest.objects.get(guest_id=gid)
            out.append(f"{row.first_name} {row.last_name}")
        return out
