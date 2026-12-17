from dataclasses import dataclass

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.query import (
    compile_statement,
    extract_not_null_cols,
    hydration_target,
    select_from_func,
)
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    GuestReview,
    GuestReviewArchive,
    Room,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import TempTreeNode


@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewRow:
    guest_review_id: int
    title: str


@pytest.mark.unit
def test_multi_table_update_and_delete() -> None:
    cand = pg.cte(
        "candidate",
        pg.select(GuestReview)
        .columns(GuestReview.guest_review_id)
        .where(GuestReview.title == "pending")
        .order_by(GuestReview.guest_id.desc())
        .limit(1)
        .for_update(skip_locked=True),
    )
    claim = (
        pg.update(GuestReview)
        .set(title="running", guest_id=GuestReview.guest_id + 1)
        .from_(cand)
        .where(GuestReview.guest_review_id == cand[GuestReview.guest_review_id])
        .returning(GuestReview.guest_review_id, GuestReview.title)
    )
    sql = pg.compile(pg.with_(cand, query=claim)).sql
    assert "WITH candidate AS" in sql
    assert "UPDATE desk.guest_review" in sql
    assert "FROM candidate" in sql
    assert "RETURNING" in sql

    w_alias = DoorEvent.alias("w")
    upd_tbl = (
        pg.update(GuestReview)
        .set(title="assigned")
        .from_(w_alias)
        .where(GuestReview.body == w_alias.badge_code)
    )
    assert "FROM security.door_event AS w" in pg.compile(upd_tbl).sql

    del_q = (
        pg.delete(GuestReview)
        .using(DoorEvent)
        .where((GuestReview.body == DoorEvent.badge_code) & DoorEvent.granted.is_false())
        .returning(GuestReview.guest_review_id)
    )
    del_sql = pg.compile(del_q).sql
    assert "DELETE FROM desk.guest_review" in del_sql
    assert "USING security.door_event" in del_sql

    with pytest.raises(pg.QueryBuildError, match="at least one source"):
        pg.update(GuestReview).from_()
    with pytest.raises(pg.QueryBuildError, match="at least one source"):
        pg.delete(GuestReview).using()


@pytest.mark.unit
def test_writable_ctes_and_with_query_typing() -> None:
    deleted = pg.cte(
        "deleted",
        pg.delete(GuestReview)
        .where(GuestReview.title == "done")
        .returning(GuestReview.guest_id, GuestReview.title),
    )
    assert isinstance(deleted, pgt.WriteCte)
    archive_ins = pg.insert(GuestReviewArchive).from_select(
        pg.select(deleted).columns(deleted[GuestReview.guest_id], deleted[GuestReview.title]),
        columns=[GuestReviewArchive.guest_id, GuestReviewArchive.title],
    )
    wq = pg.with_(deleted, query=archive_ins)
    assert isinstance(wq, pgt.WriteWithQuery)
    assert not isinstance(wq, pgt.ReadQuery)
    sql = pg.compile(wq).sql
    assert "WITH deleted AS (\n  DELETE FROM desk.guest_review" in sql
    assert "INSERT INTO desk.guest_review_archive" in sql

    read_from_write = pg.with_(
        deleted, query=pg.select(deleted).columns(deleted[GuestReview.title])
    ).into(ReviewRow)
    assert hydration_target(read_from_write) is ReviewRow
    assert hydration_target(pg.with_(deleted, query=archive_ins)) is None

    set_cte = pg.cte(
        "combined",
        pg.union_all(
            pg.select(GuestReview).columns(GuestReview.body),
            pg.select(DoorEvent).columns(DoorEvent.badge_code),
        ),
    )
    assert isinstance(set_cte, pgt.Cte)
    assert (
        "UNION ALL"
        in pg.compile(
            pg.with_(set_cte, query=pg.select(set_cte).columns(set_cte[GuestReview.body]))
        ).sql
    )

    with pytest.raises(pg.QueryBuildError, match="non-empty"):
        pg.cte("bad_del", pg.delete(GuestReview).where(GuestReview.guest_review_id == 1))
    with pytest.raises(pg.QueryBuildError, match="non-empty"):
        pg.cte("bad_merge", pg.merge(GuestReview))
    with pytest.raises(pg.QueryBuildError, match="does not support"):
        pg.cte("bad_with", wq)


