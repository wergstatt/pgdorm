"""Workload 11 (7-table Stay Graph) models and select_related/prefetch_related mixin for Django."""

from collections.abc import Sequence
from typing import Any

from django.db import models, transaction
from django.db.models import Prefetch

from bench.adapters.workflow_django import DjangoWorkflowMixin
from bench.stay_graph import StayGraphDataset

_STAY_MODELS: tuple[Any, ...] | None = None


def build_django_stay_models() -> tuple[Any, ...]:
    global _STAY_MODELS
    if _STAY_MODELS is not None:
        return _STAY_MODELS

    class DjStayRegion(models.Model):
        stay_region_id = models.BigAutoField(primary_key=True)
        code = models.TextField(unique=True)
        name = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "stay_region"

    class DjStayDormitory(models.Model):
        stay_dormitory_id = models.BigAutoField(primary_key=True)
        region = models.ForeignKey(
            DjStayRegion, on_delete=models.CASCADE, db_column="stay_region_id"
        )
        name = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "stay_dormitory"

    class DjStayRoom(models.Model):
        stay_room_id = models.BigAutoField(primary_key=True)
        dormitory = models.ForeignKey(
            DjStayDormitory, on_delete=models.CASCADE, db_column="stay_dormitory_id"
        )
        room_number = models.TextField()
        floor = models.IntegerField()

        class Meta:
            app_label = "bench"
            db_table = "stay_room"

    class DjStayRoomAssignment(models.Model):
        stay_room_assignment_id = models.BigAutoField(primary_key=True)
        room = models.ForeignKey(DjStayRoom, on_delete=models.CASCADE, db_column="stay_room_id")
        assigned_label = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "stay_room_assignment"

    class DjStayGuest(models.Model):
        stay_guest_id = models.BigAutoField(primary_key=True)
        name = models.TextField()
        tier = models.TextField()

        class Meta:
            app_label = "bench"
            db_table = "stay_guest"

    class DjStayBooking(models.Model):
        stay_booking_id = models.BigAutoField(primary_key=True)
        guest = models.ForeignKey(DjStayGuest, on_delete=models.CASCADE, db_column="stay_guest_id")
        room_assignment = models.ForeignKey(
            DjStayRoomAssignment, on_delete=models.CASCADE, db_column="stay_room_assignment_id"
        )
        reference_code = models.TextField(unique=True)
        status = models.TextField()
        nights = models.IntegerField()

        class Meta:
            app_label = "bench"
            db_table = "stay_booking"

    class DjStayCharge(models.Model):
        stay_charge_id = models.BigAutoField(primary_key=True)
        booking = models.ForeignKey(
            DjStayBooking,
            on_delete=models.CASCADE,
            db_column="stay_booking_id",
            related_name="charge_rows",
        )
        description = models.TextField()
        amount_eur = models.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "stay_charge"

    class DjStayPayment(models.Model):
        stay_payment_id = models.BigAutoField(primary_key=True)
        booking = models.ForeignKey(
            DjStayBooking,
            on_delete=models.CASCADE,
            db_column="stay_booking_id",
            related_name="payment_rows",
        )
        method = models.TextField()
        paid_eur = models.DecimalField(max_digits=12, decimal_places=2)

        class Meta:
            app_label = "bench"
            db_table = "stay_payment"

    _STAY_MODELS = (
        DjStayRegion,
        DjStayDormitory,
        DjStayRoom,
        DjStayRoomAssignment,
        DjStayGuest,
        DjStayBooking,
        DjStayCharge,
        DjStayPayment,
    )
    return _STAY_MODELS


class DjangoStayMixin(DjangoWorkflowMixin):
    async def clear_stay_graph(self) -> None:
        models_tuple = build_django_stay_models()
        with transaction.atomic():
            for model in reversed(models_tuple):
                model.objects.all().delete()

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        reg_m, dorm_m, room_m, asn_m, guest_m, bk_m, ch_m, pm_m = build_django_stay_models()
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
                        room_number=r.room_number,
                        floor=r.floor,
                    )
                    for r in dataset.rooms
                ]
            )
            guests = guest_m.objects.bulk_create(
                [guest_m(name=g.name, tier=g.tier) for g in dataset.guests]
            )
            asns = asn_m.objects.bulk_create(
                [
                    asn_m(room=rooms[a.room_idx], assigned_label=a.assigned_label)
                    for a in dataset.assignments
                ]
            )
            bks = bk_m.objects.bulk_create(
                [
                    bk_m(
                        guest=guests[b.guest_idx],
                        room_assignment=asns[b.assignment_idx],
                        reference_code=b.reference_code,
                        status=b.status,
                        nights=b.nights,
                    )
                    for b in dataset.bookings
                ]
            )
            ch_m.objects.bulk_create(
                [
                    ch_m(
                        booking=bks[c.booking_idx],
                        description=c.description,
                        amount_eur=c.amount_eur,
                    )
                    for c in dataset.charges
                ]
            )
            pm_m.objects.bulk_create(
                [
                    pm_m(
                        booking=bks[p.booking_idx],
                        method=p.method,
                        paid_eur=p.paid_eur,
                    )
                    for p in dataset.payments
                ]
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        _, _, _, _, _, bk_m, ch_m, pm_m = build_django_stay_models()
        return list(
            bk_m.objects.filter(
                status="active",
                room_assignment__room__dormitory__region__code__in=region_codes,
            )
            .select_related(
                "guest",
                "room_assignment",
                "room_assignment__room",
                "room_assignment__room__dormitory",
                "room_assignment__room__dormitory__region",
            )
            .prefetch_related(
                Prefetch("charge_rows", queryset=ch_m.objects.all(), to_attr="charges"),
                Prefetch("payment_rows", queryset=pm_m.objects.all(), to_attr="payments"),
            )
            .order_by("stay_booking_id")
        )

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        _, _, _, _, guest_m, _, _, _ = build_django_stay_models()
        return list(
            guest_m.objects.order_by("stay_guest_id").values_list("stay_guest_id", flat=True)[
                :limit
            ]
        )

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        _, _, _, _, guest_m, _, _, _ = build_django_stay_models()
        return [guest_m.objects.get(pk=gid).name for gid in ids]

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        _, _, _, _, guest_m, _, _, _ = build_django_stay_models()
        out: list[str] = []
        with transaction.atomic():
            for _layer in range(3):
                for gid in ids:
                    out.append(guest_m.objects.get(pk=gid).name)
        return out
