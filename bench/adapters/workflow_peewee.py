"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Peewee ORM."""

from decimal import Decimal
from typing import Any

from bench.stay_graph import compute_checkin_billing, compute_escalation_decision


class PeeweeWorkflowMixin:
    _db: Any
    _stay_models: tuple[Any, ...]

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        _, _, _, asn_m, guest_m, bk_m, _, _ = self._stay_models
        g = guest_m.select(guest_m.stay_guest_id).order_by(guest_m.stay_guest_id).get()
        a = (
            asn_m.select(asn_m.stay_room_assignment_id)
            .order_by(asn_m.stay_room_assignment_id)
            .get()
        )
        b = bk_m.select(bk_m.stay_booking_id).order_by(bk_m.stay_booking_id).get()
        return int(g.stay_guest_id), int(a.stay_room_assignment_id), int(b.stay_booking_id)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._db is not None
        _, _, room_m, asn_m, guest_m, bk_m, ch_m, pm_m = self._stay_models
        with self._db.atomic():
            guest = guest_m.get_by_id(guest_id)
            asn = (
                asn_m.select(asn_m, room_m)
                .join(room_m)
                .where(asn_m.stay_room_assignment_id == assignment_id)
                .get()
            )
            prior_ids = list(
                bk_m.select(bk_m.stay_booking_id).where(bk_m.guest == guest_id).limit(10).tuples()
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(asn.room.floor),
                room_number=str(asn.room.room_number),
                tier=str(guest.tier),
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = bk_m.create(
                guest=guest_id,
                room_assignment=assignment_id,
                reference_code=ref_code,
                status="checked_in",
                nights=nights,
            )
            ch_m.insert_many(
                [
                    {"booking": bk.stay_booking_id, "description": desc, "amount_eur": amt}
                    for desc, amt in charges
                ]
            ).execute()
            pm_m.create(booking=bk.stay_booking_id, method="card", paid_eur=total_eur)
            guest_m.update(tier=new_tier).where(guest_m.stay_guest_id == guest_id).execute()
            return int(bk.stay_booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, str]:
        assert self._db is not None
        reg_m, dorm_m, room_m, asn_m, _, bk_m, ch_m, _ = self._stay_models
        with self._db.atomic():
            bk = bk_m.get_by_id(booking_id)
            asn = asn_m.get_by_id(bk.stay_room_assignment_id)
            room = room_m.get_by_id(asn.stay_room_id)
            dorm = dorm_m.get_by_id(room.stay_dormitory_id)
            region = reg_m.get_by_id(dorm.stay_region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
            )
            ch = ch_m.create(
                booking=booking_id,
                description=f"escalation:{region.code}",
                amount_eur=surcharge,
            )
            bk_m.update(status=new_status).where(bk_m.stay_booking_id == booking_id).execute()
            return int(ch.stay_charge_id), surcharge, new_status
