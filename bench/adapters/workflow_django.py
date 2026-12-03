"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Django ORM."""

from decimal import Decimal

from django.db import transaction

from bench.stay_graph import compute_checkin_billing, compute_escalation_decision
lazy from bench.adapters.stay_django import build_django_stay_models


class DjangoWorkflowMixin:
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        _, _, _, asn_m, guest_m, bk_m, _, _ = build_django_stay_models()
        gid = guest_m.objects.order_by("stay_guest_id").values_list("stay_guest_id", flat=True)[0]
        aid = asn_m.objects.order_by("stay_room_assignment_id").values_list(
            "stay_room_assignment_id", flat=True
        )[0]
        bid = bk_m.objects.order_by("stay_booking_id").values_list("stay_booking_id", flat=True)[0]
        return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        _, _, _, asn_m, guest_m, bk_m, ch_m, pm_m = build_django_stay_models()
        with transaction.atomic():
            guest = guest_m.objects.get(pk=guest_id)
            asn = asn_m.objects.select_related("room").get(pk=assignment_id)
            prior_ids = list(
                bk_m.objects.filter(guest_id=guest_id).values_list("stay_booking_id", flat=True)[
                    :10
                ]
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=asn.room.floor,
                room_number=asn.room.room_number,
                tier=guest.tier,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = bk_m.objects.create(
                guest_id=guest_id,
                room_assignment_id=assignment_id,
                reference_code=ref_code,
                status="checked_in",
                nights=nights,
            )
            ch_m.objects.bulk_create(
                [ch_m(booking=bk, description=desc, amount_eur=amt) for desc, amt in charges]
            )
            pm_m.objects.create(booking=bk, method="card", paid_eur=total_eur)
            guest_m.objects.filter(pk=guest_id).update(tier=new_tier)
            return int(bk.stay_booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        reg_m, dorm_m, room_m, asn_m, _, bk_m, ch_m, _ = build_django_stay_models()
        with transaction.atomic():
            bk = bk_m.objects.get(pk=booking_id)
            asn = asn_m.objects.get(pk=bk.room_assignment_id)
            room = room_m.objects.get(pk=asn.room_id)
            dorm = dorm_m.objects.get(pk=room.dormitory_id)
            region = reg_m.objects.get(pk=dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = ch_m.objects.create(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount_eur=surcharge,
            )
            bk_m.objects.filter(pk=booking_id).update(status=new_status)
            return int(ch.stay_charge_id), surcharge, new_status
