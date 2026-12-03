"""Workload 11 (8-table Dormitory Stay Graph) models and eager-load mixin for Django."""

from collections.abc import Sequence
from typing import Any

from django.db import models, transaction

from bench.adapters.workflow_django import DjangoWorkflowMixin
from bench.stay_graph import BookingStatus, StayGraphDataset

_STAY_MODELS: tuple[Any, ...] | None = None


def build_django_stay_models() -> tuple[Any, ...]:
    global _STAY_MODELS
    if _STAY_MODELS is not None:
        return _STAY_MODELS

    class DjRegion(models.Model):
        region_id = models.BigAutoField(primary_key=True)
        code = models.TextField(unique=True)
        name = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "region"

    class DjDormitory(models.Model):
        dormitory_id = models.BigAutoField(primary_key=True)
        region = models.ForeignKey(DjRegion, on_delete=models.CASCADE, db_column="region_id")
        name = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "dormitory"

    class DjRoom(models.Model):
        room_id = models.BigAutoField(primary_key=True)
        dormitory = models.ForeignKey(
            DjDormitory, on_delete=models.CASCADE, db_column="dormitory_id"
        )
        number = models.TextField()
        floor = models.IntegerField()

        class Meta:
            app_label = "bench"
            db_table = "room"

    class DjGuest(models.Model):
        guest_id = models.BigAutoField(primary_key=True)
        first_name = models.TextField()
        last_name = models.TextField()
        loyalty_tier_id = models.IntegerField()

        class Meta:
            app_label = "bench"
            db_table = "guest"

    class DjBooking(models.Model):
        booking_id = models.BigAutoField(primary_key=True)
        guest = models.ForeignKey(DjGuest, on_delete=models.CASCADE, db_column="guest_id")
        reference_code = models.TextField(unique=True)
        status_id = models.IntegerField()
        nights = models.IntegerField()

        class Meta:
            app_label = "bench"
            db_table = "booking"

    class DjRoomAssignment(models.Model):
        room_assignment_id = models.BigAutoField(primary_key=True)
        booking = models.OneToOneField(
            DjBooking,
            on_delete=models.CASCADE,
            db_column="booking_id",
            related_name="room_assignment",
        )
        room = models.ForeignKey(DjRoom, on_delete=models.CASCADE, db_column="room_id")
        assigned_label = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "room_assignment"

    class DjCharge(models.Model):
        charge_id = models.BigAutoField(primary_key=True)
        booking = models.ForeignKey(
            DjBooking,
            on_delete=models.CASCADE,
            db_column="booking_id",
            related_name="charge_rows",
        )
        description = models.TextField()
        amount = models.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "charge"

    class DjPayment(models.Model):
        payment_id = models.BigAutoField(primary_key=True)
        booking = models.ForeignKey(
            DjBooking,
            on_delete=models.CASCADE,
            db_column="booking_id",
            related_name="payment_rows",
        )
        payment_method_id = models.IntegerField()
        amount = models.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "payment"

    _STAY_MODELS = (
        DjRegion,
        DjDormitory,
        DjRoom,
        DjGuest,
        DjBooking,
        DjRoomAssignment,
        DjCharge,
        DjPayment,
    )
    return _STAY_MODELS


class DjangoStayMixin(DjangoWorkflowMixin):
    async def clear_stay_graph(self) -> None:
        models_tuple = build_django_stay_models()
        with transaction.atomic():
            for model in reversed(models_tuple):
                model.objects.all().delete()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        reg_m, dorm_m, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = build_django_stay_models()
        with transaction.atomic():
            regs = reg_m.objects.bulk_create(
                [reg_m(code=r.code, name=r.name) for r in dataset.regions]
            )
            dorms = dorm_m.objects.bulk_create(
                [dorm_m(region=regs[d.region_idx], name=d.name) for d in dataset.dormitories]
            )
            rooms = room_m.objects.bulk_create(
                [
                    room_m(
                        dormitory=dorms[r.dormitory_idx],
                        number=r.number,
                        floor=r.floor,
                    )
                    for r in dataset.rooms
                ]
            )
            guests = guest_m.objects.bulk_create(
                [
                    guest_m(
                        first_name=g.first_name,
                        last_name=g.last_name,
                        loyalty_tier_id=g.loyalty_tier_id,
                    )
                    for g in dataset.guests
                ]
            )
            bks = bk_m.objects.bulk_create(
                [
                    bk_m(
                        guest=guests[b.guest_idx],
                        reference_code=b.reference_code,
                        status_id=b.status_id,
                        nights=b.nights,
                    )
                    for b in dataset.bookings
                ]
            )
            asn_m.objects.bulk_create(
                [
                    asn_m(
                        booking=bks[a.booking_idx],
                        room=rooms[a.room_idx],
                        assigned_label=a.assigned_label,
                    )
                    for a in dataset.assignments
                ]
            )
            ch_m.objects.bulk_create(
                [
                    ch_m(
                        booking=bks[c.booking_idx],
                        description=c.description,
                        amount=c.amount,
                    )
                    for c in dataset.charges
                ]
            )
            pm_m.objects.bulk_create(
                [
                    pm_m(
                        booking=bks[p.booking_idx],
                        payment_method_id=p.payment_method_id,
                        amount=p.amount,
                    )
                    for p in dataset.payments
                ]
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        _, _, _, _, _, asn_m, ch_m, pm_m = build_django_stay_models()
        asns = list(
            asn_m.objects.filter(
                booking__status_id=int(BookingStatus.CONFIRMED),
                room__dormitory__region__code__in=region_codes,
            )
            .select_related(
                "booking",
                "booking__guest",
                "room",
                "room__dormitory",
                "room__dormitory__region",
            )
            .order_by("booking_id")
        )
        if not asns:
            return []
        bk_ids = [a.booking_id for a in asns]
        ch_map: dict[int, list[Any]] = {}
        for ch in ch_m.objects.filter(booking_id__in=bk_ids):
            ch_map.setdefault(ch.booking_id, []).append(ch)
        pm_map: dict[int, list[Any]] = {}
        for pm in pm_m.objects.filter(booking_id__in=bk_ids):
            pm_map.setdefault(pm.booking_id, []).append(pm)
        out = []
        for asn in asns:
            bk = asn.booking
            bk.room_assignment = asn
            bk.charges = ch_map.get(bk.booking_id, [])
            bk.payments = pm_map.get(bk.booking_id, [])
            out.append(bk)
        return out

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
        return list(guest_m.objects.order_by("guest_id").values_list("guest_id", flat=True)[:limit])

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
        out: list[str] = []
        for gid in ids:
            g = guest_m.objects.get(pk=gid)
            out.append(f"{g.first_name} {g.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        _, _, _, guest_m, _, _, _, _ = build_django_stay_models()
        out: list[str] = []
        with transaction.atomic():
            for _layer in range(3):
                for gid in ids:
                    g = guest_m.objects.get(pk=gid)
                    out.append(f"{g.first_name} {g.last_name}")
        return out
