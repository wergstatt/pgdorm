"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLDataclass."""

from decimal import Decimal

from sqlalchemy import Engine, insert, select, update

from bench.adapters.sqldataclass_models import (
    SdDormitory,
    SdGuest,
    SdRegion,
    SdRoom,
    SdRoomAssignment,
    SdStayBooking,
    SdStayCharge,
    SdStayPayment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class SdWorkflowMixin:
    _engine: Engine | None

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._engine is not None
        g_t = SdGuest.__table__
        a_t = SdRoomAssignment.__table__
        b_t = SdStayBooking.__table__
        with self._engine.connect() as conn:
            gid = conn.execute(
                select(g_t.c.guest_id).order_by(g_t.c.guest_id).limit(1)
            ).scalar_one()
            aid = conn.execute(
                select(a_t.c.room_assignment_id).order_by(a_t.c.room_assignment_id).limit(1)
            ).scalar_one()
            bid = conn.execute(
                select(b_t.c.booking_id).order_by(b_t.c.booking_id).limit(1)
            ).scalar_one()
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        g_t = SdGuest.__table__
        a_t = SdRoomAssignment.__table__
        r_t = SdRoom.__table__
        b_t = SdStayBooking.__table__
        c_t = SdStayCharge.__table__
        p_t = SdStayPayment.__table__
        with self._engine.begin() as conn:
            guest = SdGuest.load_all(conn, where=g_t.c.guest_id == guest_id)[0]
            room_row = conn.execute(
                select(r_t.c.floor, r_t.c.number)
                .select_from(a_t.join(r_t, a_t.c.room_id == r_t.c.room_id))
                .where(a_t.c.room_assignment_id == assignment_id)
            ).one()
            prior_ids = (
                conn.execute(select(b_t.c.booking_id).where(b_t.c.guest_id == guest_id).limit(10))
                .scalars()
                .all()
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk_id = int(
                conn.execute(
                    insert(b_t)
                    .values(
                        guest_id=guest_id,
                        reference_code=ref_code,
                        status_id=int(BookingStatus.CHECKED_IN),
                        nights=nights,
                    )
                    .returning(b_t.c.booking_id)
                ).scalar_one()
            )
            conn.execute(
                insert(c_t),
                [
                    {"booking_id": bk_id, "description": desc, "amount": amt}
                    for desc, amt in charges
                ],
            )
            conn.execute(
                insert(p_t).values(
                    booking_id=bk_id,
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            )
            conn.execute(
                update(g_t).where(g_t.c.guest_id == guest_id).values(loyalty_tier_id=new_tier)
            )
            return bk_id, total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._engine is not None
        b_t = SdStayBooking.__table__
        a_t = SdRoomAssignment.__table__
        r_t = SdRoom.__table__
        d_t = SdDormitory.__table__
        reg_t = SdRegion.__table__
        c_t = SdStayCharge.__table__
        with self._engine.begin() as conn:
            nights = int(
                conn.execute(
                    select(b_t.c.nights).where(b_t.c.booking_id == booking_id)
                ).scalar_one()
            )
            room_id = conn.execute(
                select(a_t.c.room_id).where(a_t.c.booking_id == booking_id)
            ).scalar_one()
            room = conn.execute(
                select(r_t.c.dormitory_id, r_t.c.floor).where(r_t.c.room_id == room_id)
            ).one()
            reg_id = conn.execute(
                select(d_t.c.region_id).where(d_t.c.dormitory_id == room[0])
            ).scalar_one()
            region_code = str(
                conn.execute(select(reg_t.c.code).where(reg_t.c.region_id == reg_id)).scalar_one()
            )
            surcharge, new_status = compute_escalation_decision(
                region_code=region_code, floor=int(room[1]), nights=nights
            )
            ch_id = int(
                conn.execute(
                    insert(c_t)
                    .values(
                        booking_id=booking_id,
                        description=f"escalation:{region_code}",
                        amount=surcharge,
                    )
                    .returning(c_t.c.charge_id)
                ).scalar_one()
            )
            conn.execute(
                update(b_t).where(b_t.c.booking_id == booking_id).values(status_id=new_status)
            )
            return ch_id, surcharge, new_status
