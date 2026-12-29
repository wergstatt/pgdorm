from dataclasses import dataclass

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.query._internal import compile_statement, extract_not_null_cols, hydration_target
from tests.test_support.dorm import (
    DoorEvent,
    Guest,
    GuestReview,
    GuestReviewArchive,
    Room,
    SecurityDeskLog,
    SpeciesType,
)
from tests.test_support.external_fk_fixtures import TempTreeNode


@dataclass(frozen=True, kw_only=True, slots=True)
class ReviewRow:
    guest_review_id: int
    title: str


@pytest.mark.unit
def test_multi_table_update_and_delete() -> None:
    cand = pgd.cte(
        "candidate",
        pgd.select(GuestReview)
        .columns(GuestReview.guest_review_id)
        .where(GuestReview.title == "pending")
        .order_by(GuestReview.guest_id.desc())
        .limit(1)
        .for_update(skip_locked=True),
    )
    claim = (
        pgd.update(GuestReview)
        .set(title="running", guest_id=GuestReview.guest_id + 1)
        .from_(cand)
        .where(GuestReview.guest_review_id == cand[GuestReview.guest_review_id])
        .returning(GuestReview.guest_review_id, GuestReview.title)
    )
    sql = pgd.compile(pgd.with_(cand, query=claim)).sql
    assert "WITH candidate AS" in sql
    assert "UPDATE desk.guest_review" in sql
    assert "FROM candidate" in sql
    assert "RETURNING" in sql

    w_alias = DoorEvent.alias("w")
    upd_tbl = (
        pgd.update(GuestReview)
        .set(title="assigned")
        .from_(w_alias)
        .where(GuestReview.body == w_alias.badge_code)
    )
    assert "FROM security.door_event AS w" in pgd.compile(upd_tbl).sql

    del_q = (
        pgd.delete(GuestReview)
        .using(DoorEvent)
        .where((GuestReview.body == DoorEvent.badge_code) & DoorEvent.granted.is_false())
        .returning(GuestReview.guest_review_id)
    )
    del_sql = pgd.compile(del_q).sql
    assert "DELETE FROM desk.guest_review" in del_sql
    assert "USING security.door_event" in del_sql

    with pytest.raises(pgd.errors.QueryBuildError, match="at least one source"):
        pgd.update(GuestReview).from_()
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one source"):
        pgd.delete(GuestReview).using()

    # Valid TypeTable & UnnestSource sources are accepted alongside Table/alias/CTE.
    u_src = pgd.unnest(code=["a"])
    assert pgd.update(GuestReview).from_(SpeciesType, u_src)
    assert pgd.delete(GuestReview).using(SpeciesType.alias("st"), u_src)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bad_source", "expected_type"),
    [
        pytest.param(pgd.select(Guest), "Select", id="select"),
        pytest.param("door_event", "str", id="str"),
        pytest.param(42, "int", id="int"),
        pytest.param(pgd.Table, "TableMeta", id="table_base"),
        pytest.param(pgd.TypeTable, "TypeTableMeta", id="type_table_base"),
        pytest.param(SecurityDeskLog, "TableMeta", id="abstract_table"),
        pytest.param(
            Guest(email="a@herd.org", first_name="A", last_name="B"),
            "Guest",
            id="row_instance",
        ),
    ],
)
def test_update_from_and_delete_using_reject_unsupported_sources_eagerly(
    bad_source: object, expected_type: str
) -> None:
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=(
            rf"Update\.from_\(\.\.\.\) expects a concrete Table/TypeTable, CTE, or "
            rf"UnnestSource, got {expected_type}"
        ),
    ):
        pgd.update(GuestReview).from_(bad_source)  # ty: ignore[invalid-argument-type]
    with pytest.raises(
        pgd.errors.QueryBuildError,
        match=(
            rf"Delete\.using\(\.\.\.\) expects a concrete Table/TypeTable, CTE, or "
            rf"UnnestSource, got {expected_type}"
        ),
    ):
        pgd.delete(GuestReview).using(bad_source)  # ty: ignore[invalid-argument-type]