@pytest.mark.unit
def test_lateral_explicit_join_on_and_cte_rooted_join() -> None:
    top_reviews = pg.lateral(
        pg.select(GuestReview)
        .columns(GuestReview.guest_review_id, GuestReview.guest_id)
        .where(GuestReview.body == DoorEvent.badge_code)
        .order_by(GuestReview.guest_id.desc())
        .limit(2),
        alias="top_j",
    )
    q_lat = (
        pg.select(DoorEvent)
        .join_lateral(top_reviews)
        .columns(
            DoorEvent.door_event_id,
            top_reviews[GuestReview.guest_review_id],
            top_reviews[GuestReview.guest_id],
        )
    )
    lat_sql = pg.compile(q_lat).sql
    assert "LEFT JOIN LATERAL" in lat_sql
    assert "AS top_j" in lat_sql

    corr_lat = pg.lateral(
        pg.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .where(GuestReview.guest_id == Guest.guest_id)
        .order_by(GuestReview.score.desc())
        .limit(1),
        alias="top_note",
    )
    corr_sql = pg.compile(
        pg.select(Guest)
        .join_lateral(corr_lat)
        .columns(Guest.first_name, corr_lat[GuestReview.title])
    ).sql
    assert "WHERE guest_review.guest_id = guest.guest_id" in corr_sql
    assert "WHERE guest_id = guest_id" not in corr_sql

    q_cross_lat = (
        pg.select(DoorEvent)
        .join_lateral(top_reviews, kind=pg.enums.LateralJoinKind.CROSS)
        .columns(DoorEvent.door_event_id)
    )
    assert "CROSS JOIN LATERAL" in pg.compile(q_cross_lat).sql

    q_on = (
        pg.select(DoorEvent)
        .join(
            GuestReview,
            kind=pg.enums.JoinKind.RIGHT,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
        .join(GuestReviewArchive, kind=pg.enums.JoinKind.CROSS)
        .columns(DoorEvent.door_event_id, GuestReview.guest_review_id)
    )
    on_sql = pg.compile(q_on).sql
    assert "RIGHT JOIN desk.guest_review ON" in on_sql
    assert "CROSS JOIN desk.guest_review_archive" in on_sql

    c = pg.cte("c", pg.select(DoorEvent).columns(DoorEvent.badge_code))
    q_cte_join = (
        pg.select(c)
        .join(
            GuestReview,
            kind=pg.enums.JoinKind.FULL,
            on=(c[DoorEvent.badge_code] == GuestReview.body),
        )
        .columns(GuestReview.guest_review_id)
    )
    assert "FULL JOIN desk.guest_review ON" in pg.compile(q_cte_join).sql

    with pytest.raises(pg.QueryBuildError, match="non-empty alias"):
        pg.lateral(pg.select(GuestReview), alias="  ")
    with pytest.raises(pg.QueryBuildError, match="CROSS JOIN LATERAL"):
        pg.select(DoorEvent).join_lateral(
            top_reviews, kind=pg.enums.LateralJoinKind.CROSS, on=pg.lit(True)
        )
    with pytest.raises(pg.QueryBuildError, match="CROSS JOIN cannot"):
        pg.select(DoorEvent).join(
            GuestReview,
            kind=pg.enums.JoinKind.CROSS,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
    with pytest.raises(pg.QueryBuildError, match="Cannot combine"):
        pg.select(DoorEvent).join(
            GuestReview,
            via=GuestReview.guest_review_id,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
    with pytest.raises(TypeError, match="CTE-rooted"):
        pg.select(c).join(GuestReview)
    with pytest.raises(TypeError, match="table-less"):
        pg.select_expr(pg.lit(1)).join(GuestReview, on=pg.lit(True))
    bad_lat = pg.lateral("not-a-select", alias="x")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"pg\.lateral\(\) expects a Select"):
        compile_statement(pg.select(DoorEvent).join_lateral(bad_lat))


@pytest.mark.unit
def test_pipe_combinators_funcs_grouping_and_operators() -> None:
    def only_granted(q: pgt.Select[DoorEvent]) -> pgt.Select[DoorEvent]:
        return q.where(DoorEvent.granted.is_true())

    piped = pg.select(DoorEvent).pipe(only_granted).where(None).where(pg.and_(None, None))
    assert "IS TRUE" in pg.compile(piped).sql
    assert pg.and_() is None
    assert pg.or_() is None
    assert pg.and_(DoorEvent.granted.is_true(), None) is not None
    assert pg.or_(None, DoorEvent.granted.is_true(), DoorEvent.door_event_id > 1) is not None

    upd_none = (
        pg.update(DoorEvent).set(granted=False).where(None).where(DoorEvent.door_event_id == 1)
    )
    assert "WHERE" in pg.compile(upd_none).sql
    del_none = pg.delete(DoorEvent).where(None).where(DoorEvent.door_event_id == 1)
    assert "WHERE" in pg.compile(del_none).sql

    q_funcs = (
        pg.select(GuestReview)
        .columns(
            pg.coalesce(GuestReview.title, "unknown"),
            pg.coalesce(GuestReview.title.cast("text", returns=str), "fallback"),
            pg.nullif(GuestReview.title, "empty"),
            pg.greatest(GuestReview.guest_id, 0),
            pg.greatest(0, GuestReview.guest_id),
            pg.least(GuestReview.guest_id, 100),
            pg.array_agg(
                GuestReview.guest_review_id,
                distinct=True,
                order_by=[GuestReview.guest_id.desc()],
                filter=GuestReview.guest_id > 0,
            ),
            pg.string_agg(GuestReview.title, ",", order_by=[GuestReview.guest_review_id.asc()]),
            pg.jsonb_agg(pg.to_jsonb(GuestReview), order_by=[GuestReview.guest_review_id.asc()]),
            pg.bool_and(GuestReview.guest_id > 0),
            pg.bool_or(GuestReview.guest_id > 10),
            pg.percentile_cont(0.5, order_by=GuestReview.guest_id),
            pg.percentile_disc(0.9, order_by=[GuestReview.guest_id.desc()]),
            pg.func(
                "string_agg", GuestReview.title, "|", order_by=[GuestReview.guest_review_id.asc()]
            ),
            pg.func("percentile_cont", 0.5).within_group(GuestReview.guest_id),
        )
        .group_by(
            pg.cube(GuestReview.body, GuestReview.title), pg.grouping_sets([GuestReview.body], ())
        )
    )
    fsql = pg.compile(q_funcs).sql
    for kw in (
        "coalesce(",
        "nullif(",
        "greatest(",
        "least(",
        "array_agg(",
        "string_agg(",
        "jsonb_agg(",
        "bool_and(",
        "bool_or(",
        "percentile_cont(",
        "percentile_disc(",
        "WITHIN GROUP",
        "CUBE",
        "GROUPING SETS",
    ):
        assert kw in fsql

    tup = pg.tuple_(GuestReview.guest_id, GuestReview.guest_id + 1)
    assert tup > (1, 2)

    ops_q = pg.select(GuestReview).where(
        pg.and_(
            GuestReview.title.not_ilike("%err%"),
            GuestReview.title.regex("^run"),
            GuestReview.title.iregex("^RUN"),
            GuestReview.title.not_regex("^bad"),
            GuestReview.title.not_iregex("^BAD"),
        )
    )
    osql = pg.compile(ops_q).sql
    for op in ("NOT ILIKE", " ~ ", " ~* ", " !~ ", " !~* "):
        assert op in osql

    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.coalesce(GuestReview.title)
    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.greatest(GuestReview.guest_id)
    with pytest.raises(pg.QueryBuildError, match="at least two"):
        pg.least(GuestReview.guest_id)
    with pytest.raises(pg.QueryBuildError, match="at least one grouping set"):
        pg.grouping_sets()
    with pytest.raises(TypeError, match="within_group"):
        pg.lit(1).within_group(GuestReview.guest_id)
    with pytest.raises(ValueError, match="within_group"):
        pg.func("percentile_cont", 0.5).within_group()


@pytest.mark.unit
def test_table_alias_in_update_from_and_delete_using() -> None:
    gp = TempTreeNode.alias("gp")
    upd = (
        pg.update(TempTreeNode)
        .from_(gp)
        .set(parent_id=gp.parent_id)
        .where((TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id))
    )
    upd_sql = pg.compile(upd).sql
    assert "FROM pg_temp.temp_tree_node AS gp" in upd_sql
    assert "gp.parent_id" in upd_sql
    upd_nn = dict(extract_not_null_cols(upd))
    assert upd_nn["gp"] == ("node_id", "parent_id")

    dl = pg.delete(TempTreeNode).using(gp).where(TempTreeNode.parent_id == gp.node_id)
    dl_sql = pg.compile(dl).sql
    assert "USING pg_temp.temp_tree_node AS gp" in dl_sql
    dl_nn = dict(extract_not_null_cols(dl))
    assert dl_nn["gp"] == ("node_id", "parent_id")

    r2 = Room.alias("r2")
    upd_perm = (
        pg.update(Room).from_(r2).set(floor=r2.floor).where(Room.dormitory_id == r2.dormitory_id)
    )
    assert "FROM ops.room AS r2" in pg.compile(upd_perm).sql
    assert "room_id" in dict(extract_not_null_cols(upd_perm))["r2"]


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
    cov_stage = pg.inspect_coverage(shadow_q)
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
    cov_rollup = pg.inspect_coverage(rollup_outer)
    assert any(b.kind == "where_predicate" and b.outcome == "unknown" for b in cov_rollup.branches)

    c_rollup_cols = pg.cte(
        "c_rollup_cols",
        pg.select(Guest).columns(Guest.guest_id).group_by(pg.rollup(Guest.guest_id)),
    )
    assert "cte:c_rollup_cols" not in dict(extract_not_null_cols(pg.select(c_rollup_cols)))
