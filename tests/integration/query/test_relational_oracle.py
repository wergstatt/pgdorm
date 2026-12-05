from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import pytest

import pgdorm as pg
from pgdorm import Col, Table
from pgdorm.testing import TestDB

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class OracleGroup(Table, schema="public"):
    oracle_group_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    tier: Col[int | None] = pg.col(default=None)


class OracleItem(Table, schema="public"):
    oracle_item_id: Col[int] = pg.pk(default=pg.identity())
    oracle_group_id: Col[int | None] = pg.fk(
        OracleGroup.oracle_group_id, default=None, on_delete=pg.enums.OnDelete.NO_ACTION
    )
    tag: Col[str | None] = pg.col(default=None)
    score: Col[int | None] = pg.col(default=None)


@dataclass(frozen=True, kw_only=True, slots=True)
class _GroupRow:
    gid: int
    code: str
    tier: int | None


@dataclass(frozen=True, kw_only=True, slots=True)
class _ItemRow:
    iid: int
    gid: int | None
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
    items: list[_ItemRow],
    groups: list[_GroupRow],
    *,
    left: bool,
) -> list[tuple[_ItemRow, _GroupRow | None]]:
    by_gid = {g.gid: g for g in groups}
    out: list[tuple[_ItemRow, _GroupRow | None]] = []
    for item in items:
        match = by_gid.get(item.gid) if item.gid is not None else None
        if match is not None:
            out.append((item, match))
        elif left:
            out.append((item, None))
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


async def _seed_oracle_dataset(
    pg_db: TestDB,
) -> tuple[list[_GroupRow], list[_ItemRow]]:
    await pg_db.create_all(OracleGroup, OracleItem)
    g_rows = await pg_db.all(
        pg.insert_many(
            OracleGroup,
            [
                OracleGroup(code="alpha", tier=1),
                OracleGroup(code="beta", tier=None),
                OracleGroup(code="gamma", tier=0),
            ],
        ).returning(OracleGroup)
    )
    groups = [_GroupRow(gid=g.oracle_group_id, code=g.code, tier=g.tier) for g in g_rows]
    g_alpha, g_beta, g_gamma = groups[0].gid, groups[1].gid, groups[2].gid

    i_rows = await pg_db.all(
        pg.insert_many(
            OracleItem,
            [
                OracleItem(oracle_group_id=g_alpha, tag="x", score=-5),
                OracleItem(oracle_group_id=g_alpha, tag="", score=0),
                OracleItem(oracle_group_id=g_alpha, tag=None, score=10),
                OracleItem(oracle_group_id=g_beta, tag="x", score=None),
                OracleItem(oracle_group_id=g_beta, tag=None, score=None),
                OracleItem(oracle_group_id=g_gamma, tag="y", score=10),
                OracleItem(oracle_group_id=None, tag="", score=5),
                OracleItem(oracle_group_id=None, tag=None, score=None),
            ],
        ).returning(OracleItem)
    )
    items = [
        _ItemRow(iid=r.oracle_item_id, gid=r.oracle_group_id, tag=r.tag, score=r.score)
        for r in i_rows
    ]
    return groups, items


async def test_oracle_three_valued_where_predicates(pg_db: TestDB) -> None:
    _, items = await _seed_oracle_dataset(pg_db)

    cases: list[tuple[pg.Expr[bool], Callable[[_ItemRow], bool | None]]] = [
        (
            ~(OracleItem.score == 10) & (OracleItem.tag != "y"),
            lambda r: _sql_and(_sql_not(_sql_eq(r.score, 10)), _sql_ne(r.tag, "y")),
        ),
        (
            (OracleItem.score < 5) | OracleItem.tag.is_null(),
            lambda r: _sql_or(_sql_lt(r.score, 5), r.tag is None),
        ),
        (
            OracleItem.score.between(-5, 5) & OracleItem.tag.is_not_null(),
            lambda r: _sql_and(_sql_between(r.score, -5, 5), r.tag is not None),
        ),
        (
            OracleItem.score.in_any([0, 10]) | (OracleItem.tag == ""),
            lambda r: _sql_or(_sql_in_any(r.score, (0, 10)), _sql_eq(r.tag, "")),
        ),
    ]

    for sql_pred, py_pred in cases:
        actual = await pg_db.all(
            pg.select(OracleItem)
            .columns(OracleItem.oracle_item_id)
            .where(sql_pred)
            .order_by(OracleItem.oracle_item_id.asc())
        )
        expected = [(r.iid,) for r in _oracle_where(items, py_pred)]
        assert actual == expected


async def test_oracle_inner_vs_left_join_nullable_fk(pg_db: TestDB) -> None:
    groups, items = await _seed_oracle_dataset(pg_db)

    inner_actual = await pg_db.all(
        pg.select(OracleItem)
        .join(OracleGroup)
        .columns(OracleItem.oracle_item_id, OracleGroup.code)
        .order_by(OracleItem.oracle_item_id.asc())
    )
    inner_expected = [
        (item.iid, grp.code)
        for item, grp in _oracle_join(items, groups, left=False)
        if grp is not None
    ]
    assert inner_actual == inner_expected

    left_actual = await pg_db.all(
        pg.select(OracleItem)
        .join(OracleGroup, kind=pg.enums.JoinKind.LEFT)
        .columns(OracleItem.oracle_item_id, OracleGroup.code)
        .order_by(OracleItem.oracle_item_id.asc())
    )
    left_expected = [
        (item.iid, grp.code if grp is not None else None)
        for item, grp in _oracle_join(items, groups, left=True)
    ]
    assert left_actual == left_expected


async def test_oracle_group_by_having_aggregates_and_coalesce(pg_db: TestDB) -> None:
    _, items = await _seed_oracle_dataset(pg_db)

    actual = await pg_db.all(
        pg.select(OracleItem)
        .columns(
            OracleItem.oracle_group_id,
            pg.count(OracleItem.oracle_item_id),
            pg.func("coalesce", pg.sum(OracleItem.score), -999),
            pg.min(OracleItem.score),
            pg.max(OracleItem.score),
        )
        .group_by(OracleItem.oracle_group_id)
        .having(pg.count(OracleItem.oracle_item_id) >= 1)
        .order_by(OracleItem.oracle_group_id.asc(nulls_last=True))
    )

    buckets: dict[int | None, list[_ItemRow]] = defaultdict(list)
    for item in items:
        buckets[item.gid].append(item)

    expected: list[tuple[int | None, int, int, int | None, int | None]] = []
    for gid in sorted(
        buckets,
        key=lambda k: _oracle_order_key(k, desc=False, nulls_first=False),
    ):
        rows = buckets[gid]
        scores = [r.score for r in rows if r.score is not None]
        if len(rows) >= 1:
            expected.append(
                (
                    gid,
                    len(rows),
                    sum(scores) if scores else -999,
                    min(scores) if scores else None,
                    max(scores) if scores else None,
                )
            )
    assert actual == expected


async def test_oracle_order_by_nulls_first_last_and_limit(pg_db: TestDB) -> None:
    _, items = await _seed_oracle_dataset(pg_db)

    for desc, nulls_first in (
        (False, True),
        (False, False),
        (True, True),
        (True, False),
    ):
        order_expr = (
            OracleItem.score.desc(nulls_first=nulls_first, nulls_last=not nulls_first)
            if desc
            else OracleItem.score.asc(nulls_first=nulls_first, nulls_last=not nulls_first)
        )
        actual = await pg_db.all(
            pg.select(OracleItem)
            .columns(OracleItem.oracle_item_id, OracleItem.score)
            .order_by(order_expr, OracleItem.oracle_item_id.asc())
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
