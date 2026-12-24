"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Oxyde."""

from decimal import Decimal

from oxyde import atomic

from bench.adapters.stay_oxyde import (
    OxBooking,
    OxCharge,
    OxDormitory,
    OxGuest,
    OxPayment,
    OxRegion,
    OxRoom,
    OxRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class OxWorkflowMixin:
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        guest_ids = await (
            OxGuest.objects.order_by("guest_id").limit(1).values_list("guest_id", flat=True).all()
        )
        asn_ids = await (
            OxRoomAssignment.objects.order_by("room_assignment_id")
            .limit(1)
            .values_list("room_assignment_id", flat=True)
            .all()
        )
        bk_ids = await (
            OxBooking.objects.order_by("booking_id")
            .limit(1)
            .values_list("booking_id", flat=True)
            .all()
        )
        return int(guest_ids[0]), int(asn_ids[0]), int(bk_ids[0])

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        async with atomic():
            guest = await OxGuest.objects.get(guest_id=guest_id)
            asn = await (
                OxRoomAssignment.objects.join("room").filter(room_assignment_id=assignment_id).get()
            )
            assert asn.room is not None
            prior_ids = await (
                OxBooking.objects.filter(guest_id=guest_id)
                .limit(10)
                .values_list("booking_id", flat=True)
                .all()
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(asn.room.floor),
                room_number=str(asn.room.number),
                loyalty_tier_id=int(guest.loyalty_tier_id),
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = await OxBooking.objects.create(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            assert bk.booking_id is not None
            await OxCharge.objects.bulk_create(
                [
                    {"booking_id": bk.booking_id, "description": desc, "amount": amount}
                    for desc, amount in charges
                ]
            )
            await OxPayment.objects.create(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
            await OxGuest.objects.filter(guest_id=guest_id).update(loyalty_tier_id=new_tier)
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        async with atomic():
            bk = await OxBooking.objects.get(booking_id=booking_id)
            asn = await OxRoomAssignment.objects.filter(booking_id=bk.booking_id).first()
            assert asn is not None
            room = await OxRoom.objects.get(room_id=asn.room_id)
            dorm = await OxDormitory.objects.get(dormitory_id=room.dormitory_id)
            region = await OxRegion.objects.get(region_id=dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=int(room.floor), nights=int(bk.nights)
            )
            ch = await OxCharge.objects.create(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            await OxBooking.objects.filter(booking_id=booking_id).update(status_id=new_status)
            assert ch.charge_id is not None
            return int(ch.charge_id), surcharge, new_status
