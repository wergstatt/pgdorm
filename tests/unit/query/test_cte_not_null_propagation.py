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
    Species,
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
            pgd.fn.count().alias("cnt"),
            pgd.fn.coalesce(Guest.phone, "fallback").alias("fb_lit"),
            pgd.fn.coalesce(Guest.phone, pgd.lit(None)).alias("fb_null"),
            pgd.fn.coalesce(Guest.phone, p_str).alias("fb_param"),
            pgd.fn.nullif(Guest.email, "x").alias("ni"),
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
        .columns(Dormitory.dormitory_id, pgd.fn.nullif(Room.floor, 2).alias("floor")),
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
        .columns(Guest.guest_id, pgd.fn.count().alias("cnt"))
        .group_by(pgd.fn.rollup(Guest.guest_id)),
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
        pgd.select(Guest).columns(Guest.guest_id).group_by(pgd.fn.rollup(Guest.guest_id)),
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
    assert "cte:narrow" not in dict(extract_not_null_cols(q_narrow))

    # 5. WriteCte (whole-table returning, explicit returning + rename, and non-returning DML)
    w_all = pgd.cte(
        "w_all",
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest),
    )
    nn_w_all = dict(extract_not_null_cols(pgd.with_(w_all, query=pgd.select(w_all))))
    assert "guest_id" in nn_w_all["cte:w_all"]
    assert "phone" not in nn_w_all["cte:w_all"]

    w_cols = pgd.cte(
        "w_cols",
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest.guest_id, Guest.phone),
        columns=("gid", "ph"),
    )
    nn_w_cols = dict(extract_not_null_cols(pgd.with_(w_cols, query=pgd.select(w_cols))))
    assert nn_w_cols["cte:w_cols"] == ("gid",)

    w_nullable = pgd.cte(
        "w_nullable",
        pgd.delete(Guest).where(Guest.guest_id == 1).returning(Guest.phone),
    )
    assert "cte:w_nullable" not in dict(
        extract_not_null_cols(pgd.with_(w_nullable, query=pgd.select(Guest)))
    )

    # 6. RecursiveCte selecting directly from CteRef (no explicit columns) + empty-base recursive
    rec_cteref = pgd.recursive_cte(
        "rec_cteref",
        base=pgd.select(Guest).columns(Guest.guest_id, Guest.email),
        step=pgd.select,
    )
    assert dict(extract_not_null_cols(pgd.select(rec_cteref)))["cte:rec_cteref"] == (
        "guest_id",
        "email",
    )

    rec_empty_base = pgd.recursive_cte(
        "rec_empty_base",
        base=pgd.select(Guest).columns(Guest.phone),
        step=pgd.select,
    )
    assert "cte:rec_empty_base" not in dict(extract_not_null_cols(pgd.select(rec_empty_base)))


