"""Cross-output-path equivalence matrix on live PostgreSQL 18+.

Verifies that Direct Slot Hydration, DTO hydration, typed tuple projections,
Wire JSON Transcoding (`JsonMode.CLIENT`), Server JSON Aggregation (`JsonMode.SERVER`),
unnamed statements, and transaction-pooler mode all return canonically identical
values across a boundary-value corpus.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    BankTransfer,
    Bath,
    Booking,
    BookingGuest,
    Charge,
    ChargeKindType,
    DoorEvent,
    Dormitory,
    Guest,
    GuestReview,
    Payment,
    Room,
    RoomCategory,
    RoomCategoryType,
    RoomFixture,
    SecurityShift,
    Species,
)
from tests.test_support.factories import DormSeededEnv, seed_full_dorm


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestBoundaryDto:
    email: str
    public_id: UUID
    first_name: str
    last_name: str
    phone: str | None
    birth_date: date | None
    peanut_points: int
    marketing_opt_in: bool


def _guest_corpus() -> list[Guest]:
    return [
        Guest(
            email="r01_int8_min@dorm.test",
            first_name="r01",
            last_name="min",
            phone="",
            birth_date=date(1970, 1, 1),
            peanut_points=-9_223_372_036_854_775_808,
            marketing_opt_in=True,
        ),
        Guest(
            email="r02_int8_max@dorm.test",
            first_name="r02",
            last_name="max",
            phone="plain ascii",
            birth_date=date(1999, 12, 31),
            peanut_points=9_223_372_036_854_775_807,
            marketing_opt_in=False,
        ),
        Guest(
            email="r03_quotes_nl@dorm.test",
            first_name="r03",
            last_name="esc",
            phone='a"b\\c\nd\t',
            birth_date=date(2026, 6, 15),
            peanut_points=0,
            marketing_opt_in=True,
        ),
        Guest(
            email="r04_unicode@dorm.test",
            first_name="🐘 café",
            last_name="日本語",
            phone="🐘 café 日本語",
            birth_date=date(2000, 1, 1),
            peanut_points=42,
            marketing_opt_in=True,
        ),
        Guest(
            email="r05_nulls@dorm.test",
            first_name="r05",
            last_name="nulls",
            phone=None,
            birth_date=None,
            peanut_points=0,
            marketing_opt_in=False,
        ),
        Guest(
            email="r06_neg_one@dorm.test",
            first_name="r06",
            last_name="neg",
            phone='"""\\\\\n\r\t',
            birth_date=date(2024, 2, 29),
            peanut_points=-1,
            marketing_opt_in=False,
        ),
        Guest(
            email="r07_large_neg@dorm.test",
            first_name="r07",
            last_name="big",
            phone="",
            birth_date=None,
            peanut_points=-(10**15),
            marketing_opt_in=True,
        ),
    ]


def _norm_uuid(val: object) -> UUID | None:
    if val is None or isinstance(val, UUID):
        return val
    if isinstance(val, bytes):
        return UUID(bytes=val)
    return UUID(str(val))


def _norm_dt(val: object) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.astimezone(UTC)
    return datetime.fromisoformat(str(val)).astimezone(UTC)


def _norm_date(val: object) -> date | None:
    if val is None or isinstance(val, date):
        return val
    text = str(val)
    if text.startswith("DateDays(") and text.endswith(")"):
        return date(2000, 1, 1) + timedelta(days=int(text[9:-1]))
    return date.fromisoformat(text)


def _norm_time(val: object) -> time | None:
    if val is None or isinstance(val, time):
        return val
    text = str(val)
    if text.startswith("TimeMicros(") and text.endswith(")"):
        us = int(text[11:-1])
        secs, rem_us = divmod(us, 1_000_000)
        mins, sec = divmod(secs, 60)
        hour, minute = divmod(mins, 60)
        return time(hour, minute, sec, rem_us)
    return time.fromisoformat(text)


def _canonicalize_guest(row: dict[str, object]) -> dict[str, object]:
    return {
        "email": str(row["email"]),
        "public_id": _norm_uuid(row["public_id"]),
        "first_name": str(row["first_name"]),
        "last_name": str(row["last_name"]),
        "phone": row["phone"],
        "birth_date": _norm_date(row["birth_date"]),
        "peanut_points": int(str(row["peanut_points"])),
        "marketing_opt_in": row["marketing_opt_in"],
    }


