"""Unit tests for typed CTE/LATERAL handles, ORDER BY/search_path, soundness, and ergonomics."""

import ast
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, assert_type

import pytest

import pgdorm as pgd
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
    for match, cols in (
        ("at least one join key", ()),
        ("does not belong to Guest", (Region.code,)),
        ("does not exist on source table StageGuestFeed", (Guest.guest_id,)),
        (r"left column .* does not belong to Guest", ((StageGuestFeed.email, Guest.email),)),
        (r"right column .* does not belong to source table", ((Guest.email, Region.code),)),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            pgd.merge(Guest).using(StageGuestFeed).on(*cols)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one WHEN clause"):
        pgd.compile(pgd.merge(Guest).using(StageGuestFeed).on(Guest.email))

    # 0-arg returning() rejected
    with pytest.raises(pgd.errors.QueryBuildError, match="requires a Table or at least one"):
        pgd.insert(Guest).returning()

    # Double Insert.values() rejected
    g = Guest(email="a@dorm.pt", first_name="A", last_name="B")
    with pytest.raises(pgd.errors.QueryBuildError, match="already been called"):
        pgd.insert(Guest).values(g).values(g)

    # Row/DTO insert & update entrypoints: pg.insert(row | Create[T]) & pg.update(Patch[T])
    q_ins_row = pgd.insert(g).returning(Guest.guest_id)
    assert "INSERT INTO desk.guest" in pgd.compile(q_ins_row).sql
    c_dto = pgd.Create(Guest, email="c@dorm.pt", first_name="C", last_name="D")
    q_ins_create = pgd.insert(c_dto).on_conflict_do_update(
        Guest.email, assignments=Guest.first_name.to(pgd.excluded(Guest.first_name))
    )
    assert "ON CONFLICT (email) DO UPDATE SET" in pgd.compile(q_ins_create).sql

    p_dto = pgd.Patch(Guest, first_name="Updated")
    q_upd_patch = pgd.update(p_dto).where(Guest.guest_id == 1)
    assert "UPDATE desk.guest\nSET first_name = $1" in pgd.compile(q_upd_patch).sql

    # Owner-bound STI & Table.alias() assignments
    g_alias = Guest.alias("g2")
    assert (
        "UPDATE desk.guest"
        in pgd.compile(
            pgd.update(Guest).set(g_alias.peanut_points.to(10)).where(Guest.guest_id == 1)
        ).sql
    )
    assert (
        "UPDATE desk.payment"
        in pgd.compile(
            pgd.update(BankTransfer)
            .set(Payment.amount.to(Decimal("50.00")), BankTransfer.iban.to("DE89"))
            .where(Payment.payment_id == 1)
        ).sql
    )

    # pg.subquery unified with pg.scalar's guards & pg_type inference
    with pytest.raises(TypeError, match=r"pg\.subquery\(\) requires a Select"):
        pgd.subquery("not-a-select")  # ty: ignore[invalid-argument-type]
    sq_col = pgd.subquery(pgd.select(Guest).columns(Guest.guest_id))
    assert_type(sq_col, pgd.Expr[int | None])
    assert sq_col._pg_type == "int8"
    sq_expr = pgd.subquery(pgd.select(Guest).columns(pgd.fn.count()))
    assert_type(sq_expr, pgd.Expr[int | None])
    assert sq_expr._pg_type == "int8"
    sq_multi = pgd.subquery(pgd.select(Guest).columns(Guest.guest_id, pgd.fn.count()))  # ty: ignore[invalid-argument-type]
    assert sq_multi._pg_type is None
    sq_explicit = pgd.subquery(pgd.select(Guest).columns(Guest.guest_id), pg_type="int4")
    assert sq_explicit._pg_type == "int4"
    sq_tbl = pgd.subquery(pgd.select(Guest))  # ty: ignore[invalid-argument-type]
    assert sq_tbl._pg_type is None

    # Select.having(*predicates) None-skipping + Executable.fold
    q_hav = (
        pgd.select(Booking)
        .columns(Booking.primary_guest_id, pgd.fn.count())
        .group_by(Booking.primary_guest_id)
        .having(None)
        .having(pgd.fn.count() > 1, None, pgd.fn.count() < 10)
    )
    assert "HAVING count(*) > $1 AND count(*) < $2" in pgd.compile(q_hav).sql

    folded = pgd.select(Guest).fold(
        [Guest.peanut_points > 5, Guest.country == "PT"], lambda q, p: q.where(p)
    )
    assert "WHERE peanut_points > $1 AND country = $2" in pgd.compile(folded).sql

    for stmt in (
        pgd.update(Guest).set(peanut_points=0).where(None),
        pgd.delete(Guest).where(None),
        pgd.update(Guest).set(peanut_points=0).fold((), lambda q, p: q.where(p)),
        pgd.delete(Guest).fold((), lambda q, p: q.where(p)),
    ):
        with pytest.raises(pgd.errors.UnsafeDmlError):
            pgd.compile(stmt)

    # Python-type casting (Expr.cast & pg.cast)
    c1 = Guest.peanut_points.cast(Decimal)
    assert_type(c1, pgd.Expr[Decimal])
    assert "cast(peanut_points AS NUMERIC)" in pgd.compile(pgd.select(Guest).columns(c1)).sql
    c2 = Guest.peanut_points.cast(Annotated[Decimal, pgd.types.Numeric(10, 2)])
    assert "cast(peanut_points AS NUMERIC(10, 2))" in pgd.compile(pgd.select(Guest).columns(c2)).sql
    c3 = pgd.cast(42, pgd.types.Int4)
    assert "cast($1 AS INTEGER)" in pgd.compile(pgd.select_expr(c3)).sql
    c4 = Guest.email.cast(Annotated[str, pgd.types.CustomType(pg_type="citext")])
    assert "cast(email AS citext)" in pgd.compile(pgd.select(Guest).columns(c4)).sql
    with pytest.raises(pgd.errors.QueryBuildError, match="do not pass returns="):
        Guest.peanut_points.cast(Decimal, returns=Decimal)  # ty: ignore[no-matching-overload]
    with pytest.raises(pgd.errors.QueryBuildError, match="requires returns="):
        Guest.peanut_points.cast("text")  # ty: ignore[unresolved-reference]

    # List-free & auto-ASC window / aggregate ordering
    w_single = pgd.fn.row_number().over(partition_by=Charge.booking_id, order_by=Charge.amount)
    w_str_part = pgd.fn.row_number().over(partition_by="grp", order_by=Charge.amount.desc())
    w_seq_mix = pgd.fn.row_number().over(
        partition_by=(Charge.booking_id, Charge.charge_kind_type_id),
        order_by=(Charge.amount, Charge.charge_id.desc()),
    )
    a_single = pgd.fn.array_agg(Charge.charge_id, order_by=Charge.amount)
    s_single = pgd.fn.string_agg(Charge.description, ",", order_by=Charge.charge_id)
    q_order = pgd.compile(
        pgd.select(Charge).columns(w_single, w_str_part, w_seq_mix, a_single, s_single)
    )
    assert "PARTITION BY booking_id ORDER BY amount ASC" in q_order.sql
    assert "ORDER BY amount ASC, charge_id DESC" in q_order.sql
    assert "array_agg(charge_id ORDER BY amount ASC)" in q_order.sql
    assert "string_agg(description, $2 ORDER BY charge_id ASC)" in q_order.sql

    from pgdorm.query import CycleClause, SearchClause

    # String column names remain accepted in recursive CTE SEARCH/CYCLE clauses
    base_str = pgd.select(Guest).columns(Guest.guest_id)
    rec_str = pgd.recursive_cte(
        "str_tree",
        base_str,
        lambda ref: (
            pgd.select(Guest)
            .join_cte(ref, Guest.guest_id, ref[Guest.guest_id])
            .columns(Guest.guest_id)
        ),
        search=SearchClause(order=pgd.enums.SearchOrder.DEPTH, by=("guest_id",), set_col="ord_col"),
        cycle=CycleClause(columns=("guest_id",), set_col="is_cyc", using_col="cyc_path"),
    )
    assert (
        "SEARCH DEPTH FIRST BY guest_id"
        in pgd.compile(
            pgd.with_(rec_str, query=pgd.select(rec_str).columns(rec_str[Guest.guest_id]))
        ).sql
    )

    # Unbound include with .into(BookingOnly) exercises fallback full column order
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingOnly:
        booking_id: int

    q_inc_unbound = pgd.select(Booking).include(pgd.include(Payment)).into(_BookingOnly)
    assert "array_agg(payment.payment_id) AS _a0" in pgd.compile(q_inc_unbound).sql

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

    sql_nested = pgd.compile(pgd.select(Dormitory).join(FrontDeskNote).into(_DormWithNote)).sql
    assert "front_desk_note.xmin" in sql_nested
    sql_inc = pgd.compile(
        pgd.select(Dormitory)
        .include(pgd.include(FrontDeskNote, alias="notes"))
        .into(_DormWithNotes)
    ).sql
    assert "front_desk_note.xmin" in sql_inc
    sql_inc_unbound = pgd.compile(
        pgd.select(Dormitory).include(pgd.include(FrontDeskNote)).into(_DormOnly)
    ).sql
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


def test_insert_many_default_only_rows_emits_values_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from tests.test_support.dorm import GuestReview
    from tests.test_support.model_fixtures import ExplicitNoneFilterTable

    # 1. Identity-only table (homogeneous Table rows + Create rows)
    q_hom = pgd.compile(
        pgd.insert([ExplicitNoneFilterTable(), ExplicitNoneFilterTable()]).returning(
            ExplicitNoneFilterTable
        )
    )
    assert q_hom.sql.startswith(
        "INSERT INTO public.explicit_none_filter_table (explicit_none_filter_table_id)\n"
        "VALUES (DEFAULT), (DEFAULT)\n"
        "RETURNING"
    )
    q_create = pgd.compile(
        pgd.insert_many(
            ExplicitNoneFilterTable,
            [pgd.Create(ExplicitNoneFilterTable), pgd.Create(ExplicitNoneFilterTable)],
        )
    )
    assert (
        q_create.sql
        == "INSERT INTO public.explicit_none_filter_table (explicit_none_filter_table_id)\n"
        "VALUES (DEFAULT), (DEFAULT)"
    )

    # 2. Table with identity PK + server-managed created_at prefers non-identity column
    orig_meta = ExplicitNoneFilterTable.__pg_meta__
    with_created = replace(
        orig_meta,
        columns={**orig_meta.columns, "created_at": GuestReview.__pg_meta__.columns["created_at"]},
    )
    monkeypatch.setattr(ExplicitNoneFilterTable, "__pg_meta__", with_created)
    q_srv = pgd.compile(
        pgd.insert_many(
            ExplicitNoneFilterTable,
            [pgd.Create(ExplicitNoneFilterTable), pgd.Create(ExplicitNoneFilterTable)],
        )
    )
    assert (
        q_srv.sql == "INSERT INTO public.explicit_none_filter_table (created_at)\n"
        "VALUES (DEFAULT), (DEFAULT)"
    )
