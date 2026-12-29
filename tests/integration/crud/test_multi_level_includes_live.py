"""Live PG 18+ integration tests and Hypothesis oracle for multi-level nested `pgd.include()`."""

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import NamedTuple

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, Field

import pgdorm as pgd
from pgdorm.enums import JsonMode
from pgdorm.testing import TestDB, sql_coverage
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    BookingGuest,
    BookingStatus,
    CardPayment,
    Charge,
    ChargeKind,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    Region,
    Room,
    RoomAssignment,
    RoomCategory,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _AssignCard:
    room_assignment_id: int
    booking_id: int
    stay: pgd.types.Range[date]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomCard:
    assignments: tuple[_AssignCard, ...]
    room_id: int
    number: str
    amenities: list[str]
    room_category_type_id: RoomCategory


class _DormCard(BaseModel):
    dormitory_id: int
    title: str = Field(alias="name")
    city_tax: Decimal
    rooms: list[_RoomCard]
    notes: list[FrontDeskNote]


class _RegionTree(BaseModel):
    region_id: int
    code: str
    dormitories: list[_DormCard]


class _ChargeMini(NamedTuple):
    charge_id: int
    amount: Decimal


@dataclass(frozen=True, kw_only=True, slots=True)
class _BookingNested:
    booking_id: int
    reference_code: str
    companions: list[Guest]
    charges: list[_ChargeMini]
    payments: list[Payment]


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormBookings:
    dormitory_id: int
    code: str
    bookings: list[_BookingNested]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RegionBookings:
    region_id: int
    code: str
    dormitories: list[_DormBookings]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomNoId:
    number: str
    assignments: list[_AssignCard]


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormNoId:
    code: str
    rooms: list[_RoomNoId]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RegionNoId:
    code: str
    dormitories: list[_DormNoId]


