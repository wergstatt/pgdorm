"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for pgdorm."""

from decimal import Decimal

import pgdorm as pg
from bench.adapters.stay_pgdorm import (
    StayBooking,
    StayCharge,
    StayDormitory,
    StayGuest,
    StayPayment,
    StayRegion,
    StayRoom,
    StayRoomAssignment,
)
from bench.stay_graph import compute_checkin_billing, compute_escalation_decision

_PREP_WF_GUEST = pg.prepare(
    pg.select(StayGuest).where(StayGuest.stay_guest_id == pg.param("gid", int))
)
_PREP_WF_ROOM = pg.prepare(
    pg.select(StayRoomAssignment)
    .join(StayRoom)
    .columns(StayRoom.floor, StayRoom.room_number)
    .where(StayRoomAssignment.stay_room_assignment_id == pg.param("aid", int))
)
_PREP_WF_PRIOR = pg.prepare(
    pg.select(StayBooking)
    .columns(StayBooking.stay_booking_id)
    .where(StayBooking.stay_guest_id == pg.param("gid", int))
    .limit(10)
)
_PREP_WF_BOOKING = pg.prepare(
    lambda gid, aid, ref, nights: (
        pg.insert(StayBooking)
        .values(
            StayBooking(
                stay_guest_id=gid,
                stay_room_assignment_id=aid,
                reference_code=ref,
                status="checked_in",
                nights=nights,
            )
        )
        .returning(StayBooking.stay_booking_id)
    )
)
_PREP_WF_CHARGE = pg.prepare(
    lambda desc, amount: pg.insert(StayCharge).values(
        StayCharge(
            stay_booking_id=pg.currval(StayBooking.stay_booking_id),
            description=desc,
            amount_eur=amount,
        )
    )
)
_PREP_WF_PAYMENT = pg.prepare(
    lambda amount: pg.insert(StayPayment).values(
        StayPayment(
            stay_booking_id=pg.currval(StayBooking.stay_booking_id),
            method="card",
            paid_eur=amount,
        )
    )
)
_PREP_WF_TIER = pg.prepare(
    pg.update(StayGuest)
    .set(tier=pg.param("tier", str))
    .where(StayGuest.stay_guest_id == pg.param("gid", int))
)


class PgdormWorkflowMixin:
    _pool: pg.Pool | None

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._pool is not None
        async with self._pool.pipeline() as pipe:
            h_g = pipe.add(
                pg.select(StayGuest)
                .columns(StayGuest.stay_guest_id)
                .order_by(StayGuest.stay_guest_id.asc())
                .limit(1)
            )
            h_a = pipe.add(
                pg.select(StayRoomAssignment)
                .columns(StayRoomAssignment.stay_room_assignment_id)
                .order_by(StayRoomAssignment.stay_room_assignment_id.asc())
                .limit(1)
            )
            h_b = pipe.add(
                pg.select(StayBooking)
                .columns(StayBooking.stay_booking_id)
                .order_by(StayBooking.stay_booking_id.asc())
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
                h_guest = read_pipe.add(
                    pg.select(StayGuest).where(StayGuest.stay_guest_id == guest_id)
                )
                h_room = read_pipe.add(
                    pg.select(StayRoomAssignment)
                    .join(StayRoom)
                    .columns(StayRoom.floor, StayRoom.room_number)
                    .where(StayRoomAssignment.stay_room_assignment_id == assignment_id)
                )
                h_prior = read_pipe.add(
                    pg.select(StayBooking)
                    .columns(StayBooking.stay_booking_id)
                    .where(StayBooking.stay_guest_id == guest_id)
                    .limit(10)
                )
            guest = h_guest.one()
            floor, room_number = h_room.one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=floor,
                room_number=room_number,
                tier=guest.tier,
                prior_count=len(h_prior.all()),
                nights=nights,
            )

            # Wave 2 (1 RTT): INSERT booking + 3 charges + payment + UPDATE guest + COMMIT.
            async with tx.pipeline(commit=True) as write_pipe:
                h_bk = write_pipe.add(
                    pg.insert(StayBooking)
                    .values(
                        StayBooking(
                            stay_guest_id=guest_id,
                            stay_room_assignment_id=assignment_id,
                            reference_code=ref_code,
                            status="checked_in",
                            nights=nights,
                        )
                    )
                    .returning(StayBooking.stay_booking_id)
                )
                for desc, amount in charges:
                    write_pipe.add(
                        pg.insert(StayCharge).values(
                            StayCharge(
                                stay_booking_id=pg.currval(StayBooking.stay_booking_id),
                                description=desc,
                                amount_eur=amount,
                            )
                        )
                    )
                write_pipe.add(
                    pg.insert(StayPayment).values(
                        StayPayment(
                            stay_booking_id=pg.currval(StayBooking.stay_booking_id),
                            method="card",
                            paid_eur=total_eur,
                        )
                    )
                )
                write_pipe.add(
                    pg.update(StayGuest)
                    .set(tier=new_tier)
                    .where(StayGuest.stay_guest_id == guest_id)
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
                tier=guest.tier,
                prior_count=len(h_prior.all()),
                nights=nights,
            )
            async with tx.pipeline(commit=True) as write_pipe:
                h_bk = write_pipe.add(
                    _PREP_WF_BOOKING.bind(
                        gid=guest_id, aid=assignment_id, ref=ref_code, nights=nights
                    )
                )
                for desc, amount in charges:
                    write_pipe.add(_PREP_WF_CHARGE.bind(desc=desc, amount=amount))
                write_pipe.add(_PREP_WF_PAYMENT.bind(amount=total_eur))
                write_pipe.add(_PREP_WF_TIER.bind(tier=new_tier, gid=guest_id))
        return h_bk.one()[0], total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            # 5 strictly data-dependent hops — each query needs the FK from the previous row.
            bk = await tx.one(
                pg.select(StayBooking).where(StayBooking.stay_booking_id == booking_id)
            )
            asn = await tx.one(
                pg.select(StayRoomAssignment).where(
                    StayRoomAssignment.stay_room_assignment_id == bk.stay_room_assignment_id
                )
            )
            room = await tx.one(
                pg.select(StayRoom).where(StayRoom.stay_room_id == asn.stay_room_id)
            )
            dorm = await tx.one(
                pg.select(StayDormitory).where(
                    StayDormitory.stay_dormitory_id == room.stay_dormitory_id
                )
            )
            region = await tx.one(
                pg.select(StayRegion).where(StayRegion.stay_region_id == dorm.stay_region_id)
            )
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            # Final write wave: INSERT escalation charge + UPDATE booking status + COMMIT (1 RTT).
            async with tx.pipeline(commit=True) as pipe:
                h_ch = pipe.add(
                    pg.insert(StayCharge)
                    .values(
                        StayCharge(
                            stay_booking_id=booking_id,
                            description=f"escalation:{region.code}",
                            amount_eur=surcharge,
                        )
                    )
                    .returning(StayCharge.stay_charge_id)
                )
                pipe.add(
                    pg.update(StayBooking)
                    .set(status=new_status)
                    .where(StayBooking.stay_booking_id == booking_id)
                )
        return h_ch.one()[0], surcharge, new_status
