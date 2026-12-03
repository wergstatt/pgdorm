"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLAlchemy 2."""

from decimal import Decimal
from typing import Any

from sqlalchemy import select, update

from bench.adapters.stay_sa import (
    SaBooking,
    SaCharge,
    SaDormitory,
    SaGuest,
    SaPayment,
    SaRegion,
    SaRoom,
    SaRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class SaWorkflowMixin:
    _session_factory: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            gid = await s.scalar(select(SaGuest.guest_id).order_by(SaGuest.guest_id).limit(1))
            aid = await s.scalar(
                select(SaRoomAssignment.room_assignment_id)
                .order_by(SaRoomAssignment.room_assignment_id)
                .limit(1)
            )
            bid = await s.scalar(
                select(SaBooking.booking_id).order_by(SaBooking.booking_id).limit(1)
            )
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            guest = await s.get(SaGuest, guest_id)
            assert guest is not None
            room_row = (
                await s.execute(
                    select(SaRoom.floor, SaRoom.number)
                    .join(SaRoomAssignment, SaRoomAssignment.room_id == SaRoom.room_id)
                    .where(SaRoomAssignment.room_assignment_id == assignment_id)
                )
            ).one()
            prior_ids = (
                await s.scalars(
                    select(SaBooking.booking_id).where(SaBooking.guest_id == guest_id).limit(10)
                )
            ).all()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = SaBooking(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            s.add(bk)
            await s.flush()
            for desc, amount in charges:
                s.add(SaCharge(booking_id=bk.booking_id, description=desc, amount=amount))
            s.add(
                SaPayment(
                    booking_id=bk.booking_id,
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            )
            await s.execute(
                update(SaGuest).where(SaGuest.guest_id == guest_id).values(loyalty_tier_id=new_tier)
            )
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk = await s.get(SaBooking, booking_id)
            assert bk is not None
            asn = await s.scalar(
                select(SaRoomAssignment).where(SaRoomAssignment.booking_id == bk.booking_id)
            )
            assert asn is not None
            room = await s.get(SaRoom, asn.room_id)
            assert room is not None
            dorm = await s.get(SaDormitory, room.dormitory_id)
            assert dorm is not None
            region = await s.get(SaRegion, dorm.region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = SaCharge(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            s.add(ch)
            bk.status_id = new_status
            await s.flush()
            return int(ch.charge_id), surcharge, new_status
