"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for Peewee ORM."""

from decimal import Decimal
from typing import Any

from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)


class PeeweeWorkflowMixin:
    _db: Any
    _stay_models: tuple[Any, ...]

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        _, _, _, guest_m, bk_m, asn_m, _, _ = self._stay_models
        g = guest_m.select(guest_m.guest_id).order_by(guest_m.guest_id).get()
        a = asn_m.select(asn_m.room_assignment_id).order_by(asn_m.room_assignment_id).get()
        b = bk_m.select(bk_m.booking_id).order_by(bk_m.booking_id).get()
        return int(g.guest_id), int(a.room_assignment_id), int(b.booking_id)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._db is not None
        _, _, room_m, guest_m, bk_m, asn_m, ch_m, pm_m = self._stay_models
        with self._db.atomic():
            guest = guest_m.get_by_id(guest_id)
            asn = (
                asn_m.select(asn_m, room_m)
                .join(room_m)
                .where(asn_m.room_assignment_id == assignment_id)
                .get()
            )
            prior_ids = list(
                bk_m.select(bk_m.booking_id).where(bk_m.guest == guest_id).limit(10).tuples()
            )
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(asn.room.floor),
                room_number=str(asn.room.number),
                loyalty_tier_id=int(guest.loyalty_tier_id),
                prior_count=len(prior_ids),
                nights=nights,
            )
            bk = bk_m.create(
                guest=guest_id,
                reference_code=ref_code,
                status_id=int(BookingStatus.CHECKED_IN),
                nights=nights,
            )
            ch_m.insert_many(
                [
                    {"booking": bk.booking_id, "description": desc, "amount": amt}
                    for desc, amt in charges
                ]
            ).execute()
            pm_m.create(
                booking=bk.booking_id, payment_method_id=int(PaymentMethod.CARD), amount=total_eur
            )
            guest_m.update(loyalty_tier_id=new_tier).where(guest_m.guest_id == guest_id).execute()
            return int(bk.booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._db is not None
        reg_m, dorm_m, room_m, _, bk_m, asn_m, ch_m, _ = self._stay_models
        with self._db.atomic():
            bk = bk_m.get_by_id(booking_id)
            asn = asn_m.get(asn_m.booking == bk.booking_id)
            room = room_m.get_by_id(asn.room_id)
            dorm = dorm_m.get_by_id(room.dormitory_id)
            region = reg_m.get_by_id(dorm.region_id)
            surcharge, new_status = compute_escalation_decision(
                region_code=str(region.code), floor=int(room.floor), nights=int(bk.nights)
            )
            ch = ch_m.create(
                booking=booking_id,
                description=f"escalation:{region.code}",
                amount=surcharge,
            )
            bk_m.update(status_id=new_status).where(bk_m.booking_id == booking_id).execute()
            return int(ch.charge_id), surcharge, new_status
