"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLModel."""

from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Integer, Numeric, Text, bindparam, func, insert, literal, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import col, select

from bench.adapters.stay_sqlmodel import (
    SmBooking,
    SmCharge,
    SmDormitory,
    SmGuest,
    SmPayment,
    SmRegion,
    SmRoom,
    SmRoomAssignment,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)

_WF_SEEDS_STMT = sa.select(
    select(col(SmGuest.guest_id)).order_by(col(SmGuest.guest_id)).limit(1).scalar_subquery(),
    select(col(SmRoomAssignment.room_assignment_id))
    .order_by(col(SmRoomAssignment.room_assignment_id))
    .limit(1)
    .scalar_subquery(),
    select(col(SmBooking.booking_id))
    .order_by(col(SmBooking.booking_id))
    .limit(1)
    .scalar_subquery(),
)

_WF_GID_BP = bindparam("gid", type_=Integer)
_WF_PRIOR_SUBQ = (
    select(col(SmBooking.booking_id))
    .where(col(SmBooking.guest_id) == _WF_GID_BP)
    .limit(10)
    .subquery()
)
_WF_PRIOR_COUNT_SQ = sa.select(func.count()).select_from(_WF_PRIOR_SUBQ).scalar_subquery()
_WF_CHECKIN_READ_STMT = (
    sa.select(
        col(SmGuest.loyalty_tier_id),
        col(SmRoom.floor),
        col(SmRoom.number),
        _WF_PRIOR_COUNT_SQ.label("prior_count"),
    )
    .select_from(SmGuest)
    .join(
        SmRoomAssignment,
        col(SmRoomAssignment.room_assignment_id) == bindparam("aid", type_=Integer),
    )
    .join(SmRoom, col(SmRoom.room_id) == col(SmRoomAssignment.room_id))
    .where(col(SmGuest.guest_id) == _WF_GID_BP)
)

_WF_CH_UNNEST = (
    func.unnest(
        bindparam("descs", type_=ARRAY(Text)),
        bindparam("amounts", type_=ARRAY(Numeric(12, 2))),
    )
    .table_valued("description", "amount")
    .render_derived(name="c")
)
_WF_INS_BK_CTE = (
    insert(SmBooking)
    .values(
        guest_id=_WF_GID_BP,
        reference_code=bindparam("ref_code", type_=Text),
        status_id=int(BookingStatus.CHECKED_IN),
        nights=bindparam("nights", type_=Integer),
    )
    .returning(col(SmBooking.booking_id))
    .cte("ins_bk")
)
_WF_INS_CH_CTE = (
    insert(SmCharge.__table__)
    .from_select(
        ["booking_id", "description", "amount"],
        sa.select(
            _WF_INS_BK_CTE.c.booking_id, _WF_CH_UNNEST.c.description, _WF_CH_UNNEST.c.amount
        ).select_from(_WF_INS_BK_CTE.join(_WF_CH_UNNEST, sa.true())),
    )
    .returning(SmCharge.__table__.c.charge_id)
    .cte("ins_ch")
)
_WF_INS_PM_CTE = (
    insert(SmPayment.__table__)
    .from_select(
        ["booking_id", "payment_method_id", "amount"],
        sa.select(
            _WF_INS_BK_CTE.c.booking_id,
            literal(int(PaymentMethod.CARD)),
            bindparam("total_eur", type_=Numeric(12, 2)),
        ),
    )
    .returning(SmPayment.__table__.c.payment_id)
    .cte("ins_pm")
)
_WF_UPD_G_CTE = (
    update(SmGuest)
    .where(col(SmGuest.guest_id) == _WF_GID_BP)
    .values(loyalty_tier_id=bindparam("new_tier", type_=Integer))
    .returning(col(SmGuest.guest_id))
    .cte("upd_g")
)
_WF_CHECKIN_WRITE_STMT = sa.select(_WF_INS_BK_CTE.c.booking_id).add_cte(
    _WF_INS_CH_CTE, _WF_INS_PM_CTE, _WF_UPD_G_CTE
)

_WF_ESC_BID_BP = bindparam("bid", type_=Integer)
_WF_ESC_INS_CH_CTE = (
    insert(SmCharge)
    .values(
        booking_id=_WF_ESC_BID_BP,
        description=bindparam("desc", type_=Text),
        amount=bindparam("surcharge", type_=Numeric(12, 2)),
    )
    .returning(col(SmCharge.charge_id))
    .cte("ins_ch")
)
_WF_ESC_UPD_BK_CTE = (
    update(SmBooking)
    .where(col(SmBooking.booking_id) == _WF_ESC_BID_BP)
    .values(status_id=bindparam("new_status", type_=Integer))
    .returning(col(SmBooking.booking_id))
    .cte("upd_bk")
)
_WF_ESC_WRITE_STMT = sa.select(_WF_ESC_INS_CH_CTE.c.charge_id).add_cte(_WF_ESC_UPD_BK_CTE)


class SmWorkflowMixin:
    _session_factory: Any
    _autocommit_session_factory: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._autocommit_session_factory is not None
        async with self._autocommit_session_factory() as s:
            row = (await s.execute(_WF_SEEDS_STMT)).one()
            return int(row[0]), int(row[1]), int(row[2])

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._session_factory is not None
        async with self._session_factory() as s, s.begin():
            loyalty_tier_id, floor, room_number, prior_count = (
                await s.execute(_WF_CHECKIN_READ_STMT, {"gid": guest_id, "aid": assignment_id})
            ).one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(floor),
                room_number=str(room_number),
                loyalty_tier_id=int(loyalty_tier_id),
                prior_count=int(prior_count),
                nights=nights,
            )
            booking_id = await s.scalar(
                _WF_CHECKIN_WRITE_STMT,
                {
                    "gid": guest_id,
                    "ref_code": ref_code,
                    "nights": nights,
                    "descs": [desc for desc, _ in charges],
                    "amounts": [amount for _, amount in charges],
                    "total_eur": total_eur,
                    "new_tier": new_tier,
                },
            )
            return int(booking_id), total_eur

    async def workflow_escalation(self, booking_id: int) -> tuple[int, Decimal, int]:
        assert self._session_factory is not None
        # Five strictly data-dependent read hops followed by one atomic write CTE.
        async with self._session_factory() as s, s.begin():
            bk = await s.get(SmBooking, booking_id)
            assert bk is not None
            asn = await s.scalar(
                select(SmRoomAssignment).where(col(SmRoomAssignment.booking_id) == bk.booking_id)
            )
            assert asn is not None
            room = await s.get(SmRoom, asn.room_id)
            assert room is not None
            dorm = await s.get(SmDormitory, room.dormitory_id)
            assert dorm is not None
            region = await s.get(SmRegion, dorm.region_id)
            assert region is not None
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            charge_id = await s.scalar(
                _WF_ESC_WRITE_STMT,
                {
                    "bid": booking_id,
                    "desc": f"escalation:{region.code}",
                    "surcharge": surcharge,
                    "new_status": new_status,
                },
            )
            return int(charge_id), surcharge, new_status
