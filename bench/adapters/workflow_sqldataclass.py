"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLDataclass."""

from decimal import Decimal
from typing import Any

from sqlalchemy import insert, select, update

from bench.adapters.stay_sqldataclass import (
    SdcBooking,
    SdcCharge,
    SdcDormitory,
    SdcGuest,
    SdcPayment,
    SdcRegion,
    SdcRoom,
    SdcRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class SdcWorkflowMixin:
    _engine: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._engine is not None
        tg, ta, tb = SdcGuest.__table__, SdcRoomAssignment.__table__, SdcBooking.__table__
        async with self._engine.connect() as conn:
            gid = await conn.scalar(select(tg.c.guest_id).order_by(tg.c.guest_id).limit(1))
            aid = await conn.scalar(
                select(ta.c.room_assignment_id).order_by(ta.c.room_assignment_id).limit(1)
            )
            bid = await conn.scalar(select(tb.c.booking_id).order_by(tb.c.booking_id).limit(1))
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        tg, tr, ta, tb, tc, tp = (
            SdcGuest.__table__,
            SdcRoom.__table__,
            SdcRoomAssignment.__table__,
            SdcBooking.__table__,
            SdcCharge.__table__,
            SdcPayment.__table__,
        )
        async with self._engine.begin() as conn:
            g_row = (
                (await conn.execute(select(tg).where(tg.c.guest_id == guest_id))).mappings().one()
            )
            guest = SdcGuest(**dict(g_row))
            room_row = (
                await conn.execute(
                    select(tr.c.floor, tr.c.number)
                    .join(ta, ta.c.room_id == tr.c.room_id)
                    .where(ta.c.room_assignment_id == assignment_id)
                )
            ).one()
            prior_ids = (
                await conn.scalars(
                    select(tb.c.booking_id).where(tb.c.guest_id == guest_id).limit(10)
                )
            ).all()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(room_row[0]),
                room_number=str(room_row[1]),
                loyalty_tier_id=guest.loyalty_tier_id,
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk_id = await conn.scalar(
                insert(tb)
                .values(
                    guest_id=guest_id,
                    reference_code=ref_code,
                    status_id=int(BookingStatus.CHECKED_IN),
                    nights=nights,
                )
                .returning(tb.c.booking_id)
            )
            assert bk_id is not None
            await conn.execute(
                insert(tc),
                [{"booking_id": int(bk_id), "description": d, "amount": a} for d, a in charges],
            )
            await conn.execute(
                insert(tp).values(
                    booking_id=int(bk_id),
                    payment_method_id=int(PaymentMethod.CARD),
                    amount=total_eur,
                )
            )
            await conn.execute(
                update(tg).where(tg.c.guest_id == guest_id).values(loyalty_tier_id=new_tier)
            )
            return int(bk_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._engine is not None
        tb, ta, tr, td, treg, tc = (
            SdcBooking.__table__,
            SdcRoomAssignment.__table__,
            SdcRoom.__table__,
            SdcDormitory.__table__,
            SdcRegion.__table__,
            SdcCharge.__table__,
        )
        async with self._engine.begin() as conn:
            bk_m = (
                (await conn.execute(select(tb).where(tb.c.booking_id == booking_id)))
                .mappings()
                .one()
            )
            bk = SdcBooking(**dict(bk_m))
            asn_m = (
                (await conn.execute(select(ta).where(ta.c.booking_id == bk.booking_id)))
                .mappings()
                .one()
            )
            asn = SdcRoomAssignment(**dict(asn_m))
            rm_m = (
                (await conn.execute(select(tr).where(tr.c.room_id == asn.room_id))).mappings().one()
            )
            room = SdcRoom(**dict(rm_m))
            dm_m = (
                (await conn.execute(select(td).where(td.c.dormitory_id == room.dormitory_id)))
                .mappings()
                .one()
            )
            dorm = SdcDormitory(**dict(dm_m))
            rg_m = (
                (await conn.execute(select(treg).where(treg.c.region_id == dorm.region_id)))
                .mappings()
                .one()
            )
            region = SdcRegion(**dict(rg_m))
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch_id = await conn.scalar(
                insert(tc)
                .values(
                    booking_id=booking_id,
                    description=f"escalation:{region.code}",
                    amount=surcharge,
                )
                .returning(tc.c.charge_id)
            )
            await conn.execute(
                update(tb).where(tb.c.booking_id == booking_id).values(status_id=new_status)
            )
            assert ch_id is not None
            return int(ch_id), surcharge, new_status