@pytest.mark.unit
def test_sql_coverage_probes_desc_seek_excluded_arith_and_merge_rows() -> None:
    """Verify DESC seek direction, full EXCLUDED->s rewrite, and Merge.using_rows() probes."""
    # 1. DESC seek_after uses `<`, DESC seek_before uses `>`, and ParamRef renders cleanly.
    cov_desc_after = inspect_coverage(
        pgd.select(Guest).order_by(Guest.guest_id.desc()).seek_after(10)
    )
    assert cov_desc_after.probe_sql is not None
    assert "guest_id < $1" in cov_desc_after.probe_sql
    assert "guest_id > $1" not in cov_desc_after.probe_sql

    cov_desc_before = inspect_coverage(
        pgd.select(Guest).order_by(Guest.guest_id.desc()).seek_before(10)
    )
    assert cov_desc_before.probe_sql is not None
    assert "guest_id > $1" in cov_desc_before.probe_sql

    pq_seek = pgd.prepare(
        lambda cur: pgd.select(Guest).order_by(Guest.guest_id.desc()).seek_after(cur)
    )
    cov_param_seek = inspect_coverage(pq_seek.bind(cur=42))
    assert cov_param_seek.probe_sql is not None
    assert "guest_id < $1" in cov_param_seek.probe_sql

    # 2. ON CONFLICT DO UPDATE rewrites EXCLUDED inside BinaryOp, UnaryOp, Cast, and IsNull.
    ins_conflict = (
        pgd.insert(Guest)
        .values(
            Guest(
                first_name="A",
                last_name="B",
                email="a@savanna.org",
                country="KE",
                peanut_points=5,
            )
        )
        .on_conflict_do_update(
            Guest.email,
            peanut_points=pgd.case(
                (
                    (pgd.excluded(Guest.peanut_points) + 1) > Guest.peanut_points,
                    pgd.excluded(Guest.peanut_points) + 1,
                ),
                else_=Guest.peanut_points,
            ),
            where=(
                pgd.excluded(Guest.peanut_points).is_not_null()
                & ((pgd.excluded(Guest.peanut_points) + 1) > Guest.peanut_points)
                & (pgd.cast(pgd.excluded(Guest.email), str) != "")
            ),
        )
    )
    cov_ins = inspect_coverage(ins_conflict)
    assert cov_ins.probe_sql is not None
    assert "EXCLUDED." not in cov_ins.probe_sql
    assert "s.peanut_points" in cov_ins.probe_sql
    assert "s.email" in cov_ins.probe_sql

    # 3. Merge.using_rows() supports dict rows (non-Table), sparse Table rows, and self-table remap.
    m_dict = (
        pgd.merge(Guest)
        .using_rows(
            [
                {
                    "first_name": "A",
                    "last_name": "B",
                    "email": "a@savanna.org",
                    "country": "KE",
                    "peanut_points": 5,
                }
            ]
        )
        .on(Guest.email)
        .when_matched_update(where=Guest.peanut_points > 0, peanut_points=pgd.lit(10))
    )
    cov_dict = inspect_coverage(m_dict)
    assert cov_dict.probe_sql is not None
    assert "UNNEST()" not in cov_dict.probe_sql
    assert "t.peanut_points >" in cov_dict.probe_sql

    m_self = (
        pgd.merge(Guest)
        .using_rows([Guest(email="a@savanna.org", first_name="A", last_name="B", country="KE")])
        .on(Guest.email)
        .when_matched_update(where=Guest.peanut_points > 0, peanut_points=pgd.lit(10))
    )
    cov_self = inspect_coverage(m_self)
    assert cov_self.probe_sql is not None
    assert "t.peanut_points >" in cov_self.probe_sql
    assert "s.peanut_points" not in cov_self.probe_sql

    m_stage = (
        pgd.merge(Guest)
        .using_rows(
            [
                StageGuestFeed(
                    email="a@savanna.org",
                    first_name="A",
                    last_name="B",
                    species_type_id=Species.SAVANNA,
                    pillow="feather",
                )
            ]
        )
        .on((Guest.email, StageGuestFeed.email))
        .when_matched_update(where=StageGuestFeed.pillow == "feather", peanut_points=pgd.lit(10))
        .when_not_matched_by_source_delete(where=Guest.peanut_points < 0)
        .returning(pgd.fn.coalesce(Guest.phone, "none").alias("p"))
    )
    cov_stage = inspect_coverage(m_stage)
    assert cov_stage.probe_sql is not None
    assert "s.pillow =" in cov_stage.probe_sql

    m_del_ret = (
        pgd.merge(Guest)
        .using_rows([{"email": "a@savanna.org"}])
        .on(Guest.email)
        .when_matched_delete()
        .returning(pgd.fn.coalesce(Guest.phone, "none").alias("p"))
    )
    assert inspect_coverage(m_del_ret).probe_sql is not None

    # 4. DML coverage branches: optimistic lock, SET+RETURNING exprs, InsertFromSelect,
    #    nullable/NND ON CONFLICT checks, empty valid_sets, and INSERT RETURNING exprs.
    assert (
        inspect_coverage(
            pgd.update(FrontDeskNote)
            .set(message="updated")
            .where((FrontDeskNote.front_desk_note_id == 1) & (pgd.xmin(FrontDeskNote) == 1))
        ).probe_sql
        is None
    )
    assert (
        inspect_coverage(
            pgd.update(Guest)
            .set(peanut_points=pgd.fn.coalesce(Guest.peanut_points, 0))
            .where(Guest.guest_id == 1)
            .returning(Guest.guest_id, pgd.fn.coalesce(Guest.phone, "n/a").alias("ph"))
        ).probe_sql
        is not None
    )
    assert (
        inspect_coverage(
            pgd.delete(Guest)
            .where(Guest.guest_id == 1)
            .returning(pgd.fn.coalesce(Guest.phone, "n/a").alias("ph"))
        ).probe_sql
        is not None
    )
    assert (
        inspect_coverage(
            pgd.update(Guest).set(peanut_points=0).allow_full_table(reason="bulk reset")
        ).probe_sql
        is None
    )
    ins_from_sel = (
        pgd.insert(StageGuestFeed)
        .from_select(
            pgd.select(Guest).columns(
                Guest.email, Guest.first_name, Guest.last_name, Guest.species_type_id
            ),
            columns=(
                StageGuestFeed.email,
                StageGuestFeed.first_name,
                StageGuestFeed.last_name,
                StageGuestFeed.species_type_id,
            ),
        )
        .on_conflict_do_nothing()
    )
    assert inspect_coverage(ins_from_sel).probe_sql is None

    from schema_guardrails import Keycard

    cov_nullable_uq = inspect_coverage(
        pgd.insert(Keycard)
        .values(Keycard(keycard_batch_id=1, printed_label="x", nfc_uid="y"))
        .on_conflict_do_nothing(Keycard.printed_label)
    )
    assert cov_nullable_uq.probe_sql is not None
    assert "indnullsnotdistinct" in cov_nullable_uq.probe_sql

    cov_nnd_uq = inspect_coverage(
        pgd.insert(Keycard)
        .values(Keycard(keycard_batch_id=1, printed_label="x", nfc_uid="y"))
        .on_conflict_do_nothing(Keycard.nfc_uid)
    )
    assert cov_nnd_uq.probe_sql is not None
    assert "IS NOT DISTINCT FROM" in cov_nnd_uq.probe_sql

    cov_no_valid_sets = inspect_coverage(
        pgd.insert(Keycard)
        .values(Keycard(keycard_batch_id=1, printed_label="x"))
        .on_conflict_do_nothing(Keycard.keycard_id)
    )
    assert cov_no_valid_sets.probe_sql is None

    cov_ins_ret = inspect_coverage(
        pgd.insert(Keycard)
        .values(Keycard(keycard_batch_id=1, printed_label="x"))
        .returning(
            Keycard.keycard_id,
            pgd.fn.coalesce(Keycard.printed_label, "none").alias("code"),
        )
    )
    assert cov_ins_ret.probe_sql is not None
    assert (
        inspect_coverage(
            pgd.insert(Keycard)
            .values(Keycard(keycard_batch_id=1, printed_label="x"))
            .returning(Keycard)
        ).probe_sql
        is None
    )

    # LEFT JOIN nullifies right-hand NOT NULL columns in subsequent JOIN ON probes
    from tests.test_support.dorm import Booking, Dormitory, Room

    cov_chained_join = inspect_coverage(
        pgd.select(Dormitory)
        .left_join(Room)
        .join(Booking, on=(Booking.dormitory_id == Dormitory.dormitory_id) & (Room.floor == 1))
    )
    assert cov_chained_join.probe_sql is not None
    assert any(
        b.outcome == "unknown" and "floor" in b.sql_fragment for b in cov_chained_join.branches
    )
