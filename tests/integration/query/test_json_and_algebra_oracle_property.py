"""Live-PG 18/19 Hypothesis oracle for JsonMode SERVER/CLIENT parity and query algebra."""

import json
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import pgdorm as pgd
from pgdorm.enums import JsonMode
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Guest, Room, RoomCategory, Species

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, kw_only=True, slots=True)
class _RoomBrief:
    room_id: int
    number: str
    floor: int
    amenities: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormWithRooms:
    dormitory_id: int
    code: str
    country: str
    city_tax: Decimal
    rooms: list[_RoomBrief]


@dataclass(frozen=True, kw_only=True, slots=True)
class AlgebraCase:
    min_points: int
    max_points: int
    species: tuple[Species, ...]
    require_phone: bool | None
    marketing_opt_in: bool | None
    order_desc: bool
    limit: int | None
    offset: int
    dorm_countries: tuple[str, ...]


_ALGEBRA_CASE_ST = st.builds(
    AlgebraCase,
    min_points=st.integers(min_value=-10, max_value=120),
    max_points=st.integers(min_value=-10, max_value=120),
    species=st.lists(
        st.sampled_from([Species.SAVANNA, Species.FOREST, Species.PYGMY]),
        min_size=0,
        max_size=3,
        unique=True,
    ).map(tuple),
    require_phone=st.sampled_from([None, True, False]),
    marketing_opt_in=st.sampled_from([None, True, False]),
    order_desc=st.booleans(),
    limit=st.sampled_from([None, 0, 1, 2, 5, 10]),
    offset=st.integers(min_value=0, max_value=4),
    dorm_countries=st.lists(
        st.sampled_from(["PT", "ES", "DE", "ZZ"]),
        min_size=0,
        max_size=4,
        unique=True,
    ).map(tuple),
)

_SEEDED_SCHEMAS: set[str] = set()


async def _ensure_seeded(dorm_db: TestDB) -> None:
    if dorm_db.schema in _SEEDED_SCHEMAS and await dorm_db.exists(pgd.select(Guest)):
        return
    dorms = await dorm_db.all(
        pgd.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="LIS",
                    name="Lisbon Trunk House",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    city_tax=Decimal("4.50"),
                    opened_on=date(2024, 1, 1),
                ),
                Dormitory(
                    code="MAD",
                    name="Madrid Oasis",
                    city="Madrid",
                    country="ES",
                    timezone="Europe/Madrid",
                    city_tax=Decimal("0.00"),
                    opened_on=date(2025, 3, 15),
                ),
                Dormitory(
                    code="BER",
                    name="Berlin Empty Wing",
                    city="Berlin",
                    country="DE",
                    timezone="Europe/Berlin",
                    city_tax=Decimal("12.75"),
                    opened_on=date(2026, 6, 1),
                ),
            ],
        ).returning(Dormitory)
    )
    by_code = {d.code: d.dormitory_id for d in dorms}
    await dorm_db.execute(
        pgd.insert_many(
            Room,
            [
                Room(
                    dormitory_id=by_code["LIS"],
                    number="101",
                    floor=1,
                    room_category_type_id=RoomCategory.BUNK,
                    max_guests=2,
                    amenities=["mud_spa", "skylight"],
                ),
                Room(
                    dormitory_id=by_code["LIS"],
                    number="202",
                    floor=2,
                    room_category_type_id=RoomCategory.PENTHOUSE,
                    max_guests=4,
                    amenities=[],
                ),
                Room(
                    dormitory_id=by_code["MAD"],
                    number="301",
                    floor=3,
                    room_category_type_id=RoomCategory.PRIVATE,
                    max_guests=1,
                    amenities=['quote"tag', "café 🐘"],
                ),
            ],
        )
    )
    await dorm_db.execute(
        pgd.insert_many(
            Guest,
            [
                Guest(
                    email="ada@algebra.test",
                    first_name="Ada",
                    last_name="Savanna",
                    phone="+351-100",
                    country="PT",
                    birth_date=date(1995, 5, 1),
                    species_type_id=Species.SAVANNA,
                    peanut_points=0,
                    marketing_opt_in=True,
                ),
                Guest(
                    email="bram@algebra.test",
                    first_name="Bram 🐘",
                    last_name='O"Brien\\Jr',
                    phone=None,
                    country="ES",
                    birth_date=None,
                    species_type_id=Species.FOREST,
                    peanut_points=45,
                    marketing_opt_in=False,
                ),
                Guest(
                    email="clara@algebra.test",
                    first_name="Clara\nLine",
                    last_name="Pygmy",
                    phone="",
                    country="DE",
                    birth_date=date(2020, 2, 29),
                    species_type_id=Species.PYGMY,
                    peanut_points=90,
                    marketing_opt_in=True,
                ),
                Guest(
                    email="dante@algebra.test",
                    first_name="Dante",
                    last_name="Forest",
                    phone=None,
                    country="PT",
                    birth_date=date(2001, 12, 31),
                    species_type_id=Species.FOREST,
                    peanut_points=120,
                    marketing_opt_in=True,
                ),
                Guest(
                    email="eva@algebra.test",
                    first_name="Eva",
                    last_name="Null",
                    phone="+49-555",
                    country=None,
                    birth_date=date(1980, 7, 4),
                    species_type_id=Species.SAVANNA,
                    peanut_points=-5,
                    marketing_opt_in=False,
                ),
            ],
        )
    )
    if dorm_db.schema is not None:
        _SEEDED_SCHEMAS.add(dorm_db.schema)