@pytest.mark.pg(">=18")
async def test_multi_level_3_tier_binary_json_sti_and_sql_coverage(dorm_db: TestDB) -> None:
    r_eu, r_af = await dorm_db.all(
        pgd.insert(Region)
        .values(
            [Region(code="EU", name="Europe"), Region(code="AF", name="Africa")],
        )
        .returning(Region)
    )
    d_lis, _d_por = await dorm_db.all(
        pgd.insert(Dormitory)
        .values(
            [
                Dormitory(
                    region_id=r_eu.region_id,
                    code="LIS",
                    name="Lisbon Trunk",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("4.50"),
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    region_id=r_eu.region_id,
                    code="POR",
                    name="Porto Annex",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("2.25"),
                    opened_on=date(2025, 1, 1),
                ),
            ],
        )
        .returning(Dormitory)
    )
    rm1, rm2, rm3 = await dorm_db.all(
        pgd.insert(Room)
        .values(
            [
                Room(
                    dormitory_id=d_lis.dormitory_id,
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                    max_weight_kg=5000,
                    amenities=["peanut_bin", "mud_shower"],
                ),
                Room(
                    dormitory_id=d_lis.dormitory_id,
                    number="102",
                    floor=1,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_guests=1,
                    max_weight_kg=8000,
                    amenities=[],
                ),
                Room(
                    dormitory_id=d_lis.dormitory_id,
                    number="103",
                    floor=2,
                    room_category_type_id=RoomCategory.POD,
                    max_guests=2,
                    max_weight_kg=6000,
                    amenities=["acoustic_curtain"],
                ),
            ],
        )
        .returning(Room)
    )
    g1, g2 = await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(email="jumbo@dorm.pt", first_name="Jumbo", last_name="Tagus"),
                Guest(email="pip@dorm.pt", first_name="Pip", last_name="Sintra"),
            ],
        )
        .returning(Guest)
    )
    stay1 = pgd.types.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 5))
    stay2 = pgd.types.Range(lower=date(2026, 8, 1), upper=date(2026, 8, 3))
    b1 = await dorm_db.one(
        pgd.insert(Booking)
        .values(
            Booking(
                dormitory_id=d_lis.dormitory_id,
                primary_guest_id=g1.guest_id,
                booking_status_type_id=BookingStatus.CONFIRMED,
                stay=stay1,
                reference_code="ML-01",
            )
        )
        .returning(Booking)
    )
    await dorm_db.execute(
        pgd.insert(RoomAssignment).values(
            [
                RoomAssignment(room_id=rm1.room_id, booking_id=b1.booking_id, stay=stay1),
                RoomAssignment(room_id=rm1.room_id, booking_id=b1.booking_id, stay=stay2),
            ],
        )
    )
    await dorm_db.execute(
        pgd.insert(FrontDeskNote).values(
            FrontDeskNote(dormitory_id=d_lis.dormitory_id, room_id=rm1.room_id, message="Ready")
        )
    )
    await dorm_db.execute(
        pgd.insert(BookingGuest).values(
            BookingGuest(booking_id=b1.booking_id, guest_id=g2.guest_id)
        )
    )
    await dorm_db.execute(
        pgd.insert(Charge).values(
            Charge(
                booking_id=b1.booking_id,
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description="Stay",
                quantity=2,
                unit_price=Decimal("125.50"),
            )
        )
    )
    async with dorm_db.pipeline() as pipe:
        pipe.insert(
            BankTransfer(
                booking_id=b1.booking_id,
                amount=Decimal("200.00"),
                iban="PT50000201231234567890154",
            )
        )
        pipe.insert(
            CardPayment(booking_id=b1.booking_id, amount=Decimal("51.00"), card_last4="4242")
        )

    # 1. 3-level tree (Region -> Dormitory -> Room -> RoomAssignment) + sibling FrontDeskNote
    q_tree = (
        pgd.select(Region)
        .include(
            pgd.include(Dormitory, order_by=Dormitory.code.asc()).include(
                pgd.include(Room, order_by=Room.number.asc(), limit=2).include(
                    pgd.include(
                        RoomAssignment,
                        alias="assignments",
                        order_by=RoomAssignment.room_assignment_id.asc(),
                    )
                ),
                pgd.include(
                    FrontDeskNote,
                    alias="notes",
                    order_by=FrontDeskNote.front_desk_note_id.asc(),
                ),
            )
        )
        .order_by(Region.code.asc())
        .into(_RegionTree)
    )
    with sql_coverage() as cov:
        async with dorm_db.trace() as tr_obj:
            trees = await dorm_db.all(q_tree)
    assert tr_obj.rtts == 1
    assert [t.code for t in trees] == ["AF", "EU"]
    assert trees[0].dormitories == []
    lis, por = trees[1].dormitories
    assert lis.title == "Lisbon Trunk"
    assert lis.city_tax == Decimal("4.50")
    assert [r.number for r in lis.rooms] == ["101", "102"]
    assert lis.rooms[0].amenities == ["peanut_bin", "mud_shower"]
    assert lis.rooms[0].room_category_type_id is RoomCategory.POD
    assert lis.rooms[1].room_category_type_id is RoomCategory.PENTHOUSE
    assert len(lis.rooms[0].assignments) == 2
    assert lis.rooms[0].assignments[0].stay == stay1
    assert lis.rooms[1].assignments == ()
    assert len(lis.notes) == 1
    assert lis.notes[0].xmin is not None
    assert por.title == "Porto Annex"
    assert por.rooms == []
    assert por.notes == []

    # SQL branch coverage hit BOTH has_children & empty at all 3 depths!
    rep = cov.report()
    assert rep.coverage_pct == 100.0
    frags = {b.sql_fragment for q_cov in rep.queries for b in q_cov.branches}
    assert {
        "include(dormitory)",
        "include(dormitory.room)",
        "include(dormitory.room.assignments)",
    } <= frags

    # JsonMode.SERVER & JsonMode.CLIENT parity in 1 RTT
    async with dorm_db.trace() as tr_srv:
        srv_bytes = await dorm_db.json(q_tree, mode=JsonMode.SERVER)
    async with dorm_db.trace() as tr_cli:
        cli_bytes = await dorm_db.json(q_tree, mode=JsonMode.CLIENT)
    assert tr_srv.rtts == 1
    assert tr_cli.rtts == 1
    srv_json = json.loads(srv_bytes)
    cli_json = json.loads(cli_bytes)
    assert srv_json[0] == {"region_id": r_af.region_id, "code": "AF", "dormitories": []}
    assert srv_json[1]["dormitories"][0]["title"] == "Lisbon Trunk"
    assert len(srv_json[1]["dormitories"][0]["rooms"]) == 2
    assert len(srv_json[1]["dormitories"][0]["rooms"][0]["assignments"]) == 2
    assert srv_json[1]["dormitories"][0]["rooms"][1]["assignments"] == []
    assert cli_json[1]["dormitories"][0]["rooms"][0]["amenities"] == ["peanut_bin", "mud_shower"]

    # 2. 3-level with M:N through=, STI Payment leaf, secret=True redaction, & NamedTuple leaf
    q_m2m = (
        pgd.select(Region)
        .where(Region.region_id == r_eu.region_id)
        .include(
            pgd.include(Dormitory, alias="dormitories", order_by=Dormitory.code.asc()).include(
                pgd.include(Booking, alias="bookings", order_by=Booking.booking_id.asc()).include(
                    pgd.include(
                        Guest,
                        through=BookingGuest,
                        alias="companions",
                        order_by=Guest.first_name.asc(),
                    ),
                    pgd.include(Charge, alias="charges", order_by=Charge.charge_id.asc()),
                    pgd.include(Payment, alias="payments", order_by=Payment.payment_id.asc()),
                )
            )
        )
        .into(_RegionBookings)
    )
    async with dorm_db.trace() as tr_m2m:
        reg_b = await dorm_db.one(q_m2m)
    assert tr_m2m.rtts == 1
    bk0 = reg_b.dormitories[0].bookings[0]
    assert [c.first_name for c in bk0.companions] == ["Pip"]
    assert bk0.charges[0].amount == Decimal("251.00")
    assert isinstance(bk0.payments[0], BankTransfer)
    assert isinstance(bk0.payments[1], CardPayment)

    m2m_srv_bytes = await dorm_db.json_one(q_m2m, mode=JsonMode.SERVER)
    assert b"PT50000201231234567890154" not in m2m_srv_bytes
    m2m_srv = json.loads(m2m_srv_bytes)
    assert m2m_srv["dormitories"][0]["bookings"][0]["payments"][0]["iban"] == "<redacted>"
    assert m2m_srv["dormitories"][0]["bookings"][0]["payments"][1]["card_last4"] == "4242"

    # 3. Unprojected join keys at every depth + on= at depth 1 & depth 2 + limit=0
    q_on = (
        pgd.select(Region)
        .include(
            pgd.include(
                Dormitory,
                alias="dormitories",
                on=Dormitory.region_id == Region.region_id,
                order_by=Dormitory.code.asc(),
            ).include(
                pgd.include(
                    Room,
                    on=Room.dormitory_id == Dormitory.dormitory_id,
                    order_by=Room.number.desc(),
                    limit=2,
                ).include(
                    pgd.include(
                        RoomAssignment,
                        alias="assignments",
                        on=RoomAssignment.room_id == Room.room_id,
                        order_by=RoomAssignment.room_assignment_id.asc(),
                    )
                )
            )
        )
        .order_by(Region.code.asc())
        .into(_RegionNoId)
    )
    on_rows = await dorm_db.all(q_on)
    assert on_rows[0] == _RegionNoId(code="AF", dormitories=[])
    assert [r.number for r in on_rows[1].dormitories[0].rooms] == ["103", "102"]
    on_json = json.loads(await dorm_db.json(q_on, mode=JsonMode.SERVER))
    assert [r["number"] for r in on_json[1]["dormitories"][0]["rooms"]] == ["103", "102"]

    # limit=0 at depth 2 produces empty child collections cleanly
    q_lim0 = (
        pgd.select(Region)
        .where(Region.region_id == r_eu.region_id)
        .include(
            pgd.include(Dormitory, alias="dormitories", order_by=Dormitory.code.asc()).include(
                pgd.include(Room, order_by=Room.number.asc(), limit=0).include(
                    pgd.include(RoomAssignment, alias="assignments")
                )
            )
        )
        .into(_RegionNoId)
    )
    assert (await dorm_db.one(q_lim0)).dormitories[0].rooms == []
    assert json.loads(await dorm_db.json_one(q_lim0))["dormitories"][0]["rooms"] == []
    _ = rm2, rm3