def _from_guest(obj: Guest | GuestBoundaryDto) -> dict[str, object]:
    return _canonicalize_guest(
        {
            "email": obj.email,
            "public_id": obj.public_id,
            "first_name": obj.first_name,
            "last_name": obj.last_name,
            "phone": obj.phone,
            "birth_date": obj.birth_date,
            "peanut_points": obj.peanut_points,
            "marketing_opt_in": obj.marketing_opt_in,
        }
    )


def _parse_json_guests(raw: bytes) -> list[dict[str, object]]:
    parsed = json.loads(raw, parse_float=Decimal)
    assert isinstance(parsed, list)
    return [_canonicalize_guest(item) for item in parsed]


async def _assert_json_modes(pool: pgd.Pool, expected: list[dict[str, object]]) -> None:
    q = pgd.select(Guest).order_by(Guest.email.asc())
    assert _parse_json_guests(await pool.json(q, mode=pgd.enums.JsonMode.CLIENT)) == expected
    assert _parse_json_guests(await pool.json(q, mode=pgd.enums.JsonMode.SERVER)) == expected

    one_q = pgd.select(Guest).where(Guest.email == "r03_quotes_nl@dorm.test")
    empty_q = pgd.select(Guest).where(Guest.email.is_null())
    assert await pool.all(empty_q) == []
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        one_raw = await pool.json_one(one_q, mode=mode)
        assert _canonicalize_guest(json.loads(one_raw, parse_float=Decimal)) == expected[2]
        assert await pool.json(empty_q, mode=mode) == b"[]"
        with pytest.raises(pgd.errors.NoResultError):
            await pool.json_one(empty_q, mode=mode)
        with pytest.raises(pgd.errors.MultipleResultsError):
            await pool.json_one(q, mode=mode)

    ins_ret = (
        pgd.insert(Guest)
        .values(
            Guest(
                email="r99_dml_server_json@dorm.test",
                first_name="Dml",
                last_name="Json",
                peanut_points=77,
                marketing_opt_in=True,
            )
        )
        .returning(Guest.email, Guest.peanut_points, Guest.marketing_opt_in)
    )
    dml_obj = json.loads(await pool.json_one(ins_ret, mode=pgd.enums.JsonMode.SERVER))
    assert dml_obj == {
        "email": "r99_dml_server_json@dorm.test",
        "peanut_points": 77,
        "marketing_opt_in": True,
    }
    await pool.execute(pgd.delete(Guest).where(Guest.email == "r99_dml_server_json@dorm.test"))


