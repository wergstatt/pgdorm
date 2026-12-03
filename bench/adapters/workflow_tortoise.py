"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Tortoise ORM."""

from decimal import Decimal

from tortoise.transactions import in_transaction

from bench.stay_graph import compute_checkin_billing, compute_escalation_decision
lazy from bench.adapters.stay_tortoise import (
    TStayBooking,
    TStayCharge,
    TStayDormitory,
    TStayGuest,
    TStayPayment,
    TStayRegion,
    TStayRoom,
    TStayRoomAssignment,
)


class TortoiseWorkflowMixin:
    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        g = await TStayGuest.all().order_by("stay_guest_id").first()
        a = await TStayRoomAssignment.all().order_by("stay_room_assignment_id").first()
        b = await TStayBooking.all().order_by("stay_booking_id").first()
        assert g is not None and a is not None and b is not None
        return int(g.stay_guest_id), int(a.stay_room_assignment_id), int(b.stay_booking_id)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        async with in_transaction():
            guest = await TStayGuest.get(stay_guest_id=guest_id)
            asn = await TStayRoomAssignment.get(
                stay_room_assignment_id=assignment_id
            ).select_related("room")
            prior_ids = (
                await TStayBooking.filter(guest_id=guest_id)
                .limit(10)
                .values_list("stay_booking_id", flat=True)
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=asn.room.floor,
                room_number=asn.room.room_number,
                tier=guest.tier,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = await TStayBooking.create(
                guest_id=guest_id,
                room_assignment_id=assignment_id,
                reference_code=ref_code,
                status="checked_in",
                nights=nights,
            )
            await TStayCharge.bulk_create(
                [
                    TStayCharge(booking_id=bk.stay_booking_id, description=desc, amount_eur=amt)
                    for desc, amt in charges
                ]
            )
            await TStayPayment.create(
                booking_id=bk.stay_booking_id, method="card", paid_eur=total_eur
            )
            await TStayGuest.filter(stay_guest_id=guest_id).update(tier=new_tier)
            return int(bk.stay_booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        async with in_transaction():
            bk = await TStayBooking.get(stay_booking_id=booking_id)
            asn = await TStayRoomAssignment.get(stay_room_assignment_id=bk.room_assignment_id)
            room = await TStayRoom.get(stay_room_id=asn.room_id)
            dorm = await TStayDormitory.get(stay_dormitory_id=room.dormitory_id)
            region = await TStayRegion.get(stay_region_id=dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = await TStayCharge.create(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount_eur=surcharge,
            )
            await TStayBooking.filter(stay_booking_id=booking_id).update(status=new_status)
            return int(ch.stay_charge_id), surcharge, new_status
