"""Workload 11 (7-table Stay Graph) models and eager-load mixin for Tortoise ORM."""

from collections.abc import Sequence
from typing import Any

from tortoise import fields
from tortoise.models import Model
from tortoise.transactions import in_transaction

from bench.adapters.workflow_tortoise import TortoiseWorkflowMixin
from bench.stay_graph import StayGraphDataset


class TStayRegion(Model):
    stay_region_id = fields.BigIntField(primary_key=True)
    code = fields.CharField(max_length=64, unique=True)
    name = fields.TextField()

    class Meta:
        table = "stay_region"


class TStayDormitory(Model):
    stay_dormitory_id = fields.BigIntField(primary_key=True)
    region = fields.ForeignKeyField(
        "bench.TStayRegion", related_name="dormitories", source_field="stay_region_id"
    )
    name = fields.TextField()

    class Meta:
        table = "stay_dormitory"


class TStayRoom(Model):
    stay_room_id = fields.BigIntField(primary_key=True)
    dormitory = fields.ForeignKeyField(
        "bench.TStayDormitory", related_name="rooms", source_field="stay_dormitory_id"
    )
    room_number = fields.TextField()
    floor = fields.IntField()

    class Meta:
        table = "stay_room"


class TStayRoomAssignment(Model):
    stay_room_assignment_id = fields.BigIntField(primary_key=True)
    room = fields.ForeignKeyField(
        "bench.TStayRoom", related_name="assignments", source_field="stay_room_id"
    )
    assigned_label = fields.TextField()

    class Meta:
        table = "stay_room_assignment"


class TStayGuest(Model):
    stay_guest_id = fields.BigIntField(primary_key=True)
    name = fields.TextField()
    tier = fields.TextField()

    class Meta:
        table = "stay_guest"


class TStayBooking(Model):
    stay_booking_id = fields.BigIntField(primary_key=True)
    guest = fields.ForeignKeyField(
        "bench.TStayGuest", related_name="bookings", source_field="stay_guest_id"
    )
    room_assignment = fields.ForeignKeyField(
        "bench.TStayRoomAssignment",
        related_name="bookings",
        source_field="stay_room_assignment_id",
    )
    reference_code = fields.CharField(max_length=64, unique=True)
    status = fields.TextField()
    nights = fields.IntField()

    class Meta:
        table = "stay_booking"


class TStayCharge(Model):
    stay_charge_id = fields.BigIntField(primary_key=True)
    booking = fields.ForeignKeyField(
        "bench.TStayBooking", related_name="charges", source_field="stay_booking_id"
    )
    description = fields.TextField()
    amount_eur = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "stay_charge"


class TStayPayment(Model):
    stay_payment_id = fields.BigIntField(primary_key=True)
    booking = fields.ForeignKeyField(
        "bench.TStayBooking", related_name="payments", source_field="stay_booking_id"
    )
    method = fields.TextField()
    paid_eur = fields.DecimalField(max_digits=12, decimal_places=2)

    class Meta:
        table = "stay_payment"


class TortoiseStayMixin(TortoiseWorkflowMixin):
    async def clear_stay_graph(self) -> None:
        async with in_transaction():
            for model in (
                TStayPayment,
                TStayCharge,
                TStayBooking,
                TStayRoomAssignment,
                TStayGuest,
                TStayRoom,
                TStayDormitory,
                TStayRegion,
            ):
                await model.all().delete()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        async with in_transaction():
            await TStayRegion.bulk_create(
                [TStayRegion(code=r.code, name=r.name) for r in dataset.regions]
            )
            regs = await TStayRegion.all().order_by("stay_region_id")
            await TStayDormitory.bulk_create(
                [
                    TStayDormitory(region=regs[d.region_idx], name=d.name)
                    for d in dataset.dormitories
                ]
            )
            dorms = await TStayDormitory.all().order_by("stay_dormitory_id")
            await TStayRoom.bulk_create(
                [
                    TStayRoom(
                        dormitory=dorms[r.dormitory_idx],
                        room_number=r.room_number,
                        floor=r.floor,
                    )
                    for r in dataset.rooms
                ]
            )
            rooms = await TStayRoom.all().order_by("stay_room_id")
            await TStayGuest.bulk_create(
                [TStayGuest(name=g.name, tier=g.tier) for g in dataset.guests]
            )
            guests = await TStayGuest.all().order_by("stay_guest_id")
            await TStayRoomAssignment.bulk_create(
                [
                    TStayRoomAssignment(room=rooms[a.room_idx], assigned_label=a.assigned_label)
                    for a in dataset.assignments
                ]
            )
            asns = await TStayRoomAssignment.all().order_by("stay_room_assignment_id")
            await TStayBooking.bulk_create(
                [
                    TStayBooking(
                        guest=guests[b.guest_idx],
                        room_assignment=asns[b.assignment_idx],
                        reference_code=b.reference_code,
                        status=b.status,
                        nights=b.nights,
                    )
                    for b in dataset.bookings
                ]
            )
            bks = await TStayBooking.all().order_by("stay_booking_id")
            await TStayCharge.bulk_create(
                [
                    TStayCharge(
                        booking=bks[c.booking_idx],
                        description=c.description,
                        amount_eur=c.amount_eur,
                    )
                    for c in dataset.charges
                ]
            )
            await TStayPayment.bulk_create(
                [
                    TStayPayment(
                        booking=bks[p.booking_idx],
                        method=p.method,
                        paid_eur=p.paid_eur,
                    )
                    for p in dataset.payments
                ]
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        return await (
            TStayBooking.filter(
                status="active",
                room_assignment__room__dormitory__region__code__in=list(region_codes),
            )
            .select_related(
                "guest",
                "room_assignment__room__dormitory__region",
            )
            .prefetch_related("charges", "payments")
            .order_by("stay_booking_id")
        )

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        rows = (
            await TStayGuest.all()
            .order_by("stay_guest_id")
            .limit(limit)
            .values_list("stay_guest_id", flat=True)
        )
        return [int(v) for v in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        out: list[str] = []
        for gid in ids:
            row = await TStayGuest.get(stay_guest_id=gid)
            out.append(row.name)
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        out: list[str] = []
        async with in_transaction():
            for _layer in range(3):
                for gid in ids:
                    row = await TStayGuest.get(stay_guest_id=gid)
                    out.append(row.name)
        return out
