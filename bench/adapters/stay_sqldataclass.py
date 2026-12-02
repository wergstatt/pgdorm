"""Workload 11 (7-table Stay Graph) seeding and loader mixin for SQLDataclass."""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Engine, delete, insert, select
from sqldataclass import insert_many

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
from bench.stay_graph import StayGraphDataset


class SdStayMixin:
    _engine: Engine | None

    async def clear_stay_graph(self) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            for tbl in (
                SdStayPayment.__table__,
                SdStayCharge.__table__,
                SdStayBooking.__table__,
                SdStayRoomAssignment.__table__,
                SdStayGuest.__table__,
                SdStayRoom.__table__,
                SdStayDormitory.__table__,
                SdStayRegion.__table__,
            ):
                conn.execute(delete(tbl))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._engine is not None
        with self._engine.begin() as conn:
            reg_ids = list(
                conn.execute(
                    insert(SdStayRegion.__table__).returning(
                        SdStayRegion.__table__.c.stay_region_id
                    ),
                    [{"code": r.code, "name": r.name} for r in dataset.regions],
                ).scalars()
            )
            dorm_ids = list(
                conn.execute(
                    insert(SdStayDormitory.__table__).returning(
                        SdStayDormitory.__table__.c.stay_dormitory_id
                    ),
                    [
                        {"stay_region_id": reg_ids[d.region_idx], "name": d.name}
                        for d in dataset.dormitories
                    ],
                ).scalars()
            )
            room_ids = list(
                conn.execute(
                    insert(SdStayRoom.__table__).returning(SdStayRoom.__table__.c.stay_room_id),
                    [
                        {
                            "stay_dormitory_id": dorm_ids[r.dormitory_idx],
                            "room_number": r.room_number,
                            "floor": r.floor,
                        }
                        for r in dataset.rooms
                    ],
                ).scalars()
            )
            guest_ids = list(
                conn.execute(
                    insert(SdStayGuest.__table__).returning(SdStayGuest.__table__.c.stay_guest_id),
                    [{"name": g.name, "tier": g.tier} for g in dataset.guests],
                ).scalars()
            )
            asn_ids = list(
                conn.execute(
                    insert(SdStayRoomAssignment.__table__).returning(
                        SdStayRoomAssignment.__table__.c.stay_room_assignment_id
                    ),
                    [
                        {
                            "stay_room_id": room_ids[a.room_idx],
                            "assigned_label": a.assigned_label,
                        }
                        for a in dataset.assignments
                    ],
                ).scalars()
            )
            bk_ids = list(
                conn.execute(
                    insert(SdStayBooking.__table__).returning(
                        SdStayBooking.__table__.c.stay_booking_id
                    ),
                    [
                        {
                            "stay_guest_id": guest_ids[b.guest_idx],
                            "stay_room_assignment_id": asn_ids[b.assignment_idx],
                            "reference_code": b.reference_code,
                            "status": b.status,
                            "nights": b.nights,
                        }
                        for b in dataset.bookings
                    ],
                ).scalars()
            )
            insert_many(
                conn,
                SdStayCharge,
                [
                    {
                        "stay_booking_id": bk_ids[c.booking_idx],
                        "description": c.description,
                        "amount_eur": c.amount_eur,
                    }
                    for c in dataset.charges
                ],
            )
            insert_many(
                conn,
                SdStayPayment,
                [
                    {
                        "stay_booking_id": bk_ids[p.booking_idx],
                        "method": p.method,
                        "paid_eur": p.paid_eur,
                    }
                    for p in dataset.payments
                ],
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        assert self._engine is not None
        bk = SdStayBooking.__table__
        asn = SdStayRoomAssignment.__table__
        rm = SdStayRoom.__table__
        dm = SdStayDormitory.__table__
        rg = SdStayRegion.__table__
        subq = (
            select(bk.c.stay_booking_id)
            .join(asn, bk.c.stay_room_assignment_id == asn.c.stay_room_assignment_id)
            .join(rm, asn.c.stay_room_id == rm.c.stay_room_id)
            .join(dm, rm.c.stay_dormitory_id == dm.c.stay_dormitory_id)
            .join(rg, dm.c.stay_region_id == rg.c.stay_region_id)
            .where(bk.c.status == "active", rg.c.code.in_(region_codes))
        )
        with self._engine.connect() as conn:
            return SdStayBooking.load_all(
                conn,
                where=bk.c.stay_booking_id.in_(subq),
                order_by=bk.c.stay_booking_id,
            )

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._engine is not None
        tbl = SdStayGuest.__table__
        stmt = select(tbl.c.stay_guest_id).order_by(tbl.c.stay_guest_id).limit(limit)
        with self._engine.connect() as conn:
            return [int(r[0]) for r in conn.execute(stmt).all()]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._engine is not None
        tbl = SdStayGuest.__table__
        out: list[str] = []
        with self._engine.connect() as conn:
            for gid in ids:
                rows = SdStayGuest.load_all(conn, where=tbl.c.stay_guest_id == gid)
                out.append(rows[0].name)
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._engine is not None
        tbl = SdStayGuest.__table__
        out: list[str] = []
        with self._engine.connect() as conn:
            for _layer in range(3):
                for gid in ids:
                    rows = SdStayGuest.load_all(conn, where=tbl.c.stay_guest_id == gid)
                    out.append(rows[0].name)
        return out