@pytest.mark.unit
def test_writable_ctes_and_with_query_typing() -> None:
    deleted = pgd.cte(
        "deleted",
        pgd.delete(GuestReview)
        .where(GuestReview.title == "done")
        .returning(GuestReview.guest_id, GuestReview.title),
    )
    assert isinstance(deleted, pgt.WriteCte)
    archive_ins = pgd.insert(GuestReviewArchive).from_select(
        pgd.select(deleted).columns(deleted[GuestReview.guest_id], deleted[GuestReview.title]),
        columns=[GuestReviewArchive.guest_id, GuestReviewArchive.title],
    )
    wq = pgd.with_(deleted, query=archive_ins)
    assert isinstance(wq, pgt.WriteWithQuery)
    assert not isinstance(wq, pgt.ReadQuery)
    sql = pgd.compile(wq).sql
    assert "WITH deleted AS (\n  DELETE FROM desk.guest_review" in sql
    assert "INSERT INTO desk.guest_review_archive" in sql

    read_from_write = pgd.with_(
        deleted, query=pgd.select(deleted).columns(deleted[GuestReview.title])
    ).into(ReviewRow)
    rfw_plan = getattr(hydration_target(read_from_write), "__pg_into_plan__", None)
    assert rfw_plan is not None
    assert rfw_plan[0] is ReviewRow
    assert hydration_target(pgd.with_(deleted, query=archive_ins)) is None

    set_cte = pgd.cte(
        "combined",
        pgd.union_all(
            pgd.select(GuestReview).columns(GuestReview.body),
            pgd.select(DoorEvent).columns(DoorEvent.badge_code),
        ),
    )
    assert isinstance(set_cte, pgt.Cte)
    assert (
        "UNION ALL"
        in pgd.compile(
            pgd.with_(set_cte, query=pgd.select(set_cte).columns(set_cte[GuestReview.body]))
        ).sql
    )

    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty"):
        pgd.cte("bad_del", pgd.delete(GuestReview).where(GuestReview.guest_review_id == 1))
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty"):
        pgd.cte("bad_merge", pgd.merge(GuestReview))
    with pytest.raises(pgd.errors.QueryBuildError, match="does not support"):
        pgd.cte("bad_with", wq)


