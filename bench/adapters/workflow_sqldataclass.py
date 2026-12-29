"""Workloads 14 & 15 (The Multi-Step Workflow) mixin for SQLDataclass."""

from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Integer,
    Numeric,
    Text,
    bindparam,
    func,
    insert,
    select,
    update,
)
from sqlalchemy import true as sa_true

from bench.adapters.stay_sqldataclass import (
    SdcBooking,
    SdcCharge,
    SdcDormitory,
    SdcGuest,
    SdcPayment,
    SdcRegion,
    SdcRoom,
    SdcRoomAssignment,
    autocommit_conn,
    load_sdc_one,
)
from bench.stay_graph import (
    BookingStatus,
    PaymentMethod,
    compute_checkin_billing,
    compute_escalation_decision,
)

_TG = SdcGuest.__table__
_TR = SdcRoom.__table__
_TA = SdcRoomAssignment.__table__
_TB = SdcBooking.__table__
_TC = SdcCharge.__table__
_TP = SdcPayment.__table__
_TD = SdcDormitory.__table__
_TREG = SdcRegion.__table__

_SEED_STMT = select(
    select(_TG.c.guest_id).order_by(_TG.c.guest_id).limit(1).scalar_subquery(),
    select(_TA.c.room_assignment_id).order_by(_TA.c.room_assignment_id).limit(1).scalar_subquery(),
    select(_TB.c.booking_id).order_by(_TB.c.booking_id).limit(1).scalar_subquery(),
)

_WF_GID_BP = bindparam("gid", type_=BigInteger)
_WF_AID_BP = bindparam("aid", type_=BigInteger)
_WF_PRIOR_COUNT_SUBQ = (
    select(func.count())
    .select_from(select(_TB.c.booking_id).where(_TB.c.guest_id == _WF_GID_BP).limit(10).subquery())
    .scalar_subquery()
)
_WF_CHECKIN_READ_STMT = (
    select(_TG.c.loyalty_tier_id, _TR.c.floor, _TR.c.number, _WF_PRIOR_COUNT_SUBQ)
    .select_from(_TG)
    .join(_TA, _TA.c.room_assignment_id == _WF_AID_BP)
    .join(_TR, _TA.c.room_id == _TR.c.room_id)
    .where(_TG.c.guest_id == _WF_GID_BP)
)

_WF_BK_CTE = (
    insert(_TB)
    .values(
        guest_id=_WF_GID_BP,
        reference_code=bindparam("ref_code", type_=Text),
        status_id=int(BookingStatus.CHECKED_IN),
        nights=bindparam("nights", type_=Integer),
    )
    .returning(_TB.c.booking_id)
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
    insert(_TC)
    .from_select(
        ["booking_id", "description", "amount"],
        select(_WF_BK_CTE.c.booking_id, _WF_CH_SRC.c.description, _WF_CH_SRC.c.amount).select_from(
            _WF_BK_CTE.join(_WF_CH_SRC, sa_true())
        ),
    )
    .returning(_TC.c.charge_id)
    .cte("ins_ch")
)
_WF_PM_CTE = (
    insert(_TP)
    .from_select(
        ["booking_id", "payment_method_id", "amount"],
        select(
            _WF_BK_CTE.c.booking_id,
            bindparam("pm_method", type_=Integer),
            bindparam("total_eur", type_=Numeric(12, 2)),
        ),
    )
    .returning(_TP.c.payment_id)
    .cte("ins_pm")
)
_WF_TIER_CTE = (
    update(_TG)
    .where(_TG.c.guest_id == _WF_GID_BP)
    .values(loyalty_tier_id=bindparam("new_tier", type_=Integer))
    .returning(_TG.c.guest_id)
    .cte("upd_g")
)
_WF_CHECKIN_WRITE_STMT = (
    select(_WF_BK_CTE.c.booking_id).add_cte(_WF_CH_CTE).add_cte(_WF_PM_CTE).add_cte(_WF_TIER_CTE)
)

_ESC_CH_CTE = (
    insert(_TC)
    .values(
        booking_id=bindparam("bid", type_=BigInteger),
        description=bindparam("desc", type_=Text),
        amount=bindparam("surcharge", type_=Numeric(12, 2)),
    )
    .returning(_TC.c.charge_id)
    .cte("ins_ch")
)
_ESC_UPD_CTE = (
    update(_TB)
    .where(_TB.c.booking_id == bindparam("bid", type_=BigInteger))
    .values(status_id=bindparam("new_status", type_=Integer))
    .returning(_TB.c.booking_id)
    .cte("upd_bk")
)
_ESC_WRITE_STMT = select(_ESC_CH_CTE.c.charge_id).add_cte(_ESC_UPD_CTE)


class SdcWorkflowMixin:
    _engine: Any

    async def list_stay_workflow_seeds(self) -> tuple[int, int, int]:
        assert self._engine is not None
        async with autocommit_conn(self._engine) as conn:
            gid, aid, bid = (await conn.execute(_SEED_STMT)).one()
            return int(gid), int(aid), int(bid)

    async def workflow_checkin(
        self, guest_id: int, assignment_id: int, ref_code: str, nights: int
    ) -> tuple[int, Decimal]:
        assert self._engine is not None
        async with self._engine.begin() as conn:
            tier_id, floor, room_number, prior_count = (
                await conn.execute(_WF_CHECKIN_READ_STMT, {"gid": guest_id, "aid": assignment_id})
            ).one()
            charges, total_eur, new_tier = compute_checkin_billing(
                floor=int(floor),
                room_number=str(room_number),
                loyalty_tier_id=int(tier_id),
                prior_count=int(prior_count),
                nights=nights,
            )
            bk_id = await conn.scalar(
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
        assert self._engine is not None
        async with self._engine.begin() as conn:
            bk = load_sdc_one(
                await conn.execute(select(_TB).where(_TB.c.booking_id == booking_id)), SdcBooking
            )
            asn = load_sdc_one(
                await conn.execute(select(_TA).where(_TA.c.booking_id == bk.booking_id)),
                SdcRoomAssignment,
            )
            room = load_sdc_one(
                await conn.execute(select(_TR).where(_TR.c.room_id == asn.room_id)), SdcRoom
            )
            dorm = load_sdc_one(
                await conn.execute(select(_TD).where(_TD.c.dormitory_id == room.dormitory_id)),
                SdcDormitory,
            )
            region = load_sdc_one(
                await conn.execute(select(_TREG).where(_TREG.c.region_id == dorm.region_id)),
                SdcRegion,
            )
            surcharge, new_status = compute_escalation_decision(
                region_code=region.code, floor=room.floor, nights=bk.nights
            )
            ch_id = await conn.scalar(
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