async def _assert_extended_dorm_types(pool: pgd.Pool, guest_id: int) -> None:
    """Verify Numeric, Float8, Timestamptz, Time, and Int4 boundaries across paths."""
    reviews = [
        GuestReview(
            guest_id=guest_id,
            title="rev01",
            body="",
            score=Decimal("0.000000"),
            featured=True,
        ),
        GuestReview(
            guest_id=guest_id,
            title="rev02",
            body="🐘 café 日本語",
            score=Decimal("12345678901234.567890"),
            featured=False,
        ),
        GuestReview(
            guest_id=guest_id,
            title="rev03",
            body='a"b\\c\nd\t',
            score=Decimal("-9876543210.123456"),
            featured=True,
        ),
    ]
    await pool.insert_many(reviews)
    rev_q = pgd.select(GuestReview).order_by(GuestReview.title.asc())

    def norm_rev(r: dict[str, object]) -> dict[str, object]:
        return {
            "title": str(r["title"]),
            "body": str(r["body"]),
            "score": Decimal(str(r["score"])),
            "featured": r["featured"],
        }

    exp_rev = [
        norm_rev(
            {
                "title": r.title,
                "body": r.body,
                "score": r.score,
                "featured": r.featured,
            }
        )
        for r in reviews
    ]
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(rev_q, mode=mode), parse_float=Decimal)
        assert [norm_rev(item) for item in parsed] == exp_rev

    # Time, Int4, Float8, Timestamptz (with microseconds & NULLs)
    dorms = await pool.all(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="T01",
                    name="Epoch",
                    city="Lisbon",
                    country="PT",
                    timezone="UTC",
                    check_in=time(0, 0, 0),
                    check_out=time(23, 59, 59, 999999),
                    opened_on=date(1970, 1, 1),
                ),
                Dormitory(
                    code="T02",
                    name="Micro",
                    city="Porto",
                    country="PT",
                    timezone="UTC",
                    check_in=time(12, 30, 45, 123456),
                    check_out=time(6, 0, 0),
                    opened_on=date(2024, 2, 29),
                ),
            ],
        ).returning(Dormitory)
    )
    dorm_q = pgd.select(Dormitory).order_by(Dormitory.code.asc())
    exp_times = [(d.code, d.check_in, d.check_out) for d in dorms]
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(dorm_q, mode=mode))
        assert [
            (r["code"], _norm_time(r["check_in"]), _norm_time(r["check_out"])) for r in parsed
        ] == exp_times

    room = await pool.one(
        pgd.insert(Room)
        .values(
            Room(
                dormitory_id=dorms[0].dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
            )
        )
        .returning(Room)
    )
    # Int4 min/max/0/-7 on Bath.capacity_liters
    for cap in (-2_147_483_648, 0, -7, 2_147_483_647):
        fix = await pool.one(
            pgd.insert(RoomFixture)
            .values(RoomFixture(room_id=room.room_id, installed_on=date(2026, 1, 1)))
            .returning(RoomFixture)
        )
        await pool.execute(
            pgd.insert(Bath).values(Bath(room_fixture_id=fix.room_fixture_id, capacity_liters=cap))
        )
    bath_q = pgd.select(Bath).order_by(Bath.capacity_liters.asc())
    exp_caps = [-2_147_483_648, -7, 0, 2_147_483_647]
    assert [b.capacity_liters for b in await pool.all(bath_q)] == exp_caps
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        assert [
            r["capacity_liters"] for r in json.loads(await pool.json(bath_q, mode=mode))
        ] == exp_caps

    # Float8 + Timestamptz boundaries on DoorEvent
    events = [
        DoorEvent(
            scanned_at=datetime(1970, 1, 1, 0, 0, 0, tzinfo=UTC),
            dormitory_id=dorms[0].dormitory_id,
            room_id=room.room_id,
            badge_code="e01",
            species_type_id=Species.SAVANNA,
            granted=True,
            weight_kg=0.0,
            tariff_eur=Decimal("0.00"),
        ),
        DoorEvent(
            scanned_at=datetime(1999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
            dormitory_id=dorms[0].dormitory_id,
            room_id=room.room_id,
            badge_code="e02",
            species_type_id=Species.FOREST,
            granted=False,
            weight_kg=1e12,
            tariff_eur=Decimal("12.50"),
        ),
        DoorEvent(
            scanned_at=datetime(2030, 2, 28, 7, 8, 9, 500, tzinfo=UTC),
            dormitory_id=dorms[0].dormitory_id,
            room_id=room.room_id,
            badge_code="e03",
            species_type_id=Species.PYGMY,
            granted=True,
            weight_kg=-42.5,
            tariff_eur=Decimal("-0.25"),
        ),
    ]
    await pool.insert_many(events)
    ev_q = pgd.select(DoorEvent).order_by(DoorEvent.badge_code.asc())
    exp_ev = [(e.badge_code, e.scanned_at, e.weight_kg) for e in events]
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(ev_q, mode=mode))
        assert [
            (r["badge_code"], _norm_dt(r["scanned_at"]), float(r["weight_kg"])) for r in parsed
        ] == exp_ev

    # Nullable Timestamptz on SecurityShift
    await pool.insert_many(
        [
            SecurityShift(shift_code="S1", closed_at=None),
            SecurityShift(
                shift_code="S2",
                closed_at=datetime(2000, 1, 1, 0, 0, 0, 1, tzinfo=UTC),
            ),
        ]
    )
    sh_q = pgd.select(SecurityShift).order_by(SecurityShift.shift_code.asc())
    exp_sh = [("S1", None), ("S2", datetime(2000, 1, 1, 0, 0, 0, 1, tzinfo=UTC))]
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(sh_q, mode=mode))
        assert [(r["shift_code"], _norm_dt(r["closed_at"])) for r in parsed] == exp_sh


