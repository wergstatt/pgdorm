"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLModel."""

from decimal import Decimal
from typing import Any

from sqlalchemy import update
from sqlmodel import col, select

from bench.adapters.stay_sqlmodel import (
    SmStayBooking,
    SmStayCharge,
    SmStayDormitory,
    SmStayGuest,
    SmStayPayment,
    SmStayRegion,
    SmStayRoom,
    SmStayRoomAssignment,
)
from bench.stay_graph import compute_checkin_billing, compute_escalation_decision


class SmWorkflowMixin:
    _session_factory: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s:
            gid = await s.scalar(
                select(col(SmStayGuest.stay_guest_id))
                .order_by(col(SmStayGuest.stay_guest_id))
                .limit(1)
            )
            aid = await s.scalar(
                select(col(SmStayRoomAssignment.stay_room_assignment_id))
                .order_by(col(SmStayRoomAssignment.stay_room_assignment_id))
                .limit(1)
            )
            bid = await s.scalar(
                select(col(SmStayBooking.stay_booking_id))
                .order_by(col(SmStayBooking.stay_booking_id))
                .limit(1)
            )
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            guest = await s.get(SmStayGuest, guest_id)
            assert guest is not None
            room_row = (
                await s.execute(
                    select(col(SmStayRoom.floor), col(SmStayRoom.room_number))
                    .join(
                        SmStayRoomAssignment,
                        col(SmStayRoomAssignment.stay_room_id) == col(SmStayRoom.stay_room_id),
                    )
                    .where(col(SmStayRoomAssignment.stay_room_assignment_id) == assignment_id)
                )
            ).one()
            prior_ids = (
                await s.scalars(
                    select(col(SmStayBooking.stay_booking_id))
                    .where(col(SmStayBooking.stay_guest_id) == guest_id)
                    .limit(10)
                )
            ).all()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                tier=guest.tier,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = SmStayBooking(
                stay_guest_id=guest_id,
                stay_room_assignment_id=assignment_id,
                reference_code=ref_code,
                status="checked_in",
                nights=nights,
            )
            s.add(bk)
            await s.flush()
            assert bk.stay_booking_id is not None
            for desc, amount in charges:
                s.add(
                    SmStayCharge(
                        stay_booking_id=bk.stay_booking_id, description=desc, amount_eur=amount
                    )
                )
            s.add(
                SmStayPayment(stay_booking_id=bk.stay_booking_id, method="card", paid_eur=total_eur)
            )
            await s.execute(
                update(SmStayGuest)
                .where(col(SmStayGuest.stay_guest_id) == guest_id)
                .values(tier=new_tier)
            )
            return int(bk.stay_booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk = await s.get(SmStayBooking, booking_id)
            assert bk is not None
            asn = await s.get(SmStayRoomAssignment, bk.stay_room_assignment_id)
            assert asn is not None
            room = await s.get(SmStayRoom, asn.stay_room_id)
            assert room is not None
            dorm = await s.get(SmStayDormitory, room.stay_dormitory_id)
            assert dorm is not None
            region = await s.get(SmStayRegion, dorm.stay_region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = SmStayCharge(
                stay_booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount_eur=surcharge,
            )
            s.add(ch)
            bk.status = new_status
            await s.flush()
            assert ch.stay_charge_id is not None
            return int(ch.stay_charge_id), surcharge, new_status
