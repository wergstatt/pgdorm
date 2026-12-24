"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Iceaxe."""

from decimal import Decimal

from iceaxe import DBConnection, select, update

from bench.adapters.stay_iceaxe import (
    IxBooking,
    IxDormitory,
    IxGuest,
    IxPayment,
    IxRegion,
    IxRoom,
    IxRoomAssignment,
    IxStayCharge,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class IxWorkflowMixin:
    _conn: DBConnection | None

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._conn is not None
        gids = await self._conn.exec(select(IxGuest.guest_id).order_by(IxGuest.guest_id).limit(1))
        aids = await self._conn.exec(
            select(IxRoomAssignment.room_assignment_id)
            .order_by(IxRoomAssignment.room_assignment_id)
            .limit(1)
        )
        bids = await self._conn.exec(
            select(IxBooking.booking_id).order_by(IxBooking.booking_id).limit(1)
        )
        return int(gids[0] or 0), int(aids[0] or 0), int(bids[0] or 0)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._conn is not None
        async with self._conn.transaction():
            guest = await self._conn.get(IxGuest, guest_id)
            assert guest is not None
            room_rows = await self._conn.exec(
                select((IxRoom.floor, IxRoom.number))
                .join(IxRoomAssignment, IxRoomAssignment.room_id == IxRoom.room_id)
                .where(IxRoomAssignment.room_assignment_id == assignment_id)
            )
            floor, room_number = room_rows[0]
            prior_ids = await self._conn.exec(
                select(IxBooking.booking_id).where(IxBooking.guest_id == guest_id).limit(10)
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(floor),
                room_number=str(room_number),
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = IxBooking(
                guest_id=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            await self._conn.insert([bk])
            assert bk.booking_id is not None
            await self._conn.insert(
                [
                    IxStayCharge(booking_id=bk.booking_id, description=desc, amount=amount)
                    for desc, amount in charges
                ]
            )
            await self._conn.insert(
                [
                    IxPayment(
                        booking_id=bk.booking_id,
                        payment_method_id=int(PaymentMethod.CARD),
                        amount=total_eur,
                    )
                ]
            )
            await self._conn.exec(
                update(IxGuest)
                .set(IxGuest.loyalty_tier_id, new_tier)
                .where(IxGuest.guest_id == guest_id)
            )
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._conn is not None
        async with self._conn.transaction():
            bk = await self._conn.get(IxBooking, booking_id)
            assert bk is not None
            asn = await self._conn.exec(
                select(IxRoomAssignment).where(IxRoomAssignment.booking_id == booking_id).one()
            )
            room = await self._conn.get(IxRoom, asn.room_id)
            assert room is not None
            dorm = await self._conn.get(IxDormitory, room.dormitory_id)
            assert dorm is not None
            region = await self._conn.get(IxRegion, dorm.region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch = IxStayCharge(
                booking_id=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            await self._conn.insert([ch])
            bk.status_id = new_status
            await self._conn.update([bk])
            assert ch.charge_id is not None
            return int(ch.charge_id), surcharge, new_status