@pytest.mark.pg(">=18")
async def test_cross_output_path_equivalence_matrix(dorm_db: TestDB) -> None:
    corpus = _guest_corpus()
    inserted = await dorm_db.insert_many(corpus)
    expected = [_from_guest(r) for r in sorted(inserted, key=lambda g: g.email)]
    q = pgd.select(Guest).order_by(Guest.email.asc())

    # 1. Direct Slot Hydration
    slot_rows = await dorm_db.all(q)
    assert [_from_guest(r) for r in slot_rows] == expected

    # 2. Dataclass DTO hydration (.into())
    dto_rows = await dorm_db.all(q.into(GuestBoundaryDto))
    assert [_from_guest(r) for r in dto_rows] == expected

    # 3. 8-column typed tuple projection
    tuple_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.email,
            Guest.public_id,
            Guest.first_name,
            Guest.last_name,
            Guest.phone,
            Guest.birth_date,
            Guest.peanut_points,
            Guest.marketing_opt_in,
        )
        .order_by(Guest.email.asc())
    )
    assert [
        (
            r["email"],
            r["public_id"],
            r["first_name"],
            r["last_name"],
            r["phone"],
            r["birth_date"],
            r["peanut_points"],
            r["marketing_opt_in"],
        )
        for r in expected
    ] == tuple_rows

    # 4 & 5. Wire JSON Transcoding (JsonMode.CLIENT) and Server JSON Aggregation (JsonMode.SERVER)
    await _assert_json_modes(dorm_db, expected)

    # 6. Numeric, Time, Int4, Float8, Timestamptz (with NULLs) equivalence
    await _assert_extended_dorm_types(dorm_db, inserted[0].guest_id)

    # 7. Unnamed statements & transaction-pooler mode
    async with await pgd.Pool.connect(
        dorm_db.dsn,
        prepared_statements=False,
    ) as unnamed_pool:
        assert [_from_guest(r) for r in await unnamed_pool.all(q)] == expected
        assert (
            _parse_json_guests(await unnamed_pool.json(q, mode=pgd.enums.JsonMode.SERVER))
            == expected
        )

    async with await pgd.Pool.connect(
        dorm_db.dsn,
        pool_mode=pgd.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    ) as tx_pool:
        assert [_from_guest(r) for r in await tx_pool.all(q)] == expected
        assert _parse_json_guests(await tx_pool.json(q, mode=pgd.enums.JsonMode.CLIENT)) == expected
        assert _parse_json_guests(await tx_pool.json(q, mode=pgd.enums.JsonMode.SERVER)) == expected


async def test_nested_json_lateral_matches_select_include(dorm_seeded: DormSeededEnv) -> None:
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomBrief:
        room_id: int
        number: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithRooms:
        dormitory_id: int
        code: str
        rooms: list[_RoomBrief]

    pool = dorm_seeded.pool
    include_q = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .order_by(Dormitory.dormitory_id.asc())
        .into(_DormWithRooms)
    )
    included = await pool.all(include_q)
    expected = [
        (d.dormitory_id, d.code, [(r.room_id, r.number) for r in d.rooms]) for d in included
    ]
    direct_nested_raw = await pool.json(include_q)
    direct_nested = json.loads(direct_nested_raw)
    assert [
        (
            item["dormitory_id"],
            item["code"],
            [(r["room_id"], r["number"]) for r in item["rooms"]],
        )
        for item in direct_nested
    ] == expected
    # Server JSON (default) and Client JSON both match expected structure cleanly.
    assert await pool.json(include_q) == direct_nested_raw
    assert await pool.json(include_q, mode=pgd.enums.JsonMode.SERVER) == direct_nested_raw
    client_nested = json.loads(await pool.json(include_q, mode=pgd.enums.JsonMode.CLIENT))
    assert [
        (
            item["dormitory_id"],
            item["code"],
            [(r["room_id"], r["number"]) for r in item["rooms"]],
        )
        for item in client_nested
    ] == expected

    room_nums_arr = pgd.fn.array_agg(
        Room.number,
        order_by=[Room.room_id.asc()],
        default=[],
    ).alias("room_numbers")
    rooms_lat = pgd.lateral(
        pgd.select(Room).columns(room_nums_arr).where(Room.dormitory_id == Dormitory.dormitory_id),
        alias="r_agg",
    )
    nested_q = (
        pgd.select(Dormitory)
        .join_lateral(rooms_lat, kind=pgd.enums.LateralJoinKind.LEFT)
        .columns(Dormitory.dormitory_id, Dormitory.code, rooms_lat[room_nums_arr])
        .order_by(Dormitory.dormitory_id.asc())
    )
    expected_nums = [(d_id, code, [n for _, n in rs]) for d_id, code, rs in expected]
    for mode in (pgd.enums.JsonMode.CLIENT, pgd.enums.JsonMode.SERVER):
        raw = json.loads(await pool.json(nested_q, mode=mode))
        actual = [(item["dormitory_id"], item["code"], item["room_numbers"]) for item in raw]
        assert actual == expected_nums


