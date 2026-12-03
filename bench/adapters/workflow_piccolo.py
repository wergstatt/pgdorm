"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Piccolo ORM."""

from decimal import Decimal
from typing import Any

from bench.stay_graph import compute_checkin_billing, compute_escalation_decision


class PiccoloWorkflowMixin:
    _stay_tables: tuple[Any, ...]

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        _, _, _, asn_t, guest_t, bk_t, _, _ = self._stay_tables
        g = await guest_t.select(guest_t.stay_guest_id).order_by(guest_t.stay_guest_id).first()
        a = (
            await asn_t.select(asn_t.stay_room_assignment_id)
            .order_by(asn_t.stay_room_assignment_id)
            .first()
        )
        b = await bk_t.select(bk_t.stay_booking_id).order_by(bk_t.stay_booking_id).first()
        assert g is not None and a is not None and b is not None
        return (
            int(g["stay_guest_id"]),
            int(a["stay_room_assignment_id"]),
            int(b["stay_booking_id"]),
        )

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        _, _, _, asn_t, guest_t, bk_t, ch_t, pm_t = self._stay_tables
        async with guest_t._meta.db.transaction():
            guest = await guest_t.objects().where(guest_t.stay_guest_id == guest_id).first()
            assert guest is not None
            asn = (
                await asn_t.objects(asn_t.room)
                .where(asn_t.stay_room_assignment_id == assignment_id)
                .first()
            )
            assert asn is not None
            prior_rows = (
                await bk_t.select(bk_t.stay_booking_id).where(bk_t.guest == guest_id).limit(10)
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(asn.room.floor),
                room_number=str(asn.room.room_number),
                tier=str(guest.tier),
                prior_count=len(prior_rows),
                nights=nights,
            )
            bk_rows = await bk_t.insert(
                bk_t(
                    guest=guest_id,
                    room_assignment=assignment_id,
                    reference_code=ref_code,
                    status="checked_in",
                    nights=nights,
                )
            ).returning(bk_t.stay_booking_id)
            bk_id = int(bk_rows[0]["stay_booking_id"])
            await ch_t.insert(
                *[ch_t(booking=bk_id, description=desc, amount_eur=amt) for desc, amt in charges]
            )
            await pm_t.insert(pm_t(booking=bk_id, method="card", paid_eur=total_eur))
            await guest_t.update({guest_t.tier: new_tier}).where(guest_t.stay_guest_id == guest_id)
            return bk_id, total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        reg_t, dorm_t, room_t, asn_t, _, bk_t, ch_t, _ = self._stay_tables
        async with bk_t._meta.db.transaction():
            bk = await bk_t.objects().where(bk_t.stay_booking_id == booking_id).first()
            assert bk is not None
            asn = (
                await asn_t.objects()
                .where(asn_t.stay_room_assignment_id == bk.room_assignment)
                .first()
            )
            assert asn is not None
            room = await room_t.objects().where(room_t.stay_room_id == asn.room).first()
            assert room is not None
            dorm = await dorm_t.objects().where(dorm_t.stay_dormitory_id == room.dormitory).first()
            assert dorm is not None
            region = await reg_t.objects().where(reg_t.stay_region_id == dorm.region).first()
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
            )
            ch_rows = await ch_t.insert(
                ch_t(
                    booking=booking_id,
                    description=f"escalation:{region.code}",
                    amount_eur=surcharge,
                )
            ).returning(ch_t.stay_charge_id)
            await bk_t.update({bk_t.status: new_status}).where(bk_t.stay_booking_id == booking_id)
            return int(ch_rows[0]["stay_charge_id"]), surcharge, new_status
