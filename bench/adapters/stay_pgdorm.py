"""Workload 11 (7-table Stay Graph) models and nested .into() loader for pgdorm."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

import pgdorm as pg
from bench.stay_graph import StayGraphDataset
from pgdorm import Col


class StayRegion(pg.Table):
    stay_region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()


class StayDormitory(pg.Table):
    stay_dormitory_id: Col[int] = pg.pk(default=pg.identity())
    stay_region_id: Col[int] = pg.fk(StayRegion.stay_region_id)
    name: Col[str] = pg.col()


class StayRoom(pg.Table):
    stay_room_id: Col[int] = pg.pk(default=pg.identity())
    stay_dormitory_id: Col[int] = pg.fk(StayDormitory.stay_dormitory_id)
    room_number: Col[str] = pg.col()
    floor: Col[pg.Int4] = pg.col()


class StayRoomAssignment(pg.Table):
    stay_room_assignment_id: Col[int] = pg.pk(default=pg.identity())
    stay_room_id: Col[int] = pg.fk(StayRoom.stay_room_id)
    assigned_label: Col[str] = pg.col()


class StayGuest(pg.Table):
    stay_guest_id: Col[int] = pg.pk(default=pg.identity())
    name: Col[str] = pg.col()
    tier: Col[str] = pg.col()


class StayBooking(pg.Table):
    stay_booking_id: Col[int] = pg.pk(default=pg.identity())
    stay_guest_id: Col[int] = pg.fk(StayGuest.stay_guest_id)
    stay_room_assignment_id: Col[int] = pg.fk(StayRoomAssignment.stay_room_assignment_id)
    reference_code: Col[str] = pg.col(unique=True)
    status: Col[str] = pg.col()
    nights: Col[pg.Int4] = pg.col()


class StayCharge(pg.Table):
    stay_charge_id: Col[int] = pg.pk(default=pg.identity())
    stay_booking_id: Col[int] = pg.fk(StayBooking.stay_booking_id)
    description: Col[str] = pg.col()
    amount_eur: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class StayPayment(pg.Table):
    stay_payment_id: Col[int] = pg.pk(default=pg.identity())
    stay_booking_id: Col[int] = pg.fk(StayBooking.stay_booking_id)
    method: Col[str] = pg.col()
    paid_eur: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


STAY_TABLES: tuple[type[pg.Table], ...] = (
    StayRegion,
    StayDormitory,
    StayRoom,
    StayRoomAssignment,
    StayGuest,
    StayBooking,
    StayCharge,
    StayPayment,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRegionCard:
    stay_region_id: int
    code: str
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayDormitoryCard:
    stay_dormitory_id: int
    name: str
    region: StayRegionCard


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRoomCard:
    stay_room_id: int
    room_number: str
    floor: int
    dormitory: StayDormitoryCard


@dataclass(frozen=True, kw_only=True, slots=True)
class StayRoomAssignmentCard:
    stay_room_assignment_id: int
    assigned_label: str
    room: StayRoomCard


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGuestCard:
    stay_guest_id: int
    name: str
    tier: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StayBookingCard:
    stay_booking_id: int
    reference_code: str
    status: str
    nights: int
    guest: StayGuestCard
    room_assignment: StayRoomAssignmentCard


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGraphCard:
    stay_booking_id: int
    reference_code: str
    status: str
    nights: int
    guest: StayGuestCard
    room_assignment: StayRoomAssignmentCard
    charges: list[StayCharge]
    payments: list[StayPayment]


class PgdormStayMixin:
    _pool: pg.Pool | None

    async def clear_stay_graph(self) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            for tbl in reversed(STAY_TABLES):
                await tx.execute(pg.delete(tbl).allow_full_table(reason="benchmark reset"))

    async def seed_stay_graph(self, dataset: StayGraphDataset) -> None:
        assert self._pool is not None
        async with self._pool.transaction() as tx:
            reg_rows = await tx.all(
                pg.insert_many(
                    StayRegion, [StayRegion(code=r.code, name=r.name) for r in dataset.regions]
                ).returning(StayRegion)
            )
            reg_ids = [r.stay_region_id for r in reg_rows]
            dorm_rows = await tx.all(
                pg.insert_many(
                    StayDormitory,
                    [
                        StayDormitory(stay_region_id=reg_ids[d.region_idx], name=d.name)
                        for d in dataset.dormitories
                    ],
                ).returning(StayDormitory)
            )
            dorm_ids = [d.stay_dormitory_id for d in dorm_rows]
            room_rows = await tx.all(
                pg.insert_many(
                    StayRoom,
                    [
                        StayRoom(
                            stay_dormitory_id=dorm_ids[r.dormitory_idx],
                            room_number=r.room_number,
                            floor=r.floor,
                        )
                        for r in dataset.rooms
                    ],
                ).returning(StayRoom)
            )
            room_ids = [r.stay_room_id for r in room_rows]
            guest_rows = await tx.all(
                pg.insert_many(
                    StayGuest, [StayGuest(name=g.name, tier=g.tier) for g in dataset.guests]
                ).returning(StayGuest)
            )
            guest_ids = [g.stay_guest_id for g in guest_rows]
            asn_rows = await tx.all(
                pg.insert_many(
                    StayRoomAssignment,
                    [
                        StayRoomAssignment(
                            stay_room_id=room_ids[a.room_idx], assigned_label=a.assigned_label
                        )
                        for a in dataset.assignments
                    ],
                ).returning(StayRoomAssignment)
            )
            asn_ids = [a.stay_room_assignment_id for a in asn_rows]
            bk_rows = await tx.all(
                pg.insert_many(
                    StayBooking,
                    [
                        StayBooking(
                            stay_guest_id=guest_ids[b.guest_idx],
                            stay_room_assignment_id=asn_ids[b.assignment_idx],
                            reference_code=b.reference_code,
                            status=b.status,
                            nights=b.nights,
                        )
                        for b in dataset.bookings
                    ],
                ).returning(StayBooking)
            )
            bk_ids = [b.stay_booking_id for b in bk_rows]
            await tx.execute(
                pg.insert_many(
                    StayCharge,
                    [
                        StayCharge(
                            stay_booking_id=bk_ids[c.booking_idx],
                            description=c.description,
                            amount_eur=c.amount_eur,
                        )
                        for c in dataset.charges
                    ],
                )
            )
            await tx.execute(
                pg.insert_many(
                    StayPayment,
                    [
                        StayPayment(
                            stay_booking_id=bk_ids[p.booking_idx],
                            method=p.method,
                            paid_eur=p.paid_eur,
                        )
                        for p in dataset.payments
                    ],
                )
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        assert self._pool is not None
        cards = await self._pool.all(
            pg.select(StayBooking)
            .join(StayGuest)
            .join(StayRoomAssignment)
            .join(StayRoom)
            .join(StayDormitory)
            .join(StayRegion)
            .where((StayBooking.status == "active") & StayRegion.code.in_any(list(region_codes)))
            .order_by(StayBooking.stay_booking_id.asc())
            .into(StayBookingCard)
        )
        if not cards:
            return []
        bk_ids = [c.stay_booking_id for c in cards]
        async with self._pool.pipeline() as pipe:
            ch_f = pipe.add(
                pg.select(StayCharge)
                .where(StayCharge.stay_booking_id.in_any(bk_ids))
                .order_by(StayCharge.stay_charge_id.asc())
            )
            pm_f = pipe.add(
                pg.select(StayPayment)
                .where(StayPayment.stay_booking_id.in_any(bk_ids))
                .order_by(StayPayment.stay_payment_id.asc())
            )
        charges_by_bk: dict[int, list[StayCharge]] = {}
        for ch in ch_f.all():
            charges_by_bk.setdefault(ch.stay_booking_id, []).append(ch)
        payments_by_bk: dict[int, list[StayPayment]] = {}
        for pm in pm_f.all():
            payments_by_bk.setdefault(pm.stay_booking_id, []).append(pm)
        return [
            StayGraphCard(
                stay_booking_id=c.stay_booking_id,
                reference_code=c.reference_code,
                status=c.status,
                nights=c.nights,
                guest=c.guest,
                room_assignment=c.room_assignment,
                charges=charges_by_bk.get(c.stay_booking_id, []),
                payments=payments_by_bk.get(c.stay_booking_id, []),
            )
            for c in cards
        ]

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._pool is not None
        rows = await self._pool.all(
            pg.select(StayGuest)
            .columns(StayGuest.stay_guest_id)
            .order_by(StayGuest.stay_guest_id.asc())
            .limit(limit)
        )
        return [r[0] for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        for gid in ids:
            row = await self._pool.one(pg.select(StayGuest).where(StayGuest.stay_guest_id == gid))
            out.append(row.name)
        return out

    async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        for gid in ids:
            row = await self._pool.one(_PREP_STAY_GUEST.bind(gid=gid))
            out.append(row.name)
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        async with self._pool.transaction() as tx:
            for _layer in range(3):
                for gid in ids:
                    row = await tx.one(pg.select(StayGuest).where(StayGuest.stay_guest_id == gid))
                    out.append(row.name)
        return out


_PREP_STAY_GUEST = pg.prepare(
    pg.select(StayGuest).where(StayGuest.stay_guest_id == pg.param("gid", int))
)
