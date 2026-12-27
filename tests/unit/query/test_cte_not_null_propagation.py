from dataclasses import dataclass

import pytest

import pgdorm as pgd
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
    gp = pgd.cte(
        "gp", pgd.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id)
    )
    upd_cte = pgd.with_(
        gp,
        query=(
            pgd.update(TempTreeNode)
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
    c_all = pgd.cte("c_all", pgd.select(FrontDeskNote))
    nn_all = dict(extract_not_null_cols(pgd.select(c_all)))
    assert "front_desk_note_id" in nn_all["cte:c_all"]
    assert "xmin" in nn_all["cte:c_all"]

    c_chain = pgd.cte("c_chain", pgd.select(c_all))
    nn_chain = dict(extract_not_null_cols(pgd.select(c_chain)))
    assert "front_desk_note_id" in nn_chain["cte:c_chain"]

    c_right = pgd.cte(
        "c_right",
        pgd.select(Dormitory).join(Room, kind=pgd.enums.JoinKind.RIGHT),
    )
    assert "cte:c_right" not in dict(extract_not_null_cols(pgd.select(c_right)))

    c_full_chain = pgd.cte(
        "c_full_chain",
        pgd.select(c_all).join(
            Room,
            kind=pgd.enums.JoinKind.FULL,
            on=c_all[FrontDeskNote.front_desk_note_id] == Room.room_id,
        ),
    )
    assert "cte:c_full_chain" not in dict(extract_not_null_cols(pgd.select(c_full_chain)))

    gen = select_from_func(pgd.func("generate_series", pgd.lit(1), pgd.lit(2)), alias="g")
    c_func = pgd.cte("c_func", gen)
    assert "cte:c_func" not in dict(extract_not_null_cols(pgd.select(c_func)))

    # 3. SelectedCols with LEFT JOIN + .into(...) (empty col_descs) + Lateral join
    c_lj = pgd.cte(
        "c_lj",
        pgd.select(Dormitory)
        .left_join(Room)
        .join_lateral(pgd.lateral(pgd.select(Guest).limit(1), alias="lg"))
        .columns(Dormitory.dormitory_id, Room.room_id, Guest.phone),
    )
    nn_lj = dict(extract_not_null_cols(pgd.select(c_lj)))
    assert nn_lj["cte:c_lj"] == ("dormitory_id",)

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormJoinDto:
        dormitory_id: int
        room_id: int | None

    c_into = pgd.cte("c_into", pgd.select(Dormitory).left_join(Room).into(_DormJoinDto))
    nn_into = dict(extract_not_null_cols(pgd.select(c_into)))
    assert nn_into["cte:c_into"] == ("dormitory_id",)

    # 4. SelectedExprs: ColBase, AliasedExpr, CTE ref, count, coalesce, nullif, lit, arith
    p_str = pgd.param("fb", str)
    c_expr = pgd.cte(
        "c_expr",
        pgd.select(Guest).columns(
            Guest.guest_id,
            Guest.email.alias("em"),
            Guest.phone.alias("n_alias"),
            pgd.count().alias("cnt"),
            pgd.coalesce(Guest.phone, "fallback").alias("fb_lit"),
            pgd.coalesce(Guest.phone, pgd.lit(None)).alias("fb_null"),
            pgd.coalesce(Guest.phone, p_str).alias("fb_param"),
            pgd.nullif(Guest.email, "x").alias("ni"),
            pgd.lit(0).alias("depth"),
            pgd.lit(None).alias("empty"),
            (Guest.peanut_points + 1).alias("pts_next"),
        ),
    )
    nn_expr = dict(extract_not_null_cols(pgd.select(c_expr)))
    assert nn_expr["cte:c_expr"] == ("guest_id", "em", "cnt", "fb_lit", "depth")

    # Chained CTE ref inside SelectedExprs + explicit columns=(...) rename
    c_ref_expr = pgd.cte(
        "c_ref_expr",
        pgd.select(c_expr).columns(c_expr[Guest.guest_id], c_expr[pgd.lit(0).alias("depth")]),
        columns=("gid", "d"),
    )
    nn_ref = dict(extract_not_null_cols(pgd.select(c_ref_expr)))
    assert nn_ref["cte:c_ref_expr"] == ("gid", "d")

    # 5. SetOp CTE intersects non-nullability across arms (and handles mismatched arity safely)
    c_union = pgd.cte(
        "c_union",
        pgd.union_all(
            pgd.select(Guest).columns(Guest.guest_id, Guest.email),
            pgd.select(Guest).columns(Guest.guest_id, Guest.phone),
        ),
    )
    nn_union = dict(extract_not_null_cols(pgd.select(c_union)))
    assert nn_union["cte:c_union"] == ("guest_id",)

    c_mismatch = pgd.cte(
        "c_mismatch",
        pgd.union_all(pgd.select(Guest).columns(Guest.guest_id), gen),
    )
    assert "cte:c_mismatch" not in dict(extract_not_null_cols(pgd.select(c_mismatch)))

    # 6. Recursive CTE: preserves NOT NULL across base & step, drops cols nullable in step
    rec_ok = pgd.recursive_cte(
        "rec_ok",
        base=pgd.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id),
        step=lambda r: (
            pgd.select(TempTreeNode)
            .join_cte(r, TempTreeNode.parent_id, r[TempTreeNode.node_id])
            .columns(TempTreeNode.node_id, r[TempTreeNode.parent_id])
        ),
    )
    assert dict(extract_not_null_cols(pgd.select(rec_ok)))["cte:rec_ok"] == ("node_id", "parent_id")

    rec_drop = pgd.recursive_cte(
        "rec_drop",
        base=pgd.select(Guest).columns(Guest.guest_id, Guest.email),
        step=lambda r: (
            pgd.select(Guest)
            .join_cte(r, Guest.guest_id, r[Guest.guest_id])
            .columns(Guest.guest_id, Guest.phone)
        ),
    )
    assert dict(extract_not_null_cols(pgd.select(rec_drop)))["cte:rec_drop"] == ("guest_id",)

    rec_all_null = pgd.recursive_cte(
        "rec_all_null",
        base=pgd.select(Guest).columns(Guest.guest_id),
        step=lambda r: (
            pgd.select(Guest).join_cte(r, Guest.guest_id, r[Guest.guest_id]).columns(Guest.phone)
        ),
    )
    assert "cte:rec_all_null" not in dict(extract_not_null_cols(pgd.select(rec_all_null)))

    # 7. CTE with same name as physical table does not overwrite physical table's NOT NULL entry
    shadow_room = pgd.cte(
        "room",
        pgd.select(Dormitory)
        .left_join(Room)
        .columns(Dormitory.dormitory_id, pgd.nullif(Room.floor, 2).alias("floor")),
    )
    nn_shadow = dict(extract_not_null_cols(pgd.select(shadow_room)))
    assert "floor" in nn_shadow["room"]
    assert nn_shadow["cte:room"] == ("dormitory_id",)

    # 8. CTE shadowing a schema-less temp table never poisons its nullable columns
    shadow_stage = pgd.cte(
        "stage_guest_feed",
        pgd.select(Guest).columns(Guest.email, Guest.email.alias("pillow")),
    )
    shadow_q = pgd.with_(
        shadow_stage,
        query=pgd.select(StageGuestFeed).where(StageGuestFeed.pillow == "feather"),
    )
    nn_stage = dict(extract_not_null_cols(shadow_q))
    assert "pillow" in nn_stage["cte:stage_guest_feed"]
    assert "pillow" not in nn_stage["stage_guest_feed"]
    cov_stage = inspect_coverage(shadow_q)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_stage.branches)

    # 9. GROUP BY ROLLUP / CUBE / GROUPING SETS keeps non-count CTE projections nullable
    c_rollup_expr = pgd.cte(
        "c_rollup_expr",
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.count().alias("cnt"))
        .group_by(pgd.rollup(Guest.guest_id)),
    )
    rollup_outer = (
        pgd.select(c_rollup_expr)
        .columns(c_rollup_expr[Guest.guest_id])
        .where(c_rollup_expr[Guest.guest_id] > 0)
    )
    nn_rollup = dict(extract_not_null_cols(rollup_outer))
    assert nn_rollup["cte:c_rollup_expr"] == ("cnt",)
    cov_rollup = inspect_coverage(rollup_outer)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_rollup.branches)

    c_rollup_cols = pgd.cte(
        "c_rollup_cols",
        pgd.select(Guest).columns(Guest.guest_id).group_by(pgd.rollup(Guest.guest_id)),
    )
    assert "cte:c_rollup_cols" not in dict(extract_not_null_cols(pgd.select(c_rollup_cols)))


