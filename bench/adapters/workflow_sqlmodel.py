"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLModel."""

from decimal import Decimal
from typing import Any

from sqlalchemy import update
from sqlmodel import col, select

from bench.adapters.stay_sqlmodel import (
    SmBooking,
    SmCharge,
    SmDormitory,
    SmGuest,
    SmPayment,
    SmRegion,
    SmRoom,
    SmRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class SmWorkflowMixin:
    _session_factory: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            gid = await s.scalar(
                select(col(SmGuest.guest_id)).order_by(col(SmGuest.guest_id)).limit(1)
            )
            aid = await s.scalar(
                select(col(SmRoomAssignment.room_assignment_id))
                .order_by(col(SmRoomAssignment.room_assignment_id))
                .limit(1)
            )
            bid = await s.scalar(
                select(col(SmBooking.booking_id)).order_by(col(SmBooking.booking_id)).limit(1)
            )
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            guest = await s.get(SmGuest, guest_id)
            assert guest is not None
            room_row = (
                await s.execute(
                    select(col(SmRoom.floor), col(SmRoom.number))
                    .join(SmRoomAssignment, col(SmRoomAssignment.room_id) == col(SmRoom.room_id))
                    .where(col(SmRoomAssignment.room_assignment_id) == assignment_id)
                )
            ).one()
            prior_ids = (
                await s.scalars(
                    select(col(SmBooking.booking_id))
                    .where(col(SmBooking.guest_id) == guest_id)
                    .limit(10)
                )
            ).all()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = SmBooking(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            s.add(bk)
            await s.flush()
            assert bk.booking_id is not None
            for desc, amount in charges:
                s.add(SmCharge(booking_id=bk.booking_id, description=desc, amount=amount))
            s.add(
                SmPayment(
                    booking_id=bk.booking_id,
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            )
            await s.execute(
                update(SmGuest)
                .where(col(SmGuest.guest_id) == guest_id)
                .values(loyalty_tier_id=new_tier)
            )
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk = await s.get(SmBooking, booking_id)
            assert bk is not None
            asn = await s.scalar(
                select(SmRoomAssignment).where(col(SmRoomAssignment.booking_id) == bk.booking_id)
            )
            assert asn is not None
            room = await s.get(SmRoom, asn.room_id)
            assert room is not None
            dorm = await s.get(SmDormitory, room.dormitory_id)
            assert dorm is not None
            region = await s.get(SmRegion, dorm.region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = SmCharge(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            s.add(ch)
            bk.status_id = new_status
            await s.flush()
            assert ch.charge_id is not None
            return int(ch.charge_id), surcharge, new_status
