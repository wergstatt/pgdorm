"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Tortoise ORM."""

from decimal import Decimal

from tortoise.transactions import in_transaction

from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)
lazy from bench.adapters.stay_tortoise import (
    TBooking,
    TCharge,
    TDormitory,
    TGuest,
    TPayment,
    TRegion,
    TRoom,
    TRoomAssignment,
)


class TortoiseWorkflowMixin:
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        g = await TGuest.all().order_by("guest_id").first()
        a = await TRoomAssignment.all().order_by("room_assignment_id").first()
        b = await TBooking.all().order_by("booking_id").first()
        assert g is not None and a is not None and b is not None
        return int(g.guest_id), int(a.room_assignment_id), int(b.booking_id)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        async with in_transaction():
            guest = await TGuest.get(guest_id=guest_id)
            asn = await TRoomAssignment.get(room_assignment_id=assignment_id).select_related("room")
            prior_ids = (
                await TBooking.filter(guest_id=guest_id)
                .limit(10)
                .values_list("booking_id", flat=True)
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=asn.room.floor,
                room_number=asn.room.number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = await TBooking.create(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            await TCharge.bulk_create(
                [
                    TCharge(booking_id=bk.booking_id, description=desc, amount=amt)
                    for desc, amt in charges
                ]
            )
            await TPayment.create(
                booking_id=bk.booking_id,
                payment_method_id=int(PaymentMethod.CARD),
                amount=total_eur,
            )
            await TGuest.filter(guest_id=guest_id).update(loyalty_tier_id=new_tier)
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        async with in_transaction():
            bk = await TBooking.get(booking_id=booking_id)
            asn = await TRoomAssignment.get(booking_id=bk.booking_id)
            room = await TRoom.get(room_id=asn.room_id)
            dorm = await TDormitory.get(dormitory_id=room.dormitory_id)
            region = await TRegion.get(region_id=dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = await TCharge.create(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            await TBooking.filter(booking_id=booking_id).update(status_id=new_status)
            return int(ch.charge_id), surcharge, new_status