@pytest.mark.unit
def test_chained_cte_and_recursive_cte_probe_nullability() -> None:
    """Chained CTEs and recursive CTEs selecting from earlier CTEs propagate NOT NULL."""
    # 1. Plain chained CTEs: WITH a AS (...), b AS (SELECT a.col FROM a) SELECT ... FROM b JOIN ...
    cte_a = pgd.cte("a", pgd.select(Guest).columns(Guest.guest_id))
    cte_b = pgd.cte("b", pgd.select(cte_a).columns(cte_a[Guest.guest_id].alias("gid")))
    q_chain = pgd.with_(
        cte_a,
        cte_b,
        query=pgd.select(Guest)
        .join_cte(cte_b, Guest.guest_id, cte_b.col("gid", int))
        .where(cte_b.col("gid", int) > 0),
    )
    cov_chain = inspect_coverage(q_chain)
    assert not any(
        b.kind in {"join_predicate", "where_predicate"} and b.outcome == "unknown"
        for b in cov_chain.branches
    )

    # 2. Chained CTE referencing earlier CTE via JOIN propagates NOT NULL
    cte_join = pgd.cte(
        "b_join",
        pgd.select(Guest)
        .join_cte(cte_a, Guest.guest_id, cte_a[Guest.guest_id])
        .columns(cte_a[Guest.guest_id].alias("gid")),
    )
    q_join = pgd.with_(
        cte_a,
        cte_join,
        query=pgd.select(cte_join)
        .columns(cte_join.col("gid", int))
        .where(cte_join.col("gid", int) > 0),
    )
    cov_join = inspect_coverage(q_join)
    assert not any(
        b.kind in {"join_predicate", "where_predicate"} and b.outcome == "unknown"
        for b in cov_join.branches
    )

    # 3. RecursiveCte selecting from an earlier CTE propagates NOT NULL into base, step, and join
    edges = pgd.cte(
        "eff_edges",
        pgd.select(TempTreeNode).columns(TempTreeNode.node_id, TempTreeNode.parent_id),
    )
    walk = pgd.recursive_cte(
        "walk",
        base=pgd.select(edges).columns(edges[TempTreeNode.node_id].alias("k")),
        step=lambda w: (
            pgd.select(edges)
            .join_cte(w, edges[TempTreeNode.parent_id], w.col("k", int))
            .columns(edges[TempTreeNode.node_id].alias("k"))
        ),
    )
    q_rec_chain = pgd.with_(
        edges,
        walk,
        query=pgd.select(TempTreeNode).join_cte(walk, TempTreeNode.node_id, walk.col("k", int)),
    )
    cov_rec_chain = inspect_coverage(q_rec_chain)
    assert not any(
        b.kind == "join_predicate" and b.outcome == "unknown" for b in cov_rec_chain.branches
    )

    # 4. Multi-step fixpoint narrowing in RecursiveCte: col `a` derives from `r.b`,
    #    while `b` becomes nullable in step -> fixpoint drops both `b` and `a`.
    narrow = pgd.recursive_cte(
        "narrow",
        base=pgd.select(Guest).columns(
            Guest.email.alias("a"),
            Guest.email.alias("b"),
        ),
        step=lambda r: (
            pgd.select(Guest)
            .join_cte(r, Guest.guest_id, Guest.guest_id)
            .columns(r.col("b", str).alias("a"), Guest.phone.alias("b"))
        ),
    )
    q_narrow = pgd.with_(
        narrow,
        query=pgd.select(narrow).columns(narrow.col("a", str)).where(narrow.col("a", str) == "x"),
    )
    cov_narrow = inspect_coverage(q_narrow)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_narrow.branches)
