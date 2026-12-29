from collections.abc import Callable

import pytest

import pgdorm as pgd
from pgdorm.typing import Select, SetOp
from tests.test_support.dorm import Guest

pytestmark = pytest.mark.unit

type LockFn = Callable[[Select[object]], Select[object]]

_LOCK_MODES: tuple[tuple[str, LockFn], ...] = (
    ("for_update", lambda q: q.for_update()),
    ("for_no_key_update", lambda q: q.for_no_key_update()),
    ("for_share", lambda q: q.for_share()),
    ("for_key_share", lambda q: q.for_key_share()),
)

_SET_OPS: tuple[tuple[str, Callable[[Select[Guest], Select[Guest]], SetOp[Guest]]], ...] = (
    ("union", pgd.union),
    ("union_all", pgd.union_all),
    ("intersect", pgd.intersect),
    ("intersect_all", pgd.intersect_all),
    ("except_", pgd.except_),
    ("except_all", pgd.except_all),
)


@pytest.mark.parametrize(("mode_name", "apply_lock"), _LOCK_MODES)
def test_row_lock_rejects_distinct_group_by_having_and_scalar(
    mode_name: str, apply_lock: LockFn
) -> None:
    _ = mode_name
    cases: tuple[tuple[Select[object], str], ...] = (
        (apply_lock(pgd.select(Guest).distinct()), "DISTINCT"),
        (apply_lock(pgd.select(Guest)).distinct(), "DISTINCT"),
        (apply_lock(pgd.select(Guest).distinct(Guest.country)), "DISTINCT"),
        (apply_lock(pgd.select(Guest)).distinct(Guest.country), "DISTINCT"),
        (apply_lock(pgd.select(Guest).group_by(Guest.country)), "GROUP BY"),
        (apply_lock(pgd.select(Guest)).group_by(Guest.country), "GROUP BY"),
        (apply_lock(pgd.select(Guest).having(pgd.fn.count() > 1)), "HAVING"),
        (apply_lock(pgd.select(Guest)).having(pgd.fn.count() > 1), "HAVING"),
        (apply_lock(pgd.select_expr(pgd.lit(1))), "scalar SELECT"),
    )
    for stmt, expected_msg in cases:
        with pytest.raises(pgd.errors.QueryBuildError, match=expected_msg):
            pgd.compile(stmt)


@pytest.mark.parametrize(("mode_name", "apply_lock"), _LOCK_MODES)
def test_row_lock_rejects_aggregates_and_window_projections(
    mode_name: str, apply_lock: LockFn
) -> None:
    _ = mode_name
    agg_expr = pgd.fn.count()
    nested_agg = (pgd.fn.count() + 1).alias("plus_one")
    win_expr = pgd.fn.row_number().over(order_by=[Guest.guest_id.asc()]).alias("rn")

    assert agg_expr.contains_aggregate()
    assert not agg_expr.contains_window()
    assert nested_agg.contains_aggregate()
    assert not nested_agg.contains_window()
    assert win_expr.contains_window()
    assert not win_expr.contains_aggregate()

    cases: tuple[tuple[Select[object], str], ...] = (
        (apply_lock(pgd.select(Guest).columns(agg_expr)), "aggregate"),
        (apply_lock(pgd.select(Guest)).columns(agg_expr), "aggregate"),
        (apply_lock(pgd.select(Guest).columns(nested_agg)), "aggregate"),
        (apply_lock(pgd.select(Guest)).columns(nested_agg), "aggregate"),
        (apply_lock(pgd.select(Guest).columns(Guest.guest_id, win_expr)), "window"),
        (apply_lock(pgd.select(Guest)).columns(Guest.guest_id, win_expr), "window"),
    )
    for stmt, expected_msg in cases:
        with pytest.raises(pgd.errors.QueryBuildError, match=expected_msg):
            pgd.compile(stmt)


@pytest.mark.parametrize(("mode_name", "apply_lock"), _LOCK_MODES)
@pytest.mark.parametrize(("op_name", "make_set_op"), _SET_OPS)
def test_row_lock_rejects_set_ops_on_either_arm_and_nested(
    mode_name: str,
    apply_lock: LockFn,
    op_name: str,
    make_set_op: Callable[[Select[Guest], Select[Guest]], SetOp[Guest]],
) -> None:
    _ = (mode_name, op_name)
    locked = apply_lock(pgd.select(Guest))
    plain = pgd.select(Guest)

    with pytest.raises(pgd.errors.QueryBuildError, match="Row-level locking"):
        pgd.compile(make_set_op(locked, plain))  # ty: ignore[invalid-argument-type]

    with pytest.raises(pgd.errors.QueryBuildError, match="Row-level locking"):
        pgd.compile(make_set_op(plain, locked))  # ty: ignore[invalid-argument-type]

    nested_left = make_set_op(plain, plain).union(locked)
    with pytest.raises(pgd.errors.QueryBuildError, match="Row-level locking"):
        pgd.compile(nested_left)

    nested_deep = pgd.union(make_set_op(locked, plain), plain)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pgd.errors.QueryBuildError, match="Row-level locking"):
        pgd.compile(nested_deep)


@pytest.mark.parametrize(("mode_name", "apply_lock"), _LOCK_MODES)
def test_row_lock_allows_plain_columns_and_scalar_expressions(
    mode_name: str, apply_lock: LockFn
) -> None:
    _ = mode_name
    q_table = pgd.compile(apply_lock(pgd.select(Guest)))
    assert "FOR " in q_table.sql

    q_expr = pgd.compile(
        apply_lock(
            pgd.select(Guest).columns(
                Guest.guest_id,
                (Guest.peanut_points + 1).alias("next_points"),
            )
        )
    )
    assert "FOR " in q_expr.sql
