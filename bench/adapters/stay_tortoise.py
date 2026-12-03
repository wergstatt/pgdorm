"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for Tortoise ORM."""

from collections.abc import Sequence
from typing import Any

from tortoise import fields
from tortoise.models import Model
from tortoise.transactions import in_transaction

from bench.adapters.workflow_tortoise import TortoiseWorkflowMixin
from bench.stay_graph import BookingStatus, StayGraphDataset


class TRegion(Model):
    region_id = fields.BigIntField(primary_key=True)
    code = fields.CharField(max_length=64, unique=True)
    name = fields.TextField()

    class Meta:
        table = "region"


class TDormitory(Model):
    dormitory_id = fields.BigIntField(primary_key=True)
    region = fields.ForeignKeyField(
        "bench.TRegion", related_name="dormitories", source_field="region_id"
    )
    name = fields.TextField()

    class Meta:
        table = "dormitory"


class TRoom(Model):
    room_id = fields.BigIntField(primary_key=True)
    dormitory = fields.ForeignKeyField(
        "bench.TDormitory", related_name="rooms", source_field="dormitory_id"
    )
    number = fields.TextField()
    floor = fields.IntField()

    class Meta:
        table = "room"


class TGuest(Model):
    guest_id = fields.BigIntField(primary_key=True)
    first_name = fields.TextField()
    last_name = fields.TextField()
    loyalty_tier_id = fields.IntField()

    class Meta:
        table = "guest"


class TBooking(Model):
    booking_id = fields.BigIntField(primary_key=True)
    guest = fields.ForeignKeyField("bench.TGuest", related_name="bookings", source_field="guest_id")
    reference_code = fields.CharField(max_length=64, unique=True)
    status_id = fields.IntField()
    nights = fields.IntField()

    class Meta:
        table = "booking"


class TRoomAssignment(Model):
    room_assignment_id = fields.BigIntField(primary_key=True)
    booking = fields.OneToOneField(
        "bench.TBooking",
        related_name="room_assignment",
        source_field="booking_id",
    )
    room = fields.ForeignKeyField("bench.TRoom", related_name="assignments", source_field="room_id")
    assigned_label = fields.TextField()

    class Meta:
        table = "room_assignment"


class TCharge(Model):
    charge_id = fields.BigIntField(primary_key=True)
    booking = fields.ForeignKeyField(
        "bench.TBooking", related_name="charges", source_field="booking_id"
    )
    description = fields.TextField()
    amount = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "charge"


class TPayment(Model):
    payment_id = fields.BigIntField(primary_key=True)
    booking = fields.ForeignKeyField(
        "bench.TBooking", related_name="payments", source_field="booking_id"
    )
    payment_method_id = fields.IntField()
    amount = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "payment"


class TortoiseStayMixin(TortoiseWorkflowMixin):
    async def clear_stay_graph(self) -> None:
        async with in_transaction():
            for model in (
                TPayment,
                TCharge,
                TRoomAssignment,
                TBooking,
                TGuest,
                TRoom,
                TDormitory,
                TRegion,
            ):
                await model.all().delete()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        async with in_transaction():
            await TRegion.bulk_create([TRegion(code=r.code, name=r.name) for r in dataset.regions])
            regs = await TRegion.all().order_by("region_id")
            await TDormitory.bulk_create(
                [TDormitory(region=regs[d.region_idx], name=d.name) for d in dataset.dormitories]
            )
            dorms = await TDormitory.all().order_by("dormitory_id")
            await TRoom.bulk_create(
                [
                    TRoom(
                        dormitory=dorms[r.dormitory_idx],
                        number=r.number,
                        floor=r.floor,
                    )
                    for r in dataset.rooms
                ]
            )
            rooms = await TRoom.all().order_by("room_id")
            await TGuest.bulk_create(
                [
                    TGuest(
                        first_name=g.first_name,
                        last_name=g.last_name,
                        loyalty_tier_id=g.loyalty_tier_id,
                    )
                    for g in dataset.guests
                ]
            )
            guests = await TGuest.all().order_by("guest_id")
            await TBooking.bulk_create(
                [
                    TBooking(
                        guest=guests[b.guest_idx],
                        reference_code=b.reference_code,
                        status_id=b.status_id,
                        nights=b.nights,
                    )
                    for b in dataset.bookings
                ]
            )
            bks = await TBooking.all().order_by("booking_id")
            await TRoomAssignment.bulk_create(
                [
                    TRoomAssignment(
                        booking=bks[a.booking_idx],
                        room=rooms[a.room_idx],
                        assigned_label=a.assigned_label,
                    )
                    for a in dataset.assignments
                ]
            )
            await TCharge.bulk_create(
                [
                    TCharge(
                        booking=bks[c.booking_idx],
                        description=c.description,
                        amount=c.amount,
                    )
                    for c in dataset.charges
                ]
            )
            await TPayment.bulk_create(
                [
                    TPayment(
                        booking=bks[p.booking_idx],
                        payment_method_id=p.payment_method_id,
                        amount=p.amount,
                    )
                    for p in dataset.payments
                ]
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        return await (
            TBooking.filter(
                status_id=int(BookingStatus.CONFIRMED),
                room_assignment__room__dormitory__region__code__in=list(region_codes),
            )
            .select_related(
                "guest",
                "room_assignment__room__dormitory__region",
            )
            .prefetch_related("charges", "payments")
            .order_by("booking_id")
        )

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        rows = (
            await TGuest.all().order_by("guest_id").limit(limit).values_list("guest_id", flat=True)
        )
        return [int(v) for v in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        out: list[str] = []
        for gid in ids:
            row = await TGuest.get(guest_id=gid)
            out.append(f"{row.first_name} {row.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        out: list[str] = []
        async with in_transaction():
            for _layer in range(3):
                for gid in ids:
                    row = await TGuest.get(guest_id=gid)
                    out.append(f"{row.first_name} {row.last_name}")
        return out
