"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Django ORM."""

from decimal import Decimal

from django.db import transaction

from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class DjangoWorkflowMixin:
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        from bench.adapters.stay_django import build_django_stay_models

        _, _, _, guest_m, bk_m, asn_m, _, _ = build_django_stay_models()
        gid = guest_m.objects.order_by("guest_id").values_list("guest_id", flat=True)[0]
        aid = asn_m.objects.order_by("room_assignment_id").values_list(
            "room_assignment_id", flat=True
        )[0]
        bid = bk_m.objects.order_by("booking_id").values_list("booking_id", flat=True)[0]
        return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        from bench.adapters.stay_django import build_django_stay_models

        _, _, _, guest_m, bk_m, asn_m, ch_m, pm_m = build_django_stay_models()
        with transaction.atomic():
            guest = guest_m.objects.get(pk=guest_id)
            asn = asn_m.objects.select_related("room").get(pk=assignment_id)
            prior_ids = list(
                bk_m.objects.filter(guest_id=guest_id).values_list("booking_id", flat=True)[:10]
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=asn.room.floor,
                room_number=asn.room.number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = bk_m.objects.create(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            ch_m.objects.bulk_create(
                [ch_m(booking=bk, description=desc, amount=amt) for desc, amt in charges]
            )
            pm_m.objects.create(
                booking=bk, payment_method_id=int(PaymentMethod.CARD), amount=total_eur
            )
            guest_m.objects.filter(pk=guest_id).update(loyalty_tier_id=new_tier)
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        from bench.adapters.stay_django import build_django_stay_models

        reg_m, dorm_m, room_m, _, bk_m, asn_m, ch_m, _ = build_django_stay_models()
        with transaction.atomic():
            bk = bk_m.objects.get(pk=booking_id)
            asn = asn_m.objects.get(booking_id=bk.booking_id)
            room = room_m.objects.get(pk=asn.room_id)
            dorm = dorm_m.objects.get(pk=room.dormitory_id)
            region = reg_m.objects.get(pk=dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = ch_m.objects.create(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            bk_m.objects.filter(pk=booking_id).update(status_id=new_status)
            return int(ch.charge_id), surcharge, new_status
