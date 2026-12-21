from dataclasses import dataclass

import pytest

import pgdorm as pg
from pgdorm.query import select_from_func
from pgdorm.query._internal import extract_not_null_cols
from pgdorm.testing import inspect_coverage
from tests.test_support.dorm import (
    Dormitory,
    FrontDeskNote,
    Guest,
    Room,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import TempTreeNode


@pytest.mark.unit
def test_cte_not_null_propagation_all_projection_and_join_shapes() -> None:
    # 1. Exact UPDATE ... FROM CTE projection propagation (SelectedCols)
    gp = pg.cte("gp", pg.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id))
    upd_cte = pg.with_(
        gp,
        query=(
            pg.update(TempTreeNode)
            .from_(gp)
            .set(parent_id=gp[TempTreeNode.parent_id])
            .where(
                (TempTreeNode.parent_id == gp[TempTreeNode.node_id])
                & (gp[TempTreeNode.parent_id] != TempTreeNode.parent_id)
            )
        ),
    )
    nn_gp = dict(extract_not_null_cols(upd_cte))
    assert "gp" not in nn_gp
    assert nn_gp["cte:gp"] == ("node_id", "parent_id")

    # 2. AllTableCols: optimistic-lock table (xmin), chained CTE, RIGHT/FULL JOIN, non-table
    c_all = pg.cte("c_all", pg.select(FrontDeskNote))
    nn_all = dict(extract_not_null_cols(pg.select(c_all)))
    assert "front_desk_note_id" in nn_all["cte:c_all"]
    assert "xmin" in nn_all["cte:c_all"]

    c_chain = pg.cte("c_chain", pg.select(c_all))
    nn_chain = dict(extract_not_null_cols(pg.select(c_chain)))
    assert "front_desk_note_id" in nn_chain["cte:c_chain"]

    c_right = pg.cte(
        "c_right",
        pg.select(Dormitory).join(Room, kind=pg.enums.JoinKind.RIGHT),
    )
    assert "cte:c_right" not in dict(extract_not_null_cols(pg.select(c_right)))

    c_full_chain = pg.cte(
        "c_full_chain",
        pg.select(c_all).join(
            Room,
            kind=pg.enums.JoinKind.FULL,
            on=c_all[FrontDeskNote.front_desk_note_id] == Room.room_id,
        ),
    )
    assert "cte:c_full_chain" not in dict(extract_not_null_cols(pg.select(c_full_chain)))

    gen = select_from_func(pg.func("generate_series", pg.lit(1), pg.lit(2)), alias="g")
    c_func = pg.cte("c_func", gen)
    assert "cte:c_func" not in dict(extract_not_null_cols(pg.select(c_func)))

    # 3. SelectedCols with LEFT JOIN + .into(...) (empty col_descs) + Lateral join
    c_lj = pg.cte(
        "c_lj",
        pg.select(Dormitory)
        .left_join(Room)
        .join_lateral(pg.lateral(pg.select(Guest).limit(1), alias="lg"))
        .columns(Dormitory.dormitory_id, Room.room_id, Guest.phone),
    )
    nn_lj = dict(extract_not_null_cols(pg.select(c_lj)))
    assert nn_lj["cte:c_lj"] == ("dormitory_id",)

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormJoinDto:
        dormitory_id: int
        room_id: int | None

    c_into = pg.cte("c_into", pg.select(Dormitory).left_join(Room).into(_DormJoinDto))
    nn_into = dict(extract_not_null_cols(pg.select(c_into)))
    assert nn_into["cte:c_into"] == ("dormitory_id",)

    # 4. SelectedExprs: ColBase, AliasedExpr, CTE ref, count, coalesce, nullif, lit, arith
    p_str = pg.param("fb", str)
    c_expr = pg.cte(
        "c_expr",
        pg.select(Guest).columns(
            Guest.guest_id,
            Guest.email.alias("em"),
            Guest.phone.alias("n_alias"),
            pg.count().alias("cnt"),
            pg.coalesce(Guest.phone, "fallback").alias("fb_lit"),
            pg.coalesce(Guest.phone, pg.lit(None)).alias("fb_null"),
            pg.coalesce(Guest.phone, p_str).alias("fb_param"),
            pg.nullif(Guest.email, "x").alias("ni"),
            pg.lit(0).alias("depth"),
            pg.lit(None).alias("empty"),
            (Guest.peanut_points + 1).alias("pts_next"),
        ),
    )
    nn_expr = dict(extract_not_null_cols(pg.select(c_expr)))
    assert nn_expr["cte:c_expr"] == ("guest_id", "em", "cnt", "fb_lit", "depth")

    # Chained CTE ref inside SelectedExprs + explicit columns=(...) rename
    c_ref_expr = pg.cte(
        "c_ref_expr",
        pg.select(c_expr).columns(c_expr[Guest.guest_id], c_expr[pg.lit(0).alias("depth")]),
        columns=("gid", "d"),
    )
    nn_ref = dict(extract_not_null_cols(pg.select(c_ref_expr)))
    assert nn_ref["cte:c_ref_expr"] == ("gid", "d")

    # 5. SetOp CTE intersects non-nullability across arms (and handles mismatched arity safely)
    c_union = pg.cte(
        "c_union",
        pg.union_all(
            pg.select(Guest).columns(Guest.guest_id, Guest.email),
            pg.select(Guest).columns(Guest.guest_id, Guest.phone),
        ),
    )
    nn_union = dict(extract_not_null_cols(pg.select(c_union)))
    assert nn_union["cte:c_union"] == ("guest_id",)

    c_mismatch = pg.cte(
        "c_mismatch",
        pg.union_all(pg.select(Guest).columns(Guest.guest_id), gen),
    )
    assert "cte:c_mismatch" not in dict(extract_not_null_cols(pg.select(c_mismatch)))

    # 6. Recursive CTE: preserves NOT NULL across base & step, drops cols nullable in step
    rec_ok = pg.recursive_cte(
        "rec_ok",
        base=pg.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id),
        step=lambda r: (
            pg.select(TempTreeNode)
            .join_cte(r, TempTreeNode.parent_id, r[TempTreeNode.node_id])
            .columns(TempTreeNode.node_id, r[TempTreeNode.parent_id])
        ),
    )
    assert dict(extract_not_null_cols(pg.select(rec_ok)))["cte:rec_ok"] == ("node_id", "parent_id")

    rec_drop = pg.recursive_cte(
        "rec_drop",
        base=pg.select(Guest).columns(Guest.guest_id, Guest.email),
        step=lambda r: (
            pg.select(Guest)
            .join_cte(r, Guest.guest_id, r[Guest.guest_id])
            .columns(Guest.guest_id, Guest.phone)
        ),
    )
    assert dict(extract_not_null_cols(pg.select(rec_drop)))["cte:rec_drop"] == ("guest_id",)

    rec_all_null = pg.recursive_cte(
        "rec_all_null",
        base=pg.select(Guest).columns(Guest.guest_id),
        step=lambda r: (
            pg.select(Guest).join_cte(r, Guest.guest_id, r[Guest.guest_id]).columns(Guest.phone)
        ),
    )
    assert "cte:rec_all_null" not in dict(extract_not_null_cols(pg.select(rec_all_null)))

    # 7. CTE with same name as physical table does not overwrite physical table's NOT NULL entry
    shadow_room = pg.cte(
        "room",
        pg.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.dormitory_id, pg.nullif(Room.floor, 2).alias("floor")),
    )
    nn_shadow = dict(extract_not_null_cols(pg.select(shadow_room)))
    assert "floor" in nn_shadow["room"]
    assert nn_shadow["cte:room"] == ("dormitory_id",)

    # 8. CTE shadowing a schema-less temp table never poisons its nullable columns
    shadow_stage = pg.cte(
        "stage_guest_feed",
        pg.select(Guest).columns(Guest.email, Guest.email.alias("pillow")),
    )
    shadow_q = pg.with_(
        shadow_stage,
        query=pg.select(StageGuestFeed).where(StageGuestFeed.pillow == "feather"),
    )
    nn_stage = dict(extract_not_null_cols(shadow_q))
    assert "pillow" in nn_stage["cte:stage_guest_feed"]
    assert "pillow" not in nn_stage["stage_guest_feed"]
    cov_stage = inspect_coverage(shadow_q)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_stage.branches)

    # 9. GROUP BY ROLLUP / CUBE / GROUPING SETS keeps non-count CTE projections nullable
    c_rollup_expr = pg.cte(
        "c_rollup_expr",
        pg.select(Guest)
        .columns(Guest.guest_id, pg.count().alias("cnt"))
        .group_by(pg.rollup(Guest.guest_id)),
    )
    rollup_outer = (
        pg.select(c_rollup_expr)
        .columns(c_rollup_expr[Guest.guest_id])
        .where(c_rollup_expr[Guest.guest_id] > 0)
    )
    nn_rollup = dict(extract_not_null_cols(rollup_outer))
    assert nn_rollup["cte:c_rollup_expr"] == ("cnt",)
    cov_rollup = inspect_coverage(rollup_outer)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_rollup.branches)

    c_rollup_cols = pg.cte(
        "c_rollup_cols",
        pg.select(Guest).columns(Guest.guest_id).group_by(pg.rollup(Guest.guest_id)),
    )
    assert "cte:c_rollup_cols" not in dict(extract_not_null_cols(pg.select(c_rollup_cols)))
