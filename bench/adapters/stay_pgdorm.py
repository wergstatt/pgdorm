"""Workload 11 (8-table Dormitory Stay Graph) models and nested .into() loader for pgdorm."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any

import pgdorm as pg
from bench.stay_graph import BookingStatus, StayGraphDataset
from pgdorm import Col


class Region(pg.Table, schema="public"):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    name: Col[str] = pg.col()


class Dormitory(pg.Table, schema="public"):
    dormitory_id: Col[int] = pg.pk(default=pg.identity())
    region_id: Col[int] = pg.fk(Region.region_id, on_delete=pg.enums.OnDelete.CASCADE)
    name: Col[str] = pg.col()


class Room(pg.Table, schema="public"):
    room_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory.dormitory_id, on_delete=pg.enums.OnDelete.CASCADE)
    number: Col[str] = pg.col()
    floor: Col[pg.Int4] = pg.col()


class Guest(pg.Table, schema="public"):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    first_name: Col[str] = pg.col()
    last_name: Col[str] = pg.col()
    loyalty_tier_id: Col[pg.Int4] = pg.col()


class Booking(pg.Table, schema="public"):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    guest_id: Col[int] = pg.fk(Guest.guest_id, on_delete=pg.enums.OnDelete.CASCADE)
    reference_code: Col[str] = pg.col(unique=True)
    status_id: Col[pg.Int4] = pg.col()
    nights: Col[pg.Int4] = pg.col()


class RoomAssignment(pg.Table, schema="public"):
    room_assignment_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete=pg.enums.OnDelete.CASCADE)
    room_id: Col[int] = pg.fk(Room.room_id, on_delete=pg.enums.OnDelete.CASCADE)
    assigned_label: Col[str] = pg.col()


class Charge(pg.Table, schema="public"):
    charge_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete=pg.enums.OnDelete.CASCADE)
    description: Col[str] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


class Payment(pg.Table, schema="public"):
    payment_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking.booking_id, on_delete=pg.enums.OnDelete.CASCADE)
    payment_method_id: Col[pg.Int4] = pg.col()
    amount: Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.col()


STAY_TABLES: tuple[type[pg.Table], ...] = (
    Region,
    Dormitory,
    Room,
    Guest,
    Booking,
    RoomAssignment,
    Charge,
    Payment,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class RegionCard:
    region_id: int
    code: str
    name: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DormitoryCard:
    dormitory_id: int
    name: str
    region: RegionCard


@dataclass(frozen=True, kw_only=True, slots=True)
class RoomCard:
    room_id: int
    number: str
    floor: int
    dormitory: DormitoryCard


@dataclass(frozen=True, kw_only=True, slots=True)
class RoomAssignmentCard:
    room_assignment_id: int
    assigned_label: str
    room: RoomCard


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestCard:
    guest_id: int
    first_name: str
    last_name: str
    loyalty_tier_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class BookingCard:
    booking_id: int
    reference_code: str
    status_id: int
    nights: int
    guest: GuestCard
    room_assignment: RoomAssignmentCard


@dataclass(frozen=True, kw_only=True, slots=True)
class StayGraphCard:
    booking_id: int
    reference_code: str
    status_id: int
    nights: int
    guest: GuestCard
    room_assignment: RoomAssignmentCard
    charges: list[Charge]
    payments: list[Payment]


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
                    Region, [Region(code=r.code, name=r.name) for r in dataset.regions]
                ).returning(Region)
            )
            reg_ids = [r.region_id for r in reg_rows]
            dorm_rows = await tx.all(
                pg.insert_many(
                    Dormitory,
                    [
                        Dormitory(region_id=reg_ids[d.region_idx], name=d.name)
                        for d in dataset.dormitories
                    ],
                ).returning(Dormitory)
            )
            dorm_ids = [d.dormitory_id for d in dorm_rows]
            room_rows = await tx.all(
                pg.insert_many(
                    Room,
                    [
                        Room(
                            dormitory_id=dorm_ids[r.dormitory_idx],
                            number=r.number,
                            floor=r.floor,
                        )
                        for r in dataset.rooms
                    ],
                ).returning(Room)
            )
            room_ids = [r.room_id for r in room_rows]
            guest_rows = await tx.all(
                pg.insert_many(
                    Guest,
                    [
                        Guest(
                            first_name=g.first_name,
                            last_name=g.last_name,
                            loyalty_tier_id=g.loyalty_tier_id,
                        )
                        for g in dataset.guests
                    ],
                ).returning(Guest)
            )
            guest_ids = [g.guest_id for g in guest_rows]
            bk_rows = await tx.all(
                pg.insert_many(
                    Booking,
                    [
                        Booking(
                            guest_id=guest_ids[b.guest_idx],
                            reference_code=b.reference_code,
                            status_id=b.status_id,
                            nights=b.nights,
                        )
                        for b in dataset.bookings
                    ],
                ).returning(Booking)
            )
            bk_ids = [b.booking_id for b in bk_rows]
            await tx.execute(
                pg.insert_many(
                    RoomAssignment,
                    [
                        RoomAssignment(
                            booking_id=bk_ids[a.booking_idx],
                            room_id=room_ids[a.room_idx],
                            assigned_label=a.assigned_label,
                        )
                        for a in dataset.assignments
                    ],
                )
            )
            await tx.execute(
                pg.insert_many(
                    Charge,
                    [
                        Charge(
                            booking_id=bk_ids[c.booking_idx],
                            description=c.description,
                            amount=c.amount,
                        )
                        for c in dataset.charges
                    ],
                )
            )
            await tx.execute(
                pg.insert_many(
                    Payment,
                    [
                        Payment(
                            booking_id=bk_ids[p.booking_idx],
                            payment_method_id=p.payment_method_id,
                            amount=p.amount,
                        )
                        for p in dataset.payments
                    ],
                )
            )

    async def load_deep_stay_graph(self, region_codes: tuple[str, ...]) -> Sequence[Any]:
        assert self._pool is not None
        cards = await self._pool.all(
            pg.select(Booking)
            .join(Guest)
            .join(RoomAssignment)
            .join(Room)
            .join(Dormitory)
            .join(Region)
            .where(
                (Booking.status_id == int(BookingStatus.CONFIRMED))
                & Region.code.in_any(list(region_codes))
            )
            .order_by(Booking.booking_id.asc())
            .into(BookingCard)
        )
        if not cards:
            return []
        bk_ids = [c.booking_id for c in cards]
        async with self._pool.pipeline() as pipe:
            ch_f = pipe.add(
                pg.select(Charge)
                .where(Charge.booking_id.in_any(bk_ids))
                .order_by(Charge.charge_id.asc())
            )
            pm_f = pipe.add(
                pg.select(Payment)
                .where(Payment.booking_id.in_any(bk_ids))
                .order_by(Payment.payment_id.asc())
            )
        charges_by_bk: dict[int, list[Charge]] = {}
        for ch in ch_f.all():
            charges_by_bk.setdefault(ch.booking_id, []).append(ch)
        payments_by_bk: dict[int, list[Payment]] = {}
        for pm in pm_f.all():
            payments_by_bk.setdefault(pm.booking_id, []).append(pm)
        return [
            StayGraphCard(
                booking_id=c.booking_id,
                reference_code=c.reference_code,
                status_id=c.status_id,
                nights=c.nights,
                guest=c.guest,
                room_assignment=c.room_assignment,
                charges=charges_by_bk.get(c.booking_id, []),
                payments=payments_by_bk.get(c.booking_id, []),
            )
            for c in cards
        ]

    async def list_stay_guest_ids(self, limit: int) -> list[int]:
        assert self._pool is not None
        rows = await self._pool.all(
            pg.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc()).limit(limit)
        )
        return [r[0] for r in rows]

    async def point_lookup_guests(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        for gid in ids:
            row = await self._pool.one(pg.select(Guest).where(Guest.guest_id == gid))
            out.append(f"{row.first_name} {row.last_name}")
        return out

    async def point_lookup_guests_prepared(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        for gid in ids:
            row = await self._pool.one(_PREP_GUEST.bind(gid=gid))
            out.append(f"{row.first_name} {row.last_name}")
        return out

    async def repeated_pk_service_reads(self, ids: list[int]) -> list[str]:
        assert self._pool is not None
        out: list[str] = []
        async with self._pool.transaction() as tx:
            for _layer in range(3):
                for gid in ids:
                    row = await tx.one(pg.select(Guest).where(Guest.guest_id == gid))
                    out.append(f"{row.first_name} {row.last_name}")
        return out


_PREP_GUEST = pg.prepare(pg.select(Guest).where(Guest.guest_id == pg.param("gid", int)))