def _canon_guest_json(item: dict[str, object]) -> dict[str, object]:
    raw_date = item["birth_date"]
    return {
        "guest_id": int(str(item["guest_id"])),
        "public_id": UUID(str(item["public_id"])),
        "email": str(item["email"]),
        "first_name": str(item["first_name"]),
        "phone": item["phone"],
        "birth_date": None if raw_date is None else date.fromisoformat(str(raw_date)),
        "peanut_points": int(str(item["peanut_points"])),
        "marketing_opt_in": item["marketing_opt_in"],
    }


def _canon_dorm_include(item: dict[str, object]) -> dict[str, object]:
    raw_rooms = item["rooms"]
    assert isinstance(raw_rooms, list)
    return {
        "dormitory_id": int(str(item["dormitory_id"])),
        "code": str(item["code"]),
        "country": str(item["country"]),
        "city_tax": Decimal(str(item["city_tax"])),
        "rooms": [
            {
                "room_id": int(str(r["room_id"])),
                "number": str(r["number"]),
                "floor": int(str(r["floor"])),
                "amenities": list(r["amenities"]),
            }
            for r in raw_rooms
        ],
    }


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(case=_ALGEBRA_CASE_ST)
async def test_json_mode_parity_and_query_algebra_oracle(
    dorm_db: TestDB,
    case: AlgebraCase,
) -> None:
    await _ensure_seeded(dorm_db)

    lo, hi = sorted((case.min_points, case.max_points))
    pred_a = (Guest.peanut_points >= lo) & (Guest.peanut_points <= hi)
    pred_b = Guest.species_type_id.in_any(list(case.species))
    if case.require_phone is True:
        pred_b = pred_b & Guest.phone.is_not_null()
    elif case.require_phone is False:
        pred_b = pred_b & Guest.phone.is_null()
    if case.marketing_opt_in is not None:
        pred_a = pred_a & (Guest.marketing_opt_in == case.marketing_opt_in)

    order_spec = Guest.guest_id.desc() if case.order_desc else Guest.guest_id.asc()

    # 1. Conjunction identity: where(A & B) == where(A).where(B)
    q_combined = pgd.select(Guest).where(pred_a & pred_b).order_by(order_spec)
    q_chained = pgd.select(Guest).where(pred_a).where(pred_b).order_by(order_spec)

    rows_combined = await dorm_db.all(q_combined)
    rows_chained = await dorm_db.all(q_chained)
    assert rows_combined == rows_chained

    # 2. Count, exists, and scalars (non-null + nullable) algebraic identities
    total_cnt = await dorm_db.scalar(
        pgd.select(Guest).columns(pgd.fn.count()).where(pred_a & pred_b)
    )
    assert total_cnt == len(rows_combined)
    assert await dorm_db.exists(q_combined) is (len(rows_combined) > 0)
    assert await dorm_db.scalars(q_combined.columns(Guest.email)) == [
        g.email for g in rows_combined
    ]
    assert await dorm_db.scalars(q_combined.columns(Guest.phone)) == [
        g.phone for g in rows_combined
    ]

    # 3. JsonMode.SERVER vs JsonMode.CLIENT parity under LIMIT/OFFSET + empty/single-row cases
    q_paged = (
        pgd.select(Guest)
        .columns(
            Guest.guest_id,
            Guest.public_id,
            Guest.email,
            Guest.first_name,
            Guest.phone,
            Guest.birth_date,
            Guest.peanut_points,
            Guest.marketing_opt_in,
        )
        .where(pred_a & pred_b)
        .order_by(order_spec)
        .offset(case.offset)
    )
    if case.limit is not None:
        q_paged = q_paged.limit(case.limit)

    srv_raw = await dorm_db.json(q_paged, mode=JsonMode.SERVER)
    cli_raw = await dorm_db.json(q_paged, mode=JsonMode.CLIENT)
    srv_items = [_canon_guest_json(r) for r in json.loads(srv_raw, parse_float=Decimal)]
    cli_items = [_canon_guest_json(r) for r in json.loads(cli_raw, parse_float=Decimal)]
    assert srv_items == cli_items

    expected_slice = rows_combined[
        case.offset : None if case.limit is None else case.offset + case.limit
    ]
    assert [r["email"] for r in srv_items] == [g.email for g in expected_slice]

    if not expected_slice:
        assert srv_raw == b"[]"
        assert cli_raw == b"[]"
        assert await dorm_db.json_one_or_none(q_paged, mode=JsonMode.SERVER) is None
        assert await dorm_db.json_one_or_none(q_paged, mode=JsonMode.CLIENT) is None
    elif len(expected_slice) == 1:
        one_srv = json.loads(
            await dorm_db.json_one(q_paged, mode=JsonMode.SERVER), parse_float=Decimal
        )
        one_cli = json.loads(
            await dorm_db.json_one(q_paged, mode=JsonMode.CLIENT), parse_float=Decimal
        )
        assert _canon_guest_json(one_srv) == _canon_guest_json(one_cli) == srv_items[0]

    # 4. Nested .include() JsonMode.SERVER vs JsonMode.CLIENT vs hydrated .all() parity
    inc_q = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .where(Dormitory.country.in_any(list(case.dorm_countries)))
        .order_by(Dormitory.code.desc() if case.order_desc else Dormitory.code.asc())
        .into(_DormWithRooms)
    )
    hydrated_dorms = await dorm_db.all(inc_q)
    expected_nested = [
        {
            "dormitory_id": d.dormitory_id,
            "code": d.code,
            "country": d.country,
            "city_tax": d.city_tax,
            "rooms": [
                {
                    "room_id": r.room_id,
                    "number": r.number,
                    "floor": r.floor,
                    "amenities": list(r.amenities),
                }
                for r in d.rooms
            ],
        }
        for d in hydrated_dorms
    ]
    inc_srv = [
        _canon_dorm_include(item)
        for item in json.loads(await dorm_db.json(inc_q, mode=JsonMode.SERVER), parse_float=Decimal)
    ]
    inc_cli = [
        _canon_dorm_include(item)
        for item in json.loads(await dorm_db.json(inc_q, mode=JsonMode.CLIENT), parse_float=Decimal)
    ]
    assert inc_srv == inc_cli == expected_nested