# ---------------------------------------------------------------------------
# Live-PG Hypothesis Oracle: random 3-level trees vs independent flat assembly
# ---------------------------------------------------------------------------

_TreeSpec = st.lists(
    st.lists(
        st.lists(st.integers(min_value=0, max_value=2), min_size=0, max_size=3),
        min_size=0,
        max_size=3,
    ),
    min_size=1,
    max_size=3,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class _OracleAssign:
    room_assignment_id: int
    booking_id: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _OracleRoom:
    room_id: int
    number: str
    max_weight_kg: int
    assignments: list[_OracleAssign]


@dataclass(frozen=True, kw_only=True, slots=True)
class _OracleDorm:
    dormitory_id: int
    code: str
    rooms: list[_OracleRoom]


@dataclass(frozen=True, kw_only=True, slots=True)
class _OracleRegion:
    region_id: int
    code: str
    dormitories: list[_OracleDorm]


async def _seed_and_check_oracle(
    db: TestDB,
    tree: list[list[list[int]]],
    dorm_limit: int | None,
    room_limit: int | None,
    min_weight: int,
    desc: bool,
) -> None:
    async with db.pipeline() as pipe:
        for tbl in (RoomAssignment, Booking, Room, Dormitory, Region, Guest):
            pipe.add(pgd.delete(tbl).allow_full_table(reason="hypothesis oracle reset"))
    guest = await db.one(
        pgd.insert(Guest)
        .values(Guest(email="ora@dorm.org", first_name="Ora", last_name="Cle"))
        .returning(Guest)
    )
    expected: list[dict[str, object]] = []
    day_cursor = 1
    for r_idx, dorm_specs in enumerate(tree):
        reg = await db.one(
            pgd.insert(Region)
            .values(Region(code=f"R{r_idx}", name=f"Region {r_idx}"))
            .returning(Region)
        )
        exp_dorms: list[dict[str, object]] = []
        for d_idx, room_specs in enumerate(dorm_specs):
            dorm = await db.one(
                pgd.insert(Dormitory)
                .values(
                    Dormitory(
                        region_id=reg.region_id,
                        code=f"D{r_idx}_{d_idx}",
                        name=f"Dorm {r_idx}-{d_idx}",
                        city="Lisbon",
                        country="PT",
                        timezone="Europe/Lisbon",
                        opened_on=date(2025, 1, 1),
                    )
                )
                .returning(Dormitory)
            )
            booking = await db.one(
                pgd.insert(Booking)
                .values(
                    Booking(
                        dormitory_id=dorm.dormitory_id,
                        primary_guest_id=guest.guest_id,
                        stay=pgd.types.Range(lower=date(2026, 1, 1), upper=date(2026, 12, 31)),
                        reference_code=f"BK-{r_idx}-{d_idx}",
                    )
                )
                .returning(Booking)
            )
            exp_rooms: list[dict[str, object]] = []
            for rm_idx, assign_count in enumerate(room_specs):
                wt = 1000 + (rm_idx + 1) * 1500
                room = await db.one(
                    pgd.insert(Room)
                    .values(
                        Room(
                            dormitory_id=dorm.dormitory_id,
                            number=f"{r_idx}{d_idx}{rm_idx}",
                            floor=1,
                            room_category_type_id=RoomCategory.POD,
                            max_guests=2,
                            max_weight_kg=wt,
                        )
                    )
                    .returning(Room)
                )
                exp_assigns: list[dict[str, int]] = []
                for _ in range(assign_count):
                    d_lo = date.fromordinal(date(2026, 1, 1).toordinal() + day_cursor * 2)
                    d_hi = date.fromordinal(d_lo.toordinal() + 1)
                    day_cursor += 1
                    ra = await db.one(
                        pgd.insert(RoomAssignment)
                        .values(
                            RoomAssignment(
                                room_id=room.room_id,
                                booking_id=booking.booking_id,
                                stay=pgd.types.Range(lower=d_lo, upper=d_hi),
                            )
                        )
                        .returning(RoomAssignment)
                    )
                    exp_assigns.append(
                        {
                            "room_assignment_id": ra.room_assignment_id,
                            "booking_id": ra.booking_id,
                        }
                    )
                if wt >= min_weight:
                    exp_assigns.sort(key=lambda a: a["room_assignment_id"])
                    exp_rooms.append(
                        {
                            "room_id": room.room_id,
                            "number": room.number,
                            "max_weight_kg": room.max_weight_kg,
                            "assignments": exp_assigns,
                        }
                    )
            exp_rooms.sort(key=lambda rm: str(rm["number"]), reverse=desc)
            if room_limit is not None:
                exp_rooms = exp_rooms[:room_limit]
            exp_dorms.append(
                {
                    "dormitory_id": dorm.dormitory_id,
                    "code": dorm.code,
                    "rooms": exp_rooms,
                }
            )
        exp_dorms.sort(key=lambda d: str(d["code"]), reverse=desc)
        if dorm_limit is not None:
            exp_dorms = exp_dorms[:dorm_limit]
        expected.append(
            {
                "region_id": reg.region_id,
                "code": reg.code,
                "dormitories": exp_dorms,
            }
        )

    dorm_ord = Dormitory.code.desc() if desc else Dormitory.code.asc()
    room_ord = Room.number.desc() if desc else Room.number.asc()
    q = (
        pgd.select(Region)
        .include(
            pgd.include(
                Dormitory, alias="dormitories", order_by=dorm_ord, limit=dorm_limit
            ).include(
                pgd.include(
                    Room,
                    where=Room.max_weight_kg >= min_weight,
                    order_by=room_ord,
                    limit=room_limit,
                ).include(
                    pgd.include(
                        RoomAssignment,
                        alias="assignments",
                        order_by=RoomAssignment.room_assignment_id.asc(),
                    )
                )
            )
        )
        .order_by(Region.region_id.asc())
        .into(_OracleRegion)
    )
    async with db.trace() as tr_obj:
        objs = await db.all(q)
    async with db.trace() as tr_json:
        srv = json.loads(await db.json(q, mode=JsonMode.SERVER))
    assert tr_obj.rtts == 1
    assert tr_json.rtts == 1

    as_dicts = [
        {
            "region_id": r.region_id,
            "code": r.code,
            "dormitories": [
                {
                    "dormitory_id": d.dormitory_id,
                    "code": d.code,
                    "rooms": [
                        {
                            "room_id": rm.room_id,
                            "number": rm.number,
                            "max_weight_kg": rm.max_weight_kg,
                            "assignments": [
                                {
                                    "room_assignment_id": a.room_assignment_id,
                                    "booking_id": a.booking_id,
                                }
                                for a in rm.assignments
                            ],
                        }
                        for rm in d.rooms
                    ],
                }
                for d in r.dormitories
            ],
        }
        for r in objs
    ]
    assert as_dicts == expected
    assert srv == expected


@pytest.mark.pg(">=18")
@settings(
    max_examples=12,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    tree=_TreeSpec,
    dorm_limit=st.sampled_from([None, 0, 1, 2]),
    room_limit=st.sampled_from([None, 0, 1, 2]),
    min_weight=st.sampled_from([0, 3000, 5000]),
    desc=st.booleans(),
)
async def test_multi_level_include_hypothesis_oracle(
    dorm_db: TestDB,
    tree: list[list[list[int]]],
    dorm_limit: int | None,
    room_limit: int | None,
    min_weight: int,
    desc: bool,
) -> None:
    await _seed_and_check_oracle(dorm_db, tree, dorm_limit, room_limit, min_weight, desc)
