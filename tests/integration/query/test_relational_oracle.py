from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Guest, Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]

_SCORE_EPOCH = date(2026, 1, 10)


@dataclass(frozen=True, kw_only=True, slots=True)
class _GroupRow:
    gid: int
    code: str


@dataclass(frozen=True, kw_only=True, slots=True)
class _DormRow:
    did: int
    gid: int | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestRow:
    iid: int
    group_code: str | None
    tag: str | None
    score: int | None


# --- Pure-Python 3-valued SQL logic reference oracle ---


def _sql_and(a: bool | None, b: bool | None) -> bool | None:
    if a is False or b is False:
        return False
    if a is True and b is True:
        return True
    return None


def _sql_or(a: bool | None, b: bool | None) -> bool | None:
    if a is True or b is True:
        return True
    if a is False and b is False:
        return False
    return None


def _sql_not(a: bool | None) -> bool | None:
    return None if a is None else (not a)


def _sql_eq(a: object | None, b: object | None) -> bool | None:
    return None if (a is None or b is None) else (a == b)


def _sql_ne(a: object | None, b: object | None) -> bool | None:
    return _sql_not(_sql_eq(a, b))


def _sql_lt(a: int | None, b: int | None) -> bool | None:
    return None if (a is None or b is None) else (a < b)


def _sql_between(v: int | None, lo: int, hi: int) -> bool | None:
    return None if v is None else (lo <= v <= hi)


def _sql_in_any(v: object | None, values: tuple[object, ...]) -> bool | None:
    if v is None:
        return None
    return v in values


def _oracle_where[T](rows: list[T], pred: Callable[[T], bool | None]) -> list[T]:
    return [row for row in rows if pred(row) is True]


def _oracle_join(
    dorms: list[_DormRow],
    groups: list[_GroupRow],
    *,
    left: bool,
) -> list[tuple[_DormRow, _GroupRow | None]]:
    by_gid = {g.gid: g for g in groups}
    out: list[tuple[_DormRow, _GroupRow | None]] = []
    for dorm in dorms:
        match = by_gid.get(dorm.gid) if dorm.gid is not None else None
        if match is not None:
            out.append((dorm, match))
        elif left:
            out.append((dorm, None))
    return out


def _oracle_order_key(
    val: int | str | None,
    *,
    desc: bool,
    nulls_first: bool,
) -> tuple[int, int | str]:
    if val is None:
        return (0 if nulls_first else 2, 0)
    if isinstance(val, int):
        return (1, -val if desc else val)
    return (1, val)


def _score_date(score: int | None) -> date | None:
    return None if score is None else _SCORE_EPOCH + timedelta(days=score)


async def _seed_guests(dorm_db: TestDB) -> list[_GuestRow]:
    specs: list[tuple[str | None, str | None, int | None]] = [
        ("AA", "x", -5),
        ("AA", "", 0),
        ("AA", None, 10),
        ("BB", "x", None),
        ("BB", None, None),
        ("CC", "y", 10),
        (None, "", 5),
        (None, None, None),
    ]
    rows = await dorm_db.all(
        pgd.insert(Guest)
        .values(
            [
                Guest(
                    email=f"rel{idx}@oracle.test",
                    first_name=f"G{idx}",
                    last_name="Oracle",
                    country=grp,
                    phone=tag,
                    birth_date=_score_date(score),
                )
                for idx, (grp, tag, score) in enumerate(specs)
            ],
        )
        .returning(Guest)
    )
    return [
        _GuestRow(iid=r.guest_id, group_code=grp, tag=tag, score=score)
        for r, (grp, tag, score) in zip(rows, specs, strict=True)
    ]


async def _seed_regions_and_dorms(
    dorm_db: TestDB,
) -> tuple[list[_GroupRow], list[_DormRow]]:
    r_rows = await dorm_db.all(
        pgd.insert(Region)
        .values(
            [
                Region(code="alpha", name="Alpha"),
                Region(code="beta", name="Beta"),
                Region(code="gamma", name="Gamma"),
            ],
        )
        .returning(Region)
    )
    groups = [_GroupRow(gid=r.region_id, code=r.code) for r in r_rows]
    g_alpha, g_beta, g_gamma = groups[0].gid, groups[1].gid, groups[2].gid

    d_rows = await dorm_db.all(
        pgd.insert(Dormitory)
        .values(
            [
                Dormitory(
                    code=f"D{idx}",
                    name=f"Dorm {idx}",
                    city="Lisbon",
                    country="PT",
                    timezone="UTC",
                    opened_on=date(2025, 1, 1),
                    region_id=gid,
                )
                for idx, gid in enumerate(
                    [g_alpha, g_alpha, g_alpha, g_beta, g_beta, g_gamma, None, None]
                )
            ],
        )
        .returning(Dormitory)
    )
    dorms = [_DormRow(did=d.dormitory_id, gid=d.region_id) for d in d_rows]
    return groups, dorms


