"""Cross-output-path equivalence matrix on live PostgreSQL 18.

Verifies that Direct Slot Hydration, DTO hydration, typed tuple projections,
Wire JSON Transcoding (`JsonMode.CLIENT`), Server JSON Aggregation (`JsonMode.SERVER`),
Arrow (`arrow()` / `copy_to_arrow()`), unnamed statements, and transaction-pooler
mode all return canonically identical values across a boundary-value corpus.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import pyarrow as pa
import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Bath,
    DoorEvent,
    Dormitory,
    Guest,
    GuestReview,
    Room,
    RoomCategory,
    SecurityShift,
    Species,
)
from tests.test_support.factories import DormSeededEnv

_NIL_UUID = UUID("00000000-0000-0000-0000-000000000000")
_MAX_UUID = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
_V7_UUID = UUID("0196a5d0-7c2a-7b8e-9f10-3a4b5c6d7e8f")


def _u(n: int) -> UUID:
    return UUID(f"0196a5d0-7c2a-7b8e-9f10-3a4b5c6d{n:04x}")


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
            public_id=_NIL_UUID,
            first_name="r01",
            last_name="min",
            phone="",
            birth_date=date(1970, 1, 1),
            peanut_points=-9_223_372_036_854_775_808,
            marketing_opt_in=True,
        ),
        Guest(
            email="r02_int8_max@dorm.test",
            public_id=_MAX_UUID,
            first_name="r02",
            last_name="max",
            phone="plain ascii",
            birth_date=date(1999, 12, 31),
            peanut_points=9_223_372_036_854_775_807,
            marketing_opt_in=False,
        ),
        Guest(
            email="r03_quotes_nl@dorm.test",
            public_id=_V7_UUID,
            first_name="r03",
            last_name="esc",
            phone='a"b\\c\nd\t',
            birth_date=date(2026, 6, 15),
            peanut_points=0,
            marketing_opt_in=True,
        ),
        Guest(
            email="r04_unicode@dorm.test",
            public_id=_u(4),
            first_name="🐘 café",
            last_name="日本語",
            phone="🐘 café 日本語",
            birth_date=date(2000, 1, 1),
            peanut_points=42,
            marketing_opt_in=True,
        ),
        Guest(
            email="r05_nulls@dorm.test",
            public_id=_u(5),
            first_name="r05",
            last_name="nulls",
            phone=None,
            birth_date=None,
            peanut_points=0,
            marketing_opt_in=False,
        ),
        Guest(
            email="r06_neg_one@dorm.test",
            public_id=_u(6),
            first_name="r06",
            last_name="neg",
            phone='"""\\\\\n\r\t',
            birth_date=date(2024, 2, 29),
            peanut_points=-1,
            marketing_opt_in=False,
        ),
        Guest(
            email="r07_large_neg@dorm.test",
            public_id=_u(7),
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


def _norm_json(val: object) -> object:
    if isinstance(val, str):
        return json.loads(val)
    return val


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


async def _assert_json_modes(pool: pg.Pool, expected: list[dict[str, object]]) -> None:
    q = pg.select(Guest).order_by(Guest.email.asc())
    assert _parse_json_guests(await pool.json(q, mode=pg.enums.JsonMode.CLIENT)) == expected
    assert _parse_json_guests(await pool.json(q, mode=pg.enums.JsonMode.SERVER)) == expected

    one_q = pg.select(Guest).where(Guest.email == "r03_quotes_nl@dorm.test")
    empty_q = pg.select(Guest).where(Guest.email.is_null())
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        one_raw = await pool.json_one(one_q, mode=mode)
        assert _canonicalize_guest(json.loads(one_raw, parse_float=Decimal)) == expected[2]
        assert await pool.json(empty_q, mode=mode) == b"[]"
        with pytest.raises(pg.NoResultError):
            await pool.json_one(empty_q, mode=mode)
        with pytest.raises(pg.MultipleResultsError):
            await pool.json_one(q, mode=mode)

    ins_ret = (
        pg.insert(Guest)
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
    dml_obj = json.loads(await pool.json_one(ins_ret, mode=pg.enums.JsonMode.SERVER))
    assert dml_obj == {
        "email": "r99_dml_server_json@dorm.test",
        "peanut_points": 77,
        "marketing_opt_in": True,
    }
    await pool.execute(pg.delete(Guest).where(Guest.email == "r99_dml_server_json@dorm.test"))


async def _assert_arrow_and_empty(pool: pg.Pool, expected: list[dict[str, object]]) -> None:
    q = pg.select(Guest).order_by(Guest.email.asc())
    arrow_tbl = pa.table(await pool.arrow(q))
    arrow_rows = [_canonicalize_guest(r) for r in arrow_tbl.to_pylist()]
    assert arrow_rows == expected

    copy_tbl = pa.table(await pool.copy_to_arrow(pg.select(Guest)))
    copy_rows = sorted(
        [_canonicalize_guest(r) for r in copy_tbl.to_pylist()],
        key=lambda r: str(r["email"]),
    )
    assert copy_rows == expected

    empty_q = pg.select(Guest).where(Guest.email.is_null())
    assert await pool.all(empty_q) == []
    assert pa.table(await pool.arrow(empty_q)).num_rows == 0
    assert pa.table(await pool.copy_to_arrow(empty_q)).num_rows == 0


async def _assert_extended_dorm_types(pool: pg.Pool, guest_id: int) -> None:
    """Verify Numeric, Jsonb, Float8, Timestamptz, Time, and Int4 boundaries across paths."""
    reviews = [
        GuestReview(
            guest_id=guest_id,
            title="rev01",
            body="",
            score=Decimal("0.000000"),
            featured=True,
            meta={},
        ),
        GuestReview(
            guest_id=guest_id,
            title="rev02",
            body="🐘 café 日本語",
            score=Decimal("12345678901234.567890"),
            featured=False,
            meta={"nested": {"k": [1, True, None, "v"]}, "empty": {}},
        ),
        GuestReview(
            guest_id=guest_id,
            title="rev03",
            body='a"b\\c\nd\t',
            score=Decimal("-9876543210.123456"),
            featured=True,
            meta={"empty_str": "", "lang": "日本語"},
        ),
    ]
    await pool.insert_many(reviews)
    rev_q = pg.select(GuestReview).order_by(GuestReview.title.asc())

    def norm_rev(r: dict[str, object]) -> dict[str, object]:
        return {
            "title": str(r["title"]),
            "body": str(r["body"]),
            "score": Decimal(str(r["score"])),
            "featured": r["featured"],
            "meta": _norm_json(r["meta"]),
        }

    exp_rev = [
        norm_rev(
            {
                "title": r.title,
                "body": r.body,
                "score": r.score,
                "featured": r.featured,
                "meta": r.meta,
            }
        )
        for r in reviews
    ]
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(rev_q, mode=mode), parse_float=Decimal)
        assert [norm_rev(item) for item in parsed] == exp_rev
    assert [norm_rev(r) for r in pa.table(await pool.arrow(rev_q)).to_pylist()] == exp_rev
    assert (
        sorted(
            [
                norm_rev(r)
                for r in pa.table(await pool.copy_to_arrow(pg.select(GuestReview))).to_pylist()
            ],
            key=lambda r: str(r["title"]),
        )
        == exp_rev
    )

    # Time, Int4, Float8, Timestamptz (with microseconds & NULLs)
    dorms = await pool.all(
        pg.insert_many(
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
    dorm_q = pg.select(Dormitory).order_by(Dormitory.code.asc())
    exp_times = [(d.code, d.check_in, d.check_out) for d in dorms]
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(dorm_q, mode=mode))
        assert [
            (r["code"], _norm_time(r["check_in"]), _norm_time(r["check_out"])) for r in parsed
        ] == exp_times
    assert [
        (r["code"], _norm_time(r["check_in"]), _norm_time(r["check_out"]))
        for r in pa.table(await pool.arrow(dorm_q)).to_pylist()
    ] == exp_times

    room = await pool.one(
        pg.insert(Room)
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
        await pool.execute(
            pg.insert(Bath).values(
                Bath(room_id=room.room_id, installed_on=date(2026, 1, 1), capacity_liters=cap)
            )
        )
    bath_q = pg.select(Bath).order_by(Bath.capacity_liters.asc())
    exp_caps = [-2_147_483_648, -7, 0, 2_147_483_647]
    assert [b.capacity_liters for b in await pool.all(bath_q)] == exp_caps
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        assert [
            r["capacity_liters"] for r in json.loads(await pool.json(bath_q, mode=mode))
        ] == exp_caps
    assert [
        r["capacity_liters"] for r in pa.table(await pool.arrow(bath_q)).to_pylist()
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
    ev_q = pg.select(DoorEvent).order_by(DoorEvent.badge_code.asc())
    exp_ev = [(e.badge_code, e.scanned_at, e.weight_kg) for e in events]
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(ev_q, mode=mode))
        assert [
            (r["badge_code"], _norm_dt(r["scanned_at"]), float(r["weight_kg"])) for r in parsed
        ] == exp_ev
    assert [
        (r["badge_code"], _norm_dt(r["scanned_at"]), float(r["weight_kg"]))
        for r in pa.table(await pool.arrow(ev_q)).to_pylist()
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
    sh_q = pg.select(SecurityShift).order_by(SecurityShift.shift_code.asc())
    exp_sh = [("S1", None), ("S2", datetime(2000, 1, 1, 0, 0, 0, 1, tzinfo=UTC))]
    for mode in (pg.enums.JsonMode.CLIENT, pg.enums.JsonMode.SERVER):
        parsed = json.loads(await pool.json(sh_q, mode=mode))
        assert [(r["shift_code"], _norm_dt(r["closed_at"])) for r in parsed] == exp_sh
    assert [
        (r["shift_code"], _norm_dt(r["closed_at"]))
        for r in pa.table(await pool.arrow(sh_q)).to_pylist()
    ] == exp_sh


@pytest.mark.pg(">=18")
async def test_cross_output_path_equivalence_matrix(dorm_db: TestDB) -> None:
    corpus = _guest_corpus()
    inserted = await dorm_db.insert_many(corpus)
    expected = [_from_guest(r) for r in corpus]
    q = pg.select(Guest).order_by(Guest.email.asc())

    # 1. Direct Slot Hydration
    slot_rows = await dorm_db.all(q)
    assert [_from_guest(r) for r in slot_rows] == expected

    # 2. Dataclass DTO hydration (.into())
    dto_rows = await dorm_db.all(q.into(GuestBoundaryDto))
    assert [_from_guest(r) for r in dto_rows] == expected

    # 3. 8-column typed tuple projection
    tuple_rows = await dorm_db.all(
        pg.select(Guest)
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

    # 6. Arrow (arrow() & copy_to_arrow()) and empty result invariants
    await _assert_arrow_and_empty(dorm_db, expected)

    # 6b. Numeric, Jsonb, Time, Int4, Float8, Timestamptz (with NULLs) equivalence
    await _assert_extended_dorm_types(dorm_db, inserted[0].guest_id)

    # 7. Unnamed statements & transaction-pooler mode
    async with await pg.Pool.connect(
        dorm_db.dsn,
        prepared_statements=False,
    ) as unnamed_pool:
        assert [_from_guest(r) for r in await unnamed_pool.all(q)] == expected
        assert (
            _parse_json_guests(await unnamed_pool.json(q, mode=pg.enums.JsonMode.SERVER))
            == expected
        )

    async with await pg.Pool.connect(
        dorm_db.dsn,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    ) as tx_pool:
        assert [_from_guest(r) for r in await tx_pool.all(q)] == expected
        assert _parse_json_guests(await tx_pool.json(q, mode=pg.enums.JsonMode.CLIENT)) == expected
        assert _parse_json_guests(await tx_pool.json(q, mode=pg.enums.JsonMode.SERVER)) == expected


async def test_nested_json_matches_select_include(dorm_seeded: DormSeededEnv) -> None:
    from dataclasses import dataclass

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
    parents = (
        pg.select(Dormitory)
        .columns(Dormitory.dormitory_id, Dormitory.code)
        .order_by(Dormitory.dormitory_id.asc())
    )
    children = (
        pg.select(Room)
        .columns(Room.room_id, Room.dormitory_id, Room.number)
        .order_by(Room.room_id.asc())
    )
    rust_bytes = await pool.nested_json(
        parents, children, on=(Dormitory.dormitory_id, Room.dormitory_id), alias="rooms"
    )
    included = await pool.all(
        pg.select(Dormitory)
        .include(Room, alias="rooms", order_by=(Room.room_id.asc(),))
        .order_by(Dormitory.dormitory_id.asc())
        .into(_DormWithRooms)
    )
    expected = [
        {
            "dormitory_id": d.dormitory_id,
            "code": d.code,
            "rooms": [{"room_id": r.room_id, "number": r.number} for r in d.rooms],
        }
        for d in included
    ]
    assert json.loads(rust_bytes) == expected
    async with pool.read_transaction() as tx:
        tx_bytes = await tx.nested_json(
            parents, children, on=(Dormitory.dormitory_id, Room.dormitory_id), alias="rooms"
        )
    assert json.loads(tx_bytes) == expected
