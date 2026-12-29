"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for pgdorm."""

from decimal import Decimal

import pgdorm as pgd
from bench.adapters.stay_pgdorm import (
    Booking,
    Charge,
    Dormitory,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)

_PREP_WF_GUEST = pgd.prepare(pgd.select(Guest).where(Guest.guest_id == pgd.param("gid", int)))
_PREP_WF_ROOM = pgd.prepare(
    pgd.select(RoomAssignment)
    .join(Room)
    .columns(Room.floor, Room.number)
    .where(RoomAssignment.room_assignment_id == pgd.param("aid", int))
)
_PREP_WF_PRIOR = pgd.prepare(
    pgd.select(Booking)
    .columns(Booking.booking_id)
    .where(Booking.guest_id == pgd.param("gid", int))
    .limit(10, allow_unordered=True, reason="bounded count of up to 10 prior bookings")
)
_PREP_WF_BOOKING = pgd.prepare(
    lambda gid, ref, nights: (
        pgd.insert(Booking)
        .values(
            Booking(
                guest_id=gid,
                reference_code=ref,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
        )
        .returning(Booking.booking_id)
    )
)
_PREP_WF_CHARGE = pgd.prepare(
    lambda desc, amount: pgd.insert(Charge).values(
        Charge(
            booking_id=pgd.fn.currval(Booking.booking_id),
            description=desc,
            amount=amount,
        )
    )
)
_PREP_WF_PAYMENT = pgd.prepare(
    lambda amount: pgd.insert(Payment).values(
        Payment(
            booking_id=pgd.fn.currval(Booking.booking_id),
            payment_method_id=int(PaymentMethod.CARD),
            amount=amount,
        )
    )
)
_PREP_WF_TIER = pgd.prepare(
    pgd.update(Guest)
    .set(loyalty_tier_id=pgd.param("tier", int))
    .where(Guest.guest_id == pgd.param("gid", int))
)
_PREP_ESC_BOOKING = pgd.prepare(
    pgd.select(Booking).where(Booking.booking_id == pgd.param("bid", int))
)
_PREP_ESC_ASSIGN = pgd.prepare(
    pgd.select(RoomAssignment).where(RoomAssignment.booking_id == pgd.param("bid", int))
)
_PREP_ESC_ROOM = pgd.prepare(pgd.select(Room).where(Room.room_id == pgd.param("rid", int)))
_PREP_ESC_DORM = pgd.prepare(
    pgd.select(Dormitory).where(Dormitory.dormitory_id == pgd.param("did", int))
)
_PREP_ESC_REGION = pgd.prepare(
    pgd.select(Region).where(Region.region_id == pgd.param("reg_id", int))
)
_PREP_ESC_CHARGE = pgd.prepare(
    lambda bid, desc, amount: (
        pgd.insert(Charge)
        .values(Charge(booking_id=bid, description=desc, amount=amount))
        .returning(Charge.charge_id)
    )
)
_PREP_ESC_STATUS = pgd.prepare(
    pgd.update(Booking)
    .set(status_id=pgd.param("status_id", int))
    .where(Booking.booking_id == pgd.param("bid", int))
)


class PgdormWorkflowMixin:
    _pool: pgd.Pool | None

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._pool is not None
        async with self._pool.pipeline() as pipe:
            h_g = pipe.add(
                pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()).limit(1)
            )
            h_a = pipe.add(
                pgd.select(RoomAssignment)
                .columns(RoomAssignment.room_assignment_id)
                .order_by(RoomAssignment.room_assignment_id.asc())
                .limit(1)
            )
            h_b = pipe.add(
                pgd.select(Booking)
                .columns(Booking.booking_id)
                .order_by(Booking.booking_id.asc())
                .limit(1)
            )
        return h_g.one()[0], h_a.one()[0], h_b.one()[0]

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            # Wave 1 (1 RTT): lazy BEGIN + 3 independent reads fused into one Sync.
            async with tx.pipeline() as read_pipe:
                h_guest = read_pipe.add(pgd.select(Guest).where(Guest.guest_id == guest_id))
                h_room = read_pipe.add(
                    pgd.select(RoomAssignment)
                    .join(Room)
                    .columns(Room.floor, Room.number)
                    .where(RoomAssignment.room_assignment_id == assignment_id)
                )
                h_prior = read_pipe.add(
                    pgd.select(Booking)
                    .columns(Booking.booking_id)
                    .where(Booking.guest_id == guest_id)
                    .limit(10, allow_unordered=True, reason="bounded count of up to 10 prior rows")
                )
            guest = h_guest.one()
            floor, room_number = h_room.one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=floor,
                room_number=room_number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(h_prior.all()),
                nights=nights,
            )

            # Wave 2 (1 RTT): INSERT booking + 3 charges + payment + UPDATE guest + COMMIT.
            async with tx.pipeline(commit=True) as write_pipe:
                h_bk = write_pipe.add(
                    pgd.insert(Booking)
                    .values(
                        Booking(
                            guest_id=guest_id,
                            reference_code=ref_code,
                            status_id=int(BookingStatus.CHECKED_IN),
                            nights=nights,
                        )
                    )
                    .returning(Booking.booking_id)
                )
                for desc, amount in charges:
                    write_pipe.add(
                        pgd.insert(Charge).values(
                            Charge(
                                booking_id=pgd.fn.currval(Booking.booking_id),
                                description=desc,
                                amount=amount,
                            )
                        )
                    )
                write_pipe.add(
                    pgd.insert(Payment).values(
                        Payment(
                            booking_id=pgd.fn.currval(Booking.booking_id),
                            payment_method_id=int(PaymentMethod.CARD),
                            amount=total_eur,
                        )
                    )
                )
                write_pipe.add(
                    pgd.update(Guest)
                    .set(loyalty_tier_id=new_tier)
                    .where(Guest.guest_id == guest_id)
                )
        return h_bk.one()[0], total_eur

    async def workflow_checkin_prepared(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            async with tx.pipeline() as read_pipe:
                h_guest = read_pipe.add(_PREP_WF_GUEST.bind(gid=guest_id))
                h_room = read_pipe.add(_PREP_WF_ROOM.bind(aid=assignment_id))
                h_prior = read_pipe.add(_PREP_WF_PRIOR.bind(gid=guest_id))
            guest = h_guest.one()
            floor, room_number = h_room.one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=floor,
                room_number=room_number,
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(h_prior.all()),
                nights=nights,
            )
            async with tx.pipeline(commit=True) as write_pipe:
                h_bk = write_pipe.add(
                    _PREP_WF_BOOKING.bind(gid=guest_id, ref=ref_code, nights=nights)
                )
                for desc, amount in charges:
                    write_pipe.add(_PREP_WF_CHARGE.bind(desc=desc, amount=amount))
                write_pipe.add(_PREP_WF_PAYMENT.bind(amount=total_eur))
                write_pipe.add(_PREP_WF_TIER.bind(tier=new_tier, gid=guest_id))
        return h_bk.one()[0], total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            # 5 strictly data-dependent hops — each query needs the FK from the previous row.
            bk = await tx.one(_PREP_ESC_BOOKING.bind(bid=booking_id))
            asn = await tx.one(_PREP_ESC_ASSIGN.bind(bid=bk.booking_id))
            room = await tx.one(_PREP_ESC_ROOM.bind(rid=asn.room_id))
            dorm = await tx.one(_PREP_ESC_DORM.bind(did=room.dormitory_id))
            region = await tx.one(_PREP_ESC_REGION.bind(reg_id=dorm.region_id))
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            # Final write wave: INSERT escalation charge + UPDATE booking status + COMMIT (1 RTT).
            async with tx.pipeline(commit=True) as pipe:
                h_ch = pipe.add(
                    _PREP_ESC_CHARGE.bind(
                        bid=booking_id, desc=f"escalation:{region.code}", amount=surcharge
                    )
                )
                pipe.add(_PREP_ESC_STATUS.bind(status_id=new_status, bid=booking_id))
        return h_ch.one()[0], surcharge, new_status
