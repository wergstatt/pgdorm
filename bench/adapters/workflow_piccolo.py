"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Piccolo ORM."""

from decimal import Decimal
from typing import Any

from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class PiccoloWorkflowMixin:
    _stay_tables: tuple[Any, ...]

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        _, _, _, guest_t, bk_t, asn_t, _, _ = self._stay_tables
        g = await guest_t.select(guest_t.guest_id).order_by(guest_t.guest_id).first()
        a = await asn_t.select(asn_t.room_assignment_id).order_by(asn_t.room_assignment_id).first()
        b = await bk_t.select(bk_t.booking_id).order_by(bk_t.booking_id).first()
        assert g is not None and a is not None and b is not None
        return (
            int(g["guest_id"]),
            int(a["room_assignment_id"]),
            int(b["booking_id"]),
        )

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        _, _, _, guest_t, bk_t, asn_t, ch_t, pm_t = self._stay_tables
        async with guest_t._meta.db.transaction():
            guest = await guest_t.objects().where(guest_t.guest_id == guest_id).first()
            assert guest is not None
            asn = (
                await asn_t.objects(asn_t.room)
                .where(asn_t.room_assignment_id == assignment_id)
                .first()
            )
            assert asn is not None
            prior_rows = await bk_t.select(bk_t.booking_id).where(bk_t.guest == guest_id).limit(10)
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(asn.room.floor),
                room_number=str(asn.room.number),
                loyalty_tier_id=int(guest.loyalty_tier_id),
                prior_count=len(prior_rows),
                nights=nights,
            )
            bk_rows = await bk_t.insert(
                bk_t(
                    guest=guest_id,
                    reference_code=ref_code,
                    status_id=int(BookingStatus.CHECKED_IN),
                    nights=nights,
                )
            ).returning(bk_t.booking_id)
            bk_id = int(bk_rows[0]["booking_id"])
            await ch_t.insert(
                *[ch_t(booking=bk_id, description=desc, amount=amt) for desc, amt in charges]
            )
            await pm_t.insert(
                pm_t(booking=bk_id, payment_method_id=int(PaymentMethod.CARD), amount=total_eur)
            )
            await guest_t.update({guest_t.loyalty_tier_id: new_tier}).where(
                guest_t.guest_id == guest_id
            )
            return bk_id, total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        reg_t, dorm_t, room_t, _, bk_t, asn_t, ch_t, _ = self._stay_tables
        async with bk_t._meta.db.transaction():
            bk = await bk_t.objects().where(bk_t.booking_id == booking_id).first()
            assert bk is not None
            asn = await asn_t.objects().where(asn_t.booking == bk.booking_id).first()
            assert asn is not None
            room = await room_t.objects().where(room_t.room_id == asn.room).first()
            assert room is not None
            dorm = await dorm_t.objects().where(dorm_t.dormitory_id == room.dormitory).first()
            assert dorm is not None
            region = await reg_t.objects().where(reg_t.region_id == dorm.region).first()
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
            )
            ch_rows = await ch_t.insert(
                ch_t(
                    booking=booking_id,
                    description=f"escalation:{region.code}",
                    amount=surcharge,
                )
            ).returning(ch_t.charge_id)
            await bk_t.update({bk_t.status_id: new_status}).where(bk_t.booking_id == booking_id)
            return int(ch_rows[0]["charge_id"]), surcharge, new_status