@pytest.mark.unit
def test_lateral_explicit_join_on_and_cte_rooted_join() -> None:
    top_reviews = pgd.lateral(
        pgd.select(GuestReview)
        .columns(GuestReview.guest_review_id, GuestReview.guest_id)
        .where(GuestReview.body == DoorEvent.badge_code)
        .order_by(GuestReview.guest_id.desc())
        .limit(2),
        alias="top_j",
    )
    q_lat = (
        pgd.select(DoorEvent)
        .join_lateral(top_reviews)
        .columns(
            DoorEvent.door_event_id,
            top_reviews[GuestReview.guest_review_id],
            top_reviews[GuestReview.guest_id],
        )
    )
    lat_sql = pgd.compile(q_lat).sql
    assert "LEFT JOIN LATERAL" in lat_sql
    assert "AS top_j" in lat_sql

    corr_lat = pgd.lateral(
        pgd.select(GuestReview)
        .columns(GuestReview.title, GuestReview.score)
        .where(GuestReview.guest_id == Guest.guest_id)
        .order_by(GuestReview.score.desc())
        .limit(1),
        alias="top_note",
    )
    corr_sql = pgd.compile(
        pgd.select(Guest)
        .join_lateral(corr_lat)
        .columns(Guest.first_name, corr_lat[GuestReview.title])
    ).sql
    assert "WHERE guest_review.guest_id = guest.guest_id" in corr_sql
    assert "WHERE guest_id = guest_id" not in corr_sql

    q_cross_lat = (
        pgd.select(DoorEvent)
        .join_lateral(top_reviews, kind=pgd.enums.LateralJoinKind.CROSS)
        .columns(DoorEvent.door_event_id)
    )
    assert "CROSS JOIN LATERAL" in pgd.compile(q_cross_lat).sql

    q_on = (
        pgd.select(DoorEvent)
        .join(
            GuestReview,
            kind=pgd.enums.JoinKind.RIGHT,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
        .join(GuestReviewArchive, kind=pgd.enums.JoinKind.CROSS)
        .columns(DoorEvent.door_event_id, GuestReview.guest_review_id)
    )
    on_sql = pgd.compile(q_on).sql
    assert "RIGHT JOIN desk.guest_review ON" in on_sql
    assert "CROSS JOIN desk.guest_review_archive" in on_sql

    c = pgd.cte("c", pgd.select(DoorEvent).columns(DoorEvent.badge_code))
    q_cte_join = (
        pgd.select(c)
        .join(
            GuestReview,
            kind=pgd.enums.JoinKind.FULL,
            on=(c[DoorEvent.badge_code] == GuestReview.body),
        )
        .columns(GuestReview.guest_review_id)
    )
    assert "FULL JOIN desk.guest_review ON" in pgd.compile(q_cte_join).sql

    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty alias"):
        pgd.lateral(pgd.select(GuestReview), alias="  ")
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN LATERAL"):
        pgd.select(DoorEvent).join_lateral(
            top_reviews, kind=pgd.enums.LateralJoinKind.CROSS, on=pgd.lit(True)
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="CROSS JOIN cannot"):
        pgd.select(DoorEvent).join(
            GuestReview,
            kind=pgd.enums.JoinKind.CROSS,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="Cannot combine"):
        pgd.select(DoorEvent).join(
            GuestReview,
            via=GuestReview.guest_review_id,
            on=(DoorEvent.badge_code == GuestReview.body),
        )
    with pytest.raises(TypeError, match="CTE-rooted"):
        pgd.select(c).join(GuestReview)
    with pytest.raises(TypeError, match="table-less"):
        pgd.select_expr(pgd.lit(1)).join(GuestReview, on=pgd.lit(True))
    bad_lat = pgd.lateral("not-a-select", alias="x")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"pg\.lateral\(\) expects a Select"):
        compile_statement(pgd.select(DoorEvent).join_lateral(bad_lat))


