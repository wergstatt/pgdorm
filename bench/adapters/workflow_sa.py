"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLAlchemy 2.1."""

from decimal import Decimal
from typing import Any

from sqlalchemy import Integer, Numeric, Text, bindparam, func, insert, select, true, update
from sqlalchemy.dialects.postgresql import ARRAY

from bench.adapters.stay_sa import (
    SaBooking,
    SaCharge,
    SaDormitory,
    SaGuest,
    SaPayment,
    SaRegion,
    SaRoom,
    SaRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)

_SEED_STMT = select(
    select(SaGuest.guest_id).order_by(SaGuest.guest_id).limit(1).scalar_subquery(),
    select(SaRoomAssignment.room_assignment_id)
    .order_by(SaRoomAssignment.room_assignment_id)
    .limit(1)
    .scalar_subquery(),
    select(SaBooking.booking_id).order_by(SaBooking.booking_id).limit(1).scalar_subquery(),
)

_WF_GID_BP = bindparam("gid", type_=Integer)
_WF_AID_BP = bindparam("aid", type_=Integer)
_WF_PRIOR_COUNT_SUBQ = (
    select(func.count())
    .select_from(
        select(SaBooking.booking_id).where(SaBooking.guest_id == _WF_GID_BP).limit(10).subquery()
    )
    .scalar_subquery()
)
_WF_CHECKIN_READ_STMT = (
    select(
        SaGuest.loyalty_tier_id,
        SaRoom.floor,
        SaRoom.number,
        _WF_PRIOR_COUNT_SUBQ,
    )
    .select_from(SaGuest.__table__)
    .join(SaRoomAssignment.__table__, SaRoomAssignment.room_assignment_id == _WF_AID_BP)
    .join(SaRoom.__table__, SaRoomAssignment.room_id == SaRoom.room_id)
    .where(SaGuest.guest_id == _WF_GID_BP)
)

_WF_BK_CTE = (
    insert(SaBooking.__table__)
    .values(
        guest_id=_WF_GID_BP,
        reference_code=bindparam("ref_code", type_=Text),
        status_id=int(BookingStatus.CHECKED_IN),
        nights=bindparam("nights", type_=Integer),
    )
    .returning(SaBooking.__table__.c.booking_id)
    .cte("ins_bk")
)
_WF_CH_SRC = (
    func.unnest(
        bindparam("descs", type_=ARRAY(Text)),
        bindparam("amounts", type_=ARRAY(Numeric(12, 2))),
    )
    .table_valued("description", "amount")
    .render_derived(name="c")
)
_WF_CH_CTE = (
    insert(SaCharge.__table__)
    .from_select(
        ["booking_id", "description", "amount"],
        select(_WF_BK_CTE.c.booking_id, _WF_CH_SRC.c.description, _WF_CH_SRC.c.amount).select_from(
            _WF_BK_CTE.join(_WF_CH_SRC, true())
        ),
    )
    .returning(SaCharge.__table__.c.charge_id)
    .cte("ins_ch")
)
_WF_PM_CTE = (
    insert(SaPayment.__table__)
    .from_select(
        ["booking_id", "payment_method_id", "amount"],
        select(
            _WF_BK_CTE.c.booking_id,
            bindparam("pm_method", type_=Integer),
            bindparam("total_eur", type_=Numeric(12, 2)),
        ),
    )
    .returning(SaPayment.__table__.c.payment_id)
    .cte("ins_pm")
)
_WF_TIER_CTE = (
    update(SaGuest.__table__)
    .where(SaGuest.__table__.c.guest_id == _WF_GID_BP)
    .values(loyalty_tier_id=bindparam("new_tier", type_=Integer))
    .returning(SaGuest.__table__.c.guest_id)
    .cte("upd_g")
)
_WF_CHECKIN_WRITE_STMT = (
    select(_WF_BK_CTE.c.booking_id).add_cte(_WF_CH_CTE).add_cte(_WF_PM_CTE).add_cte(_WF_TIER_CTE)
)

_ESC_CH_CTE = (
    insert(SaCharge.__table__)
    .values(
        booking_id=bindparam("bid", type_=Integer),
        description=bindparam("desc", type_=Text),
        amount=bindparam("surcharge", type_=Numeric(12, 2)),
    )
    .returning(SaCharge.__table__.c.charge_id)
    .cte("ins_ch")
)
_ESC_UPD_CTE = (
    update(SaBooking.__table__)
    .where(SaBooking.__table__.c.booking_id == bindparam("bid", type_=Integer))
    .values(status_id=bindparam("new_status", type_=Integer))
    .returning(SaBooking.__table__.c.booking_id)
    .cte("upd_bk")
)
_ESC_WRITE_STMT = select(_ESC_CH_CTE.c.charge_id).add_cte(_ESC_UPD_CTE)


class SaWorkflowMixin:
    _session_factory: Any
    _autocommit_session_factory: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            gid, aid, bid = (await s.execute(_SEED_STMT)).one()
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            tier_id, floor, room_number, prior_count = (
                await s.execute(_WF_CHECKIN_READ_STMT, {"gid": guest_id, "aid": assignment_id})
            ).one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(floor),
                room_number=str(room_number),
                loyalty_tier_id=int(tier_id),
                prior_count=int(prior_count),
                nights=nights,
            )
            bk_id = await s.scalar(
                _WF_CHECKIN_WRITE_STMT,
                {
                    "gid": guest_id,
                    "ref_code": ref_code,
                    "nights": nights,
                    "descs": [desc for desc, _ in charges],
                    "amounts": [amount for _, amount in charges],
                    "pm_method": int(PaymentMethod.CARD),
                    "total_eur": total_eur,
                    "new_tier": new_tier,
                },
            )
            assert bk_id is not None
            return int(bk_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            bk = await s.get(SaBooking, booking_id)
            assert bk is not None
            asn = await s.scalar(
                select(SaRoomAssignment).where(SaRoomAssignment.booking_id == bk.booking_id)
            )
            assert asn is not None
            room = await s.get(SaRoom, asn.room_id)
            assert room is not None
            dorm = await s.get(SaDormitory, room.dormitory_id)
            assert dorm is not None
            region = await s.get(SaRegion, dorm.region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch_id = await s.scalar(
                _ESC_WRITE_STMT,
                {
                    "bid": booking_id,
                    "desc": f"escalation:{region.code}",
                    "surcharge": surcharge,
                    "new_status": new_status,
                },
            )
            assert ch_id is not None
            return int(ch_id), surcharge, new_status
