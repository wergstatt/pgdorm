"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLDataclass."""

from decimal import Decimal

from sqlalchemy import Engine, insert, select, update

from bench.adapters.sqldataclass_models import (
    SdStayBooking,
    SdStayCharge,
    SdStayDormitory,
    SdStayGuest,
    SdStayPayment,
    SdStayRegion,
    SdStayRoom,
    SdStayRoomAssignment,
)
from bench.stay_graph import compute_checkin_billing, compute_escalation_decision


class SdWorkflowMixin:
    _engine: Engine | None

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._engine is not None
        g_t = SdStayGuest.__table__
        a_t = SdStayRoomAssignment.__table__
        b_t = SdStayBooking.__table__
        with self._engine.connect() as conn:
            gid = conn.execute(
                select(g_t.c.stay_guest_id).order_by(g_t.c.stay_guest_id).limit(1)
            ).scalar_one()
            aid = conn.execute(
                select(a_t.c.stay_room_assignment_id)
                .order_by(a_t.c.stay_room_assignment_id)
                .limit(1)
            ).scalar_one()
            bid = conn.execute(
                select(b_t.c.stay_booking_id).order_by(b_t.c.stay_booking_id).limit(1)
            ).scalar_one()
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        g_t = SdStayGuest.__table__
        a_t = SdStayRoomAssignment.__table__
        r_t = SdStayRoom.__table__
        b_t = SdStayBooking.__table__
        c_t = SdStayCharge.__table__
        p_t = SdStayPayment.__table__
        with self._engine.begin() as conn:
            guest = SdStayGuest.load_all(conn, where=g_t.c.stay_guest_id == guest_id)[0]
            room_row = conn.execute(
                select(r_t.c.floor, r_t.c.room_number)
                .select_from(a_t.join(r_t, a_t.c.stay_room_id == r_t.c.stay_room_id))
                .where(a_t.c.stay_room_assignment_id == assignment_id)
            ).one()
            prior_ids = (
                conn.execute(
                    select(b_t.c.stay_booking_id).where(b_t.c.stay_guest_id == guest_id).limit(10)
                )
                .scalars()
                .all()
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                tier=guest.tier,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk_id = int(
                conn.execute(
                    insert(b_t)
                    .values(
                        stay_guest_id=guest_id,
                        stay_room_assignment_id=assignment_id,
                        reference_code=ref_code,
                        status="checked_in",
                        nights=nights,
                    )
                    .returning(b_t.c.stay_booking_id)
                ).scalar_one()
            )
            conn.execute(
                insert(c_t),
                [
                    {"stay_booking_id": bk_id, "description": desc, "amount_eur": amt}
                    for desc, amt in charges
                ],
            )
            conn.execute(
                insert(p_t).values(stay_booking_id=bk_id, method="card", paid_eur=total_eur)
            )
            conn.execute(update(g_t).where(g_t.c.stay_guest_id == guest_id).values(tier=new_tier))
            return bk_id, total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        assert self._engine is not None
        b_t = SdStayBooking.__table__
        a_t = SdStayRoomAssignment.__table__
        r_t = SdStayRoom.__table__
        d_t = SdStayDormitory.__table__
        reg_t = SdStayRegion.__table__
        c_t = SdStayCharge.__table__
        with self._engine.begin() as conn:
            bk = conn.execute(
                select(b_t.c.stay_room_assignment_id, b_t.c.nights).where(
                    b_t.c.stay_booking_id == booking_id
                )
            ).one()
            room_id = conn.execute(
                select(a_t.c.stay_room_id).where(a_t.c.stay_room_assignment_id == bk[0])
            ).scalar_one()
            room = conn.execute(
                select(r_t.c.stay_dormitory_id, r_t.c.floor).where(r_t.c.stay_room_id == room_id)
            ).one()
            reg_id = conn.execute(
                select(d_t.c.stay_region_id).where(d_t.c.stay_dormitory_id == room[0])
            ).scalar_one()
            region_code = str(
                conn.execute(
                    select(reg_t.c.code).where(reg_t.c.stay_region_id == reg_id)
                ).scalar_one()
            )
            surcharge, new_status = compute_escalation_decision(
                region_code=region_code, floor=int(room[1]), nights=int(bk[1])
            )
            ch_id = int(
                conn.execute(
                    insert(c_t)
                    .values(
                        stay_booking_id=booking_id,
                        description=f"escalation:{region_code}",
                        amount_eur=surcharge,
                    )
                    .returning(c_t.c.stay_charge_id)
                ).scalar_one()
            )
            conn.execute(
                update(b_t).where(b_t.c.stay_booking_id == booking_id).values(status=new_status)
            )
            return ch_id, surcharge, new_status
