"""Unit tests for ExprRenderCtx table-scope and schema-shadowing validation."""

import pytest

import pgdorm as pgd
from pgdorm.model import ColNode, ExprRenderCtx, RenderMode
from tests.test_support.dorm import Booking, Guest, Region, Room
from tests.test_support.model_fixtures import SameNameA, SameNameB


@pytest.mark.unit
def test_expr_render_ctx_unchecked_when_table_scope_is_none() -> None:
    ctx = ExprRenderCtx(mode=RenderMode(inline_literals=True))
    assert ctx.table_scope is None
    assert ctx.render_expr(Guest.first_name == "Ada") == "first_name = 'Ada'"
    assert ctx.render_expr(Room.floor == 1) == "floor = 1"


@pytest.mark.unit
def test_expr_render_ctx_rejects_foreign_table_columns_and_scalar_table_refs() -> None:
    ctx = ExprRenderCtx(mode=RenderMode(inline_literals=True), table_scope={"guest": "desk"})
    assert ctx.render_expr(Guest.first_name == "Ada") == "first_name = 'Ada'"
    # Unqualified ColNode without table is always permitted (e.g., alias / DDL refs).
    assert ctx.render_expr(ColNode(name="computed")) == "computed"

    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"Column 'room\.floor' belongs to a table that is not part of this statement\. "
        r"Join the table, or use pgd\.exists\(\.\.\.\)\.",
    ):
        ctx.render_expr(Room.floor == 1)

    # Empty scalar scope (e.g. pgd.select_expr(Region.name)) rejects table columns.
    scalar_ctx = ExprRenderCtx(mode=RenderMode(inline_literals=True), table_scope={})
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"Column 'region\.name' belongs to a table that is not part of this statement",
    ):
        scalar_ctx.render_expr(Region.name)


@pytest.mark.unit
def test_expr_render_ctx_push_table_scope_nesting_and_schema_shadowing() -> None:
    ctx = ExprRenderCtx(mode=RenderMode(inline_literals=True), qualify_cols=True)
    prev0 = ctx.push_table_scope({"shared_row": "sch_a"})
    assert prev0 is None
    assert ctx.render_expr(SameNameA.SharedRow.shared_row_id == 1) == "shared_row.shared_row_id = 1"

    # Nested subquery with same-named table in another schema hides outer table.
    prev1 = ctx.push_table_scope({"shared_row": "sch_b"})
    assert prev1 == {"shared_row": "sch_a"}
    assert ctx.render_expr(SameNameB.SharedRow.shared_row_id == 2) == "shared_row.shared_row_id = 2"
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"Column 'sch_a\.shared_row\.shared_row_id' is hidden by 'sch_b\.shared_row'\. "
        r"Use Table\.alias\(\.\.\.\) for one of the two\.",
    ):
        ctx.render_expr(SameNameB.SharedRow.shared_row_id == SameNameA.SharedRow.shared_row_id)

    # Popping restores outer scope cleanly.
    ctx.table_scope = prev1
    assert ctx.render_expr(SameNameA.SharedRow.shared_row_id == 1) == "shared_row.shared_row_id = 1"

    # Aliasing the inner table keeps BOTH outer and inner tables visible.
    b_alias = SameNameB.SharedRow.alias("b")
    prev2 = ctx.push_table_scope({"b": "sch_b"})
    assert (
        ctx.render_expr(b_alias.shared_row_id == SameNameA.SharedRow.shared_row_id)
        == "b.shared_row_id = shared_row.shared_row_id"
    )
    ctx.table_scope = prev2

    # CTE / unaliased source named "shared_row" (schema=None) also hides sch_a.shared_row.
    prev3 = ctx.push_table_scope({"shared_row": None})
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"Column 'sch_a\.shared_row\.shared_row_id' is hidden by 'shared_row'\. "
        r"Use Table\.alias\(\.\.\.\) for one of the two\.",
    ):
        ctx.render_expr(SameNameA.SharedRow.shared_row_id)
    assert ctx.render_expr(ColNode(table="shared_row", name="shared_row_id")) == (
        "shared_row.shared_row_id"
    )
    ctx.table_scope = prev3
    ctx.table_scope = prev0
    assert ctx.table_scope is None


@pytest.mark.unit
def test_expr_render_ctx_scope_respects_alias_remap() -> None:
    ctx = ExprRenderCtx(
        mode=RenderMode(inline_literals=True),
        qualify_cols=True,
        alias_remap={"guest": "t", "room": "s"},
        table_scope={"t": "desk", "s": "ops"},
    )
    assert ctx.render_expr(Guest.guest_id == Room.room_id) == "t.guest_id = s.room_id"
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=r"Column 'booking\.booking_id' belongs to a table that is not part of this statement",
    ):
        ctx.render_expr(Booking.booking_id == 1)