@pytest.mark.unit
def test_pipe_combinators_funcs_grouping_and_operators() -> None:
    def only_granted(q: pgt.Select[DoorEvent]) -> pgt.Select[DoorEvent]:
        return q.where(DoorEvent.granted.is_true())

    piped = pgd.select(DoorEvent).pipe(only_granted).where(None).where(pgd.and_(None, None))
    assert "IS TRUE" in pgd.compile(piped).sql
    assert pgd.and_() is None
    assert pgd.or_() is None
    assert pgd.and_(DoorEvent.granted.is_true(), None) is not None
    assert pgd.or_(None, DoorEvent.granted.is_true(), DoorEvent.door_event_id > 1) is not None

    upd_none = (
        pgd.update(DoorEvent).set(granted=False).where(None).where(DoorEvent.door_event_id == 1)
    )
    assert "WHERE" in pgd.compile(upd_none).sql
    del_none = pgd.delete(DoorEvent).where(None).where(DoorEvent.door_event_id == 1)
    assert "WHERE" in pgd.compile(del_none).sql

    q_funcs = (
        pgd.select(GuestReview)
        .columns(
            pgd.fn.coalesce(GuestReview.title, "unknown"),
            pgd.fn.coalesce(GuestReview.title.cast("text", returns=str), "fallback"),
            pgd.fn.nullif(GuestReview.title, "empty"),
            pgd.fn.greatest(GuestReview.guest_id, 0),
            pgd.fn.greatest(0, GuestReview.guest_id),
            pgd.fn.least(GuestReview.guest_id, 100),
            pgd.fn.array_agg(
                GuestReview.guest_review_id,
                distinct=True,
                order_by=[GuestReview.guest_id.desc()],
                filter=GuestReview.guest_id > 0,
            ),
            pgd.fn.string_agg(GuestReview.title, ",", order_by=[GuestReview.guest_review_id.asc()]),
            pgd.fn.jsonb_agg(
                pgd.fn.to_jsonb(GuestReview), order_by=[GuestReview.guest_review_id.asc()]
            ),
            pgd.fn.bool_and(GuestReview.guest_id > 0),
            pgd.fn.bool_or(GuestReview.guest_id > 10),
            pgd.fn.percentile_cont(0.5, order_by=GuestReview.guest_id),
            pgd.fn.percentile_disc(0.9, order_by=[GuestReview.guest_id.desc()]),
            pgd.func(
                "string_agg", GuestReview.title, "|", order_by=[GuestReview.guest_review_id.asc()]
            ),
            pgd.func("percentile_cont", 0.5).within_group(GuestReview.guest_id),
        )
        .group_by(
            pgd.fn.cube(GuestReview.body, GuestReview.title),
            pgd.fn.grouping_sets([GuestReview.body], ()),
        )
    )
    fsql = pgd.compile(q_funcs).sql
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

    tup = pgd.tuple_(GuestReview.guest_id, GuestReview.guest_id + 1)
    assert isinstance(tup > (1, 2), pgd.Expr)

    ops_q = pgd.select(GuestReview).where(
        pgd.and_(
            GuestReview.title.not_ilike("%err%"),
            GuestReview.title.regex("^run"),
            GuestReview.title.iregex("^RUN"),
            GuestReview.title.not_regex("^bad"),
            GuestReview.title.not_iregex("^BAD"),
        )
    )
    osql = pgd.compile(ops_q).sql
    for op in ("NOT ILIKE", " ~ ", " ~* ", " !~ ", " !~* "):
        assert op in osql

    with pytest.raises(pgd.errors.QueryBuildError, match="at least two"):
        pgd.fn.coalesce(GuestReview.title)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least two"):
        pgd.fn.greatest(GuestReview.guest_id)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least two"):
        pgd.fn.least(GuestReview.guest_id)
    with pytest.raises(pgd.errors.QueryBuildError, match="at least one grouping set"):
        pgd.fn.grouping_sets()
    with pytest.raises(TypeError, match="within_group"):
        pgd.lit(1).within_group(GuestReview.guest_id)
    with pytest.raises(ValueError, match="within_group"):
        pgd.func("percentile_cont", 0.5).within_group()


@pytest.mark.unit
def test_table_alias_in_update_from_and_delete_using() -> None:
    gp = TempTreeNode.alias("gp")
    upd = (
        pgd.update(TempTreeNode)
        .from_(gp)
        .set(parent_id=gp.parent_id)
        .where((TempTreeNode.parent_id == gp.node_id) & (gp.parent_id != TempTreeNode.parent_id))
    )
    upd_sql = pgd.compile(upd).sql
    assert "FROM pg_temp.temp_tree_node AS gp" in upd_sql
    assert "gp.parent_id" in upd_sql
    upd_nn = dict(extract_not_null_cols(upd))
    assert upd_nn["gp"] == ("node_id", "parent_id")

    dl = pgd.delete(TempTreeNode).using(gp).where(TempTreeNode.parent_id == gp.node_id)
    dl_sql = pgd.compile(dl).sql
    assert "USING pg_temp.temp_tree_node AS gp" in dl_sql
    dl_nn = dict(extract_not_null_cols(dl))
    assert dl_nn["gp"] == ("node_id", "parent_id")

    r2 = Room.alias("r2")
    upd_perm = (
        pgd.update(Room).from_(r2).set(floor=r2.floor).where(Room.dormitory_id == r2.dormitory_id)
    )
    assert "FROM ops.room AS r2" in pgd.compile(upd_perm).sql
    assert "room_id" in dict(extract_not_null_cols(upd_perm))["r2"]

    # SetOp.limit(0) is a valid non-negative lower bound
    u_zero = pgd.union(
        pgd.select(GuestReview).columns(GuestReview.guest_id),
        pgd.select(GuestReviewArchive).columns(GuestReviewArchive.guest_id),
    ).limit(0)
    u_zero_c = pgd.compile(u_zero)
    assert "LIMIT $1" in u_zero_c.sql
    assert u_zero_c.params == (0,)