async def test_oracle_three_valued_where_predicates(dorm_db: TestDB) -> None:
    items = await _seed_guests(dorm_db)
    score = Guest.birth_date - pgd.lit(_SCORE_EPOCH)

    cases: list[tuple[pgd.Expr[bool], Callable[[_GuestRow], bool | None]]] = [
        (
            ~(score == 10) & (Guest.phone != "y"),
            lambda r: _sql_and(_sql_not(_sql_eq(r.score, 10)), _sql_ne(r.tag, "y")),
        ),
        (
            (score < 5) | Guest.phone.is_null(),
            lambda r: _sql_or(_sql_lt(r.score, 5), r.tag is None),
        ),
        (
            score.between(-5, 5) & Guest.phone.is_not_null(),
            lambda r: _sql_and(_sql_between(r.score, -5, 5), r.tag is not None),
        ),
        (
            score.in_any([0, 10]) | (Guest.phone == ""),
            lambda r: _sql_or(_sql_in_any(r.score, (0, 10)), _sql_eq(r.tag, "")),
        ),
    ]

    for sql_pred, py_pred in cases:
        actual = await dorm_db.all(
            pgd.select(Guest).columns(Guest.guest_id).where(sql_pred).order_by(Guest.guest_id.asc())
        )
        expected = [(r.iid,) for r in _oracle_where(items, py_pred)]
        assert actual == expected


async def test_oracle_inner_vs_left_join_nullable_fk(dorm_db: TestDB) -> None:
    groups, dorms = await _seed_regions_and_dorms(dorm_db)

    inner_actual = await dorm_db.all(
        pgd.select(Dormitory)
        .join(Region)
        .columns(Dormitory.dormitory_id, Region.code)
        .order_by(Dormitory.dormitory_id.asc())
    )
    inner_expected = [
        (dorm.did, grp.code)
        for dorm, grp in _oracle_join(dorms, groups, left=False)
        if grp is not None
    ]
    assert inner_actual == inner_expected

    left_actual = await dorm_db.all(
        pgd.select(Dormitory)
        .join(Region, kind=pgd.enums.JoinKind.LEFT)
        .columns(Dormitory.dormitory_id, Region.code)
        .order_by(Dormitory.dormitory_id.asc())
    )
    left_expected = [
        (dorm.did, grp.code if grp is not None else None)
        for dorm, grp in _oracle_join(dorms, groups, left=True)
    ]
    assert left_actual == left_expected


async def test_oracle_group_by_having_aggregates_and_coalesce(dorm_db: TestDB) -> None:
    items = await _seed_guests(dorm_db)
    score = Guest.birth_date - pgd.lit(_SCORE_EPOCH)

    actual = await dorm_db.all(
        pgd.select(Guest)
        .columns(
            Guest.country,
            pgd.fn.count(Guest.guest_id),
            pgd.func("coalesce", pgd.fn.sum(score), -999),
            pgd.fn.min(score),
            pgd.fn.max(score),
        )
        .group_by(Guest.country)
        .having(pgd.fn.count(Guest.guest_id) >= 1)
        .order_by(Guest.country.asc(nulls_last=True))
    )

    buckets: dict[str | None, list[_GuestRow]] = defaultdict(list)
    for item in items:
        buckets[item.group_code].append(item)

    expected: list[tuple[str | None, int, int, int | None, int | None]] = []
    for grp in sorted(
        buckets,
        key=lambda k: _oracle_order_key(k, desc=False, nulls_first=False),
    ):
        rows = buckets[grp]
        scores = [r.score for r in rows if r.score is not None]
        if len(rows) >= 1:
            expected.append(
                (
                    grp,
                    len(rows),
                    sum(scores) if scores else -999,
                    min(scores) if scores else None,
                    max(scores) if scores else None,
                )
            )
    assert actual == expected


async def test_oracle_order_by_nulls_first_last_and_limit(dorm_db: TestDB) -> None:
    items = await _seed_guests(dorm_db)
    score = Guest.birth_date - pgd.lit(_SCORE_EPOCH)

    for desc, nulls_first in (
        (False, True),
        (False, False),
        (True, True),
        (True, False),
    ):
        order_expr = (
            Guest.birth_date.desc(nulls_first=nulls_first, nulls_last=not nulls_first)
            if desc
            else Guest.birth_date.asc(nulls_first=nulls_first, nulls_last=not nulls_first)
        )
        actual = await dorm_db.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, score)
            .order_by(order_expr, Guest.guest_id.asc())
            .limit(5)
        )
        expected = [
            (r.iid, r.score)
            for r in sorted(
                items,
                key=lambda r: (
                    _oracle_order_key(r.score, desc=desc, nulls_first=nulls_first),
                    r.iid,
                ),
            )[:5]
        ]
        assert actual == expected