async def test_nested_json_zero_hydration_all_variants(dorm_db: TestDB) -> None:
    """Verify nested pool.json() across STI secret redaction, TypeDecorator, columnar & JSONB."""
    seed = await seed_full_dorm(dorm_db)
    pool = dorm_db
    booking = seed.bookings[0]
    await pool.execute(
        pgd.insert(BankTransfer).values(
            BankTransfer(
                booking_id=booking.booking_id,
                amount=Decimal("99.50"),
                iban="DE89370400440532013000",
            )
        )
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _GuestBrief:
        email: str
        first_name: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _PayBrief:
        payment_id: int
        amount: Decimal

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingFullJson:
        booking_id: int
        reference_code: str
        guest: _GuestBrief
        dormitory: Dormitory | None
        payments: list[Payment]
        charge_kinds: list[ChargeKindType]
        recent_payments: list[_PayBrief]
        limited_kinds: list[ChargeKindType]

    def _full_q(booking_id: int | None = None) -> pgt.Select[_BookingFullJson]:
        q = pgd.select(Booking)
        if booking_id is not None:
            q = q.where(Booking.booking_id == booking_id)
        return (
            q.join(Guest)
            .left_join(Dormitory)
            .include(pgd.include(Payment, alias="payments", order_by=(Payment.payment_id.asc(),)))
            .include(
                pgd.include(
                    ChargeKindType,
                    through=Charge,
                    alias="charge_kinds",
                    order_by=(ChargeKindType.code.asc(),),
                )
            )
            .include(
                pgd.include(
                    Payment, alias="recent_payments", order_by=(Payment.payment_id.asc(),), limit=1
                )
            )
            .include(
                pgd.include(
                    ChargeKindType,
                    through=Charge,
                    alias="limited_kinds",
                    order_by=(ChargeKindType.code.asc(),),
                    limit=1,
                )
            )
            .order_by(Booking.booking_id.asc())
            .into(_BookingFullJson)
        )

    stmt = _full_q()
    rows_json = json.loads(await pool.json(stmt))
    assert len(rows_json) == len(seed.bookings)
    first = rows_json[0]
    assert first["booking_id"] == booking.booking_id
    # Guest.email uses LowerEmail TypeDecorator; must still lowercase in nested JSON.
    assert first["guest"]["email"] == first["guest"]["email"].lower()
    assert first["dormitory"] is not None
    # Embedded Table + STI Payment collection redacts secret=True BankTransfer.iban.
    transfers = [p for p in first["payments"] if "iban" in p]
    assert transfers
    assert all(p["iban"] == "<redacted>" for p in transfers)
    assert isinstance(first["charge_kinds"], list)
    assert len(first["recent_payments"]) <= 1
    assert len(first["limited_kinds"]) <= 1

    # json_one / json_one_or_none on nested carrier (1 row, 0 rows, >1 rows).
    one_stmt = _full_q(booking.booking_id)
    one_obj = json.loads(await pool.json_one(one_stmt))
    assert one_obj == first
    assert json.loads(await pool.json_one_or_none(one_stmt) or b"null") == first

    missing_stmt = _full_q(-999_999)
    assert await pool.json_one_or_none(missing_stmt) is None
    with pytest.raises(pgd.errors.NoResultError):
        await pool.json_one(missing_stmt)
    if len(seed.bookings) > 1:
        with pytest.raises(pgd.errors.MultipleResultsError):
            await pool.json_one(stmt)

    # Nullable LEFT JOIN Child DTO + Table | None emitting JSON null.
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingNullableLinks:
        booking_id: int
        guest: _GuestBrief | None
        dormitory: Dormitory | None

    null_links_q = (
        pgd.select(Booking)
        .where(Booking.booking_id == booking.booking_id)
        .left_join(Guest, on=Guest.guest_id == -1)
        .left_join(Dormitory, on=Dormitory.dormitory_id == -1)
        .into(_BookingNullableLinks)
    )
    null_obj = json.loads(await pool.json_one(null_links_q))
    assert null_obj == {"booking_id": booking.booking_id, "guest": None, "dormitory": None}

    # Embedded STI Table + TypeTable (non-null & null), JSONB STI + TypeDecorator collections.
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomWithCat:
        room_id: int
        cat: RoomCategoryType | None

    cat_obj = json.loads(
        await pool.json_one(
            pgd.select(Room)
            .where(Room.room_id == seed.rooms[0].room_id)
            .left_join(RoomCategoryType)
            .into(_RoomWithCat)
        )
    )
    assert cat_obj["cat"] == int(seed.rooms[0].room_category_type_id)
    null_cat_obj = json.loads(
        await pool.json_one(
            pgd.select(Room)
            .where(Room.room_id == seed.rooms[0].room_id)
            .left_join(RoomCategoryType, on=RoomCategoryType.code == "__none__")
            .into(_RoomWithCat)
        )
    )
    assert null_cat_obj["cat"] is None

    await pool.execute(
        pgd.delete(BookingGuest).where(BookingGuest.booking_id == seed.bookings[-1].booking_id)
    )
    await pool.execute(
        pgd.insert(BookingGuest)
        .values(BookingGuest(booking_id=booking.booking_id, guest_id=seed.guests[0].guest_id))
        .on_conflict_do_nothing()
    )

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingStiAndDecorated:
        booking_id: int
        first_payment: Payment | None
        limited_payments: list[Payment]
        companions_col: list[_GuestBrief]
        companions_lim: list[_GuestBrief]

    pay_lim = Payment.alias("pay_lim")
    sti_dec_q = (
        pgd.select(Booking)
        .left_join(Payment, on=Payment.booking_id == Booking.booking_id)
        .include(
            pgd.include(
                pay_lim,
                alias="limited_payments",
                order_by=(pay_lim.payment_id.desc(),),
                limit=1,
            )
        )
        .include(
            pgd.include(
                Guest,
                through=BookingGuest,
                alias="companions_col",
                order_by=(Guest.guest_id.asc(),),
            )
        )
        .include(
            pgd.include(
                Guest,
                through=BookingGuest,
                alias="companions_lim",
                order_by=(Guest.guest_id.asc(),),
                limit=1,
            )
        )
        .order_by(Booking.booking_id.asc(), Payment.payment_id.desc())
        .into(_BookingStiAndDecorated)
    )
    sti_rows = json.loads(await pool.json(sti_dec_q))
    assert sti_rows
    assert any(
        (p := r["first_payment"]) is not None and p.get("iban") == "<redacted>" for r in sti_rows
    )
    assert any(
        r["limited_payments"] and r["limited_payments"][0].get("iban") == "<redacted>"
        for r in sti_rows
    )
    assert any(r["companions_col"] and r["companions_lim"] for r in sti_rows)
    assert any(r["companions_col"] == [] and r["companions_lim"] == [] for r in sti_rows)

    # ReadPool + JSONB TableCollection (Room has text[] amenities -> JSONB fallback).
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormRoomsFull:
        dormitory_id: int
        rooms: list[Room]

    dorm_rooms_q = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .order_by(Dormitory.dormitory_id.asc())
        .into(_DormRoomsFull)
    )
    ro_pool = dorm_db.read_only()
    ro_parsed = json.loads(await ro_pool.json(dorm_rooms_q))
    assert len(ro_parsed) == len(seed.dormitories)
    assert isinstance(ro_parsed[0]["rooms"][0]["amenities"], list)

    # Non-UTC TIMESTAMPTZ + DATE + Decimal vectorized insert_many parity.
    tz_plus2 = timezone(timedelta(hours=2))
    shift_dt = datetime(2026, 6, 15, 14, 30, 0, 123456, tzinfo=tz_plus2)
    inserted_shifts = await pool.all(
        pgd.insert_many(
            SecurityShift,
            [
                SecurityShift(shift_code="TZ-PLUS2", closed_at=shift_dt),
                SecurityShift(shift_code="TZ-NULL", closed_at=None),
            ],
        ).returning(SecurityShift)
    )
    by_code = {s.shift_code: s.closed_at for s in inserted_shifts}
    assert by_code["TZ-PLUS2"] == shift_dt.astimezone(UTC)
    assert by_code["TZ-NULL"] is None