@dataclass(frozen=True, kw_only=True, slots=True)
class _SetLeaf:
    values: tuple[int, ...]
    order_desc: bool | None = None
    limit: int | None = None
    offset: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class _SetBin:
    op: str
    left: _SetLeaf | _SetBin
    right: _SetLeaf | _SetBin
    order_desc: bool | None = None
    limit: int | None = None
    offset: int = 0


_SET_OPS = ("union", "union_all", "intersect", "intersect_all", "except", "except_all")
_SET_POINTS = (-5, 0, 45, 90, 120, 999)


def _set_leaf_st() -> st.SearchStrategy[_SetLeaf]:
    return st.builds(
        _SetLeaf,
        values=st.lists(st.sampled_from(_SET_POINTS), min_size=0, max_size=4, unique=True).map(
            tuple
        ),
        order_desc=st.sampled_from([None, False, True]),
        limit=st.sampled_from([None, 1, 2, 3]),
        offset=st.sampled_from([0, 1]),
    )


_SET_SUB_ST: st.SearchStrategy[_SetLeaf | _SetBin] = st.recursive(
    _set_leaf_st(),
    lambda child: st.builds(
        _SetBin,
        op=st.sampled_from(_SET_OPS),
        left=child,
        right=child,
        order_desc=st.sampled_from([None, False, True]),
        limit=st.sampled_from([None, 1, 2, 3]),
        offset=st.sampled_from([0, 1]),
    ),
    max_leaves=4,
)
_SET_TREE_ST: st.SearchStrategy[_SetBin] = st.builds(
    _SetBin,
    op=st.sampled_from(_SET_OPS),
    left=_SET_SUB_ST,
    right=_SET_SUB_ST,
    order_desc=st.sampled_from([None, False, True]),
    limit=st.sampled_from([None, 1, 2, 3]),
    offset=st.sampled_from([0, 1]),
)


