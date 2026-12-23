"""Unit tests for typed CTE/LATERAL handles, ORDER BY/search_path, soundness, and ergonomics."""

import ast
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, assert_type

import pytest

import pgdorm as pg
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    Charge,
    Dormitory,
    FrontDeskNote,
    Guest,
    Payment,
    Region,
    StageGuestFeed,
)

pytestmark = pytest.mark.unit


def test_query_dml_soundness_guards_and_functional_ergonomics() -> None:
    # Merge: 0 WHEN clauses, empty on(), wrong column ownership in on()
    with pytest.raises(pg.QueryBuildError, match="at least one WHEN clause"):
        pg.compile(pg.merge(Guest).using(StageGuestFeed).on(Guest.email))
    with pytest.raises(pg.QueryBuildError, match="at least one join key"):
        pg.merge(Guest).using(StageGuestFeed).on()
    with pytest.raises(pg.QueryBuildError, match="does not belong to Guest"):
        pg.merge(Guest).using(StageGuestFeed).on(Region.code)
    with pytest.raises(pg.QueryBuildError, match="does not exist on source table StageGuestFeed"):
        pg.merge(Guest).using(StageGuestFeed).on(Guest.guest_id)
    with pytest.raises(pg.QueryBuildError, match=r"left column .* does not belong to Guest"):
        pg.merge(Guest).using(StageGuestFeed).on((StageGuestFeed.email, Guest.email))
    with pytest.raises(
        pg.QueryBuildError, match=r"right column .* does not belong to source table"
    ):
        pg.merge(Guest).using(StageGuestFeed).on((Guest.email, Region.code))

    # 0-arg returning() rejected
    with pytest.raises(pg.QueryBuildError, match="requires a Table or at least one"):
        pg.insert(Guest).returning()

    # Double Insert.values() rejected
    g = Guest(email="a@dorm.pt", first_name="A", last_name="B")
    with pytest.raises(pg.QueryBuildError, match="already been called"):
        pg.insert(Guest).values(g).values(g)

    # Row/DTO insert & update entrypoints: pg.insert(row | Create[T]) & pg.update(Patch[T])
    q_ins_row = pg.insert(g).returning(Guest.guest_id)
    assert "INSERT INTO desk.guest" in pg.compile(q_ins_row).sql
    c_dto = pg.Create(Guest, email="c@dorm.pt", first_name="C", last_name="D")
    q_ins_create = pg.insert(c_dto).on_conflict_do_update(
        Guest.email, assignments=Guest.first_name.to(pg.excluded(Guest.first_name))
    )
    assert "ON CONFLICT (email) DO UPDATE SET" in pg.compile(q_ins_create).sql

    p_dto = pg.Patch(Guest, first_name="Updated")
    q_upd_patch = pg.update(p_dto).where(Guest.guest_id == 1)
    assert "UPDATE desk.guest\nSET first_name = $1" in pg.compile(q_upd_patch).sql

    # Owner-bound STI & Table.alias() assignments
    g_alias = Guest.alias("g2")
    assert (
        "UPDATE desk.guest"
        in pg.compile(
            pg.update(Guest).set(g_alias.peanut_points.to(10)).where(Guest.guest_id == 1)
        ).sql
    )
    assert (
        "UPDATE desk.payment"
        in pg.compile(
            pg.update(BankTransfer)
            .set(Payment.amount.to(Decimal("50.00")), BankTransfer.iban.to("DE89"))
            .where(Payment.payment_id == 1)
        ).sql
    )

    # pg.subquery unified with pg.scalar's guards & pg_type inference
    with pytest.raises(TypeError, match=r"pg\.subquery\(\) requires a Select"):
        pg.subquery("not-a-select")  # ty: ignore[invalid-argument-type]
    sq_col = pg.subquery(pg.select(Guest).columns(Guest.guest_id))
    assert_type(sq_col, pg.Expr[int | None])
    assert sq_col._pg_type == "int8"
    sq_expr = pg.subquery(pg.select(Guest).columns(pg.count()))
    assert_type(sq_expr, pg.Expr[int | None])
    assert sq_expr._pg_type == "int8"
    sq_multi = pg.subquery(pg.select(Guest).columns(Guest.guest_id, pg.count()))  # ty: ignore[invalid-argument-type]
    assert sq_multi._pg_type is None
    sq_explicit = pg.subquery(pg.select(Guest).columns(Guest.guest_id), pg_type="int4")
    assert sq_explicit._pg_type == "int4"
    sq_tbl = pg.subquery(pg.select(Guest))  # ty: ignore[invalid-argument-type]
    assert sq_tbl._pg_type is None

    # Select.having(*predicates) None-skipping + Executable.fold
    q_hav = (
        pg.select(Booking)
        .columns(Booking.primary_guest_id, pg.count())
        .group_by(Booking.primary_guest_id)
        .having(None)
        .having(pg.count() > 1, None, pg.count() < 10)
    )
    assert "HAVING count(*) > $1 AND count(*) < $2" in pg.compile(q_hav).sql

    folded = pg.select(Guest).fold(
        [Guest.peanut_points > 5, Guest.country == "PT"], lambda q, p: q.where(p)
    )
    assert "WHERE peanut_points > $1 AND country = $2" in pg.compile(folded).sql

    # Update/Delete.where(None) & empty .fold((), ...) MUST still raise UnsafeDmlError!
    with pytest.raises(pg.UnsafeDmlError):
        pg.compile(pg.update(Guest).set(peanut_points=0).where(None))
    with pytest.raises(pg.UnsafeDmlError):
        pg.compile(pg.delete(Guest).where(None))
    with pytest.raises(pg.UnsafeDmlError):
        pg.compile(pg.update(Guest).set(peanut_points=0).fold((), lambda q, p: q.where(p)))
    with pytest.raises(pg.UnsafeDmlError):
        pg.compile(pg.delete(Guest).fold((), lambda q, p: q.where(p)))

    # Python-type casting (Expr.cast & pg.cast)
    c1 = Guest.peanut_points.cast(Decimal)
    assert_type(c1, pg.Expr[Decimal])
    assert "cast(peanut_points AS NUMERIC)" in pg.compile(pg.select(Guest).columns(c1)).sql
    c2 = Guest.peanut_points.cast(Annotated[Decimal, pg.Numeric(10, 2)])
    assert "cast(peanut_points AS NUMERIC(10, 2))" in pg.compile(pg.select(Guest).columns(c2)).sql
    c3 = pg.cast(42, pg.Int4)
    assert "cast($1 AS INTEGER)" in pg.compile(pg.select_expr(c3)).sql
    c4 = Guest.email.cast(Annotated[str, pg.CustomType(pg_type="citext")])
    assert "cast(email AS citext)" in pg.compile(pg.select(Guest).columns(c4)).sql
    with pytest.raises(pg.QueryBuildError, match="do not pass returns="):
        Guest.peanut_points.cast(Decimal, returns=Decimal)  # ty: ignore[invalid-argument-type]
    with pytest.raises(pg.QueryBuildError, match="requires returns="):
        Guest.peanut_points.cast("text")  # ty: ignore[unresolved-reference]

    # List-free & auto-ASC window / aggregate ordering
    w_single = pg.row_number().over(partition_by=Charge.booking_id, order_by=Charge.amount)
    w_str_part = pg.row_number().over(partition_by="grp", order_by=Charge.amount.desc())
    w_seq_mix = pg.row_number().over(
        partition_by=(Charge.booking_id, Charge.charge_kind_type_id),
        order_by=(Charge.amount, Charge.charge_id.desc()),
    )
    a_single = pg.array_agg(Charge.charge_id, order_by=Charge.amount)
    s_single = pg.string_agg(Charge.description, ",", order_by=Charge.charge_id)
    j_single = pg.jsonb_agg(Charge.charge_id, order_by=Charge.charge_id.desc())
    q_order = pg.compile(
        pg.select(Charge).columns(w_single, w_str_part, w_seq_mix, a_single, s_single, j_single)
    )
    assert "PARTITION BY booking_id ORDER BY amount ASC" in q_order.sql
    assert "ORDER BY amount ASC, charge_id DESC" in q_order.sql
    assert "array_agg(charge_id ORDER BY amount ASC)" in q_order.sql
    assert "string_agg(description, $2 ORDER BY charge_id ASC)" in q_order.sql
    assert "jsonb_agg(charge_id ORDER BY charge_id DESC)" in q_order.sql

    from pgdorm.query import CycleClause, SearchClause

    # String column names remain accepted in recursive CTE SEARCH/CYCLE clauses
    base_str = pg.select(Guest).columns(Guest.guest_id)
    rec_str = pg.recursive_cte(
        "str_tree",
        base_str,
        lambda ref: (
            pg.select(Guest)
            .join_cte(ref, Guest.guest_id, ref[Guest.guest_id])
            .columns(Guest.guest_id)
        ),
        search=SearchClause(order=pg.enums.SearchOrder.DEPTH, by=("guest_id",), set_col="ord_col"),
        cycle=CycleClause(columns=("guest_id",), set_col="is_cyc", using_col="cyc_path"),
    )
    assert (
        "SEARCH DEPTH FIRST BY guest_id"
        in pg.compile(
            pg.with_(rec_str, query=pg.select(rec_str).columns(rec_str[Guest.guest_id]))
        ).sql
    )

    # Unbound include with .into(BookingOnly) exercises fallback full column order
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingOnly:
        booking_id: int

    q_inc_unbound = pg.select(Booking).include(Payment).into(_BookingOnly)
    assert "jsonb_build_array(" in pg.compile(q_inc_unbound).sql

    # Nested optimistic_lock=True table & include() both project system `xmin`
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithNote:
        code: str
        front_desk_note: FrontDeskNote

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithNotes:
        code: str
        notes: list[FrontDeskNote]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormOnly:
        dormitory_id: int

    sql_nested = pg.compile(pg.select(Dormitory).join(FrontDeskNote).into(_DormWithNote)).sql
    assert "front_desk_note.xmin" in sql_nested
    sql_inc = pg.compile(
        pg.select(Dormitory).include(FrontDeskNote, alias="notes").into(_DormWithNotes)
    ).sql
    assert "front_desk_note.xmin" in sql_inc
    sql_inc_unbound = pg.compile(pg.select(Dormitory).include(FrontDeskNote).into(_DormOnly)).sql
    assert "front_desk_note.xmin" in sql_inc_unbound


def test_repo_lint_forbids_bare_value_error_in_query_compile() -> None:
    from tools.repo_lint_rules import LintIssue, check_no_compile_value_error

    issues: list[LintIssue] = []
    tree = ast.parse("def f():\n    raise ValueError('bad')\n    raise ValueError\n")
    check_no_compile_value_error(tree, "python/pgdorm/query/_compile_sample.py", issues)
    assert len(issues) == 2
    assert all(i.rule == "no-compile-value-error" for i in issues)

    non_compile_issues: list[LintIssue] = []
    check_no_compile_value_error(tree, "python/pgdorm/query/_select.py", non_compile_issues)
    assert non_compile_issues == []