def _apply_slice(
    rows: list[int], order_desc: bool | None, limit: int | None, offset: int
) -> list[int]:
    if order_desc is None:
        return rows
    ordered = sorted(rows, reverse=order_desc)
    return ordered[offset : None if limit is None else offset + limit]


def _eval_set_tree_py(node: _SetLeaf | _SetBin, bag: list[int]) -> list[int]:
    if isinstance(node, _SetLeaf):
        vals = set(node.values)
        rows = [x for x in bag if x in vals]
        return _apply_slice(rows, node.order_desc, node.limit, node.offset)
    left = _eval_set_tree_py(node.left, bag)
    right = _eval_set_tree_py(node.right, bag)
    if node.op == "union":
        res = list(set(left) | set(right))
    elif node.op == "union_all":
        res = left + right
    elif node.op == "intersect":
        res = list(set(left) & set(right))
    elif node.op == "intersect_all":
        res = list((Counter(left) & Counter(right)).elements())
    elif node.op == "except":
        res = list(set(left) - set(right))
    else:
        res = list((Counter(left) - Counter(right)).elements())
    return _apply_slice(res, node.order_desc, node.limit, node.offset)


def _build_set_tree_pg(node: _SetLeaf | _SetBin) -> pgd.query.ReadQuery[tuple[int]]:
    if isinstance(node, _SetLeaf):
        sel = (
            pgd.select(Guest)
            .columns(Guest.peanut_points)
            .where(Guest.peanut_points.in_any(list(node.values)))
            .allow_seq_scan(reason="set-op oracle")
        )
        if node.order_desc is not None:
            ord_col = Guest.peanut_points.desc() if node.order_desc else Guest.peanut_points.asc()
            sel = sel.order_by(ord_col)
            if node.limit is not None:
                sel = sel.limit(node.limit)
            if node.offset:
                sel = sel.offset(node.offset, reason="set-op oracle")
        return sel
    left_q = _build_set_tree_pg(node.left)
    right_q = _build_set_tree_pg(node.right)
    builders = {
        "union": pgd.union,
        "union_all": pgd.union_all,
        "intersect": pgd.intersect,
        "intersect_all": pgd.intersect_all,
        "except": pgd.except_,
        "except_all": pgd.except_all,
    }
    so = builders[node.op](left_q, right_q)
    if node.order_desc is not None:
        so = so.order_by(
            Guest.peanut_points.desc() if node.order_desc else Guest.peanut_points.asc()
        )
        if node.limit is not None:
            so = so.limit(node.limit)
        if node.offset:
            so = so.offset(node.offset, reason="set-op oracle")
    return so


@settings(
    max_examples=35,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(tree=_SET_TREE_ST)
async def test_nested_set_op_tree_oracle_live(dorm_db: TestDB, tree: _SetBin) -> None:
    """Random nested set-op trees (with/without ORDER BY/LIMIT/OFFSET) match Python on PG 19."""
    await _ensure_seeded(dorm_db)
    bag = list(await dorm_db.scalars(pgd.select(Guest).columns(Guest.peanut_points)))
    expected = sorted(_eval_set_tree_py(tree, bag))
    q = _build_set_tree_pg(tree)

    # 1. Direct execution
    got_direct = sorted(await dorm_db.scalars(q))
    assert got_direct == expected

    # 2. Wrapped in CTE
    set_cte = pgd.cte("set_tree", q)
    got_cte = sorted(
        await dorm_db.scalars(
            pgd.select(set_cte)
            .columns(set_cte.col("peanut_points", int))
            .allow_seq_scan(reason="oracle")
        )
    )
    assert got_cte == expected

    # 3. Wrapped in EXISTS
    got_exists = await dorm_db.scalar(pgd.select_expr(pgd.exists(q)))
    assert got_exists is bool(expected)

    # 4. Wrapped in IN subquery and scalar subquery (with LIMIT 1)
    expected_distinct = sorted(set(expected))
    got_in = sorted(
        set(
            await dorm_db.scalars(
                pgd.select(Guest)
                .columns(Guest.peanut_points)
                .where(pgd.in_subquery(Guest.peanut_points, q))
                .allow_seq_scan(reason="oracle")
            )
        )
    )
    assert got_in == expected_distinct

    if expected:
        assert isinstance(q, pgd.query.SetOp)
        empty_sel = (
            pgd.select(Guest).columns(Guest.peanut_points).where(Guest.peanut_points == -999999)
        )
        top_q = pgd.union_all(q, empty_sel).order_by(Guest.peanut_points.asc()).limit(1)
        got_sub = await dorm_db.scalar(pgd.select_expr(pgd.subquery(top_q, pg_type="int8")))
        assert got_sub == expected[0]
