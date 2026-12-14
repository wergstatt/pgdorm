from dataclasses import dataclass

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.query import compile_statement, hydration_target
from tests.test_support.dorm import DoorEvent, Guest, GuestReview, GuestReviewArchive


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
        .where(GuestReview.guest_review_id == cand.col("guest_review_id", int))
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
        pg.select(deleted).columns(deleted.col("guest_id", int), deleted.col("title", str)),
        columns=[GuestReviewArchive.guest_id, GuestReviewArchive.title],
    )
    wq = pg.with_(deleted, query=archive_ins)
    assert isinstance(wq, pgt.WriteWithQuery)
    assert not isinstance(wq, pgt.ReadQuery)
    sql = pg.compile(wq).sql
    assert "WITH deleted AS (\n  DELETE FROM desk.guest_review" in sql
    assert "INSERT INTO desk.guest_review_archive" in sql

    read_from_write = pg.with_(
        deleted, query=pg.select(deleted).columns(deleted.col("title", str))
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
            pg.with_(set_cte, query=pg.select(set_cte).columns(set_cte.col("body", str)))
        ).sql
    )

    with pytest.raises(pg.QueryBuildError, match="non-empty"):
        pg.cte("bad_del", pg.delete(GuestReview).where(GuestReview.guest_review_id == 1))
    with pytest.raises(pg.QueryBuildError, match="does not support"):
        pg.cte("bad_merge", pg.merge(GuestReview))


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
            top_reviews.col("guest_review_id", int),
            top_reviews.col("guest_id"),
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
        .columns(Guest.first_name, corr_lat.col("title", str))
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
            on=(c.col("badge_code", str) == GuestReview.body),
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
            pg.jsonb_agg(GuestReview.meta, order_by=[GuestReview.guest_review_id.asc()]),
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
            GuestReview.meta.json_path_text("meta", "env") == "prod",
            GuestReview.meta.json_has_any_key(["a", "b"]),
            GuestReview.meta.json_has_all_keys(["a", "b"]),
            GuestReview.meta.json_delete("tmp") == GuestReview.meta.json_delete(0),
            GuestReview.meta.json_delete_path(["a", "b"]).is_not_null(),
            GuestReview.meta.contained_by({"a": 1}),
        )
    )
    osql = pg.compile(ops_q).sql
    for op in ("NOT ILIKE", " ~ ", " ~* ", " !~ ", " !~* ", "#>>", "?|", "?&", " - ", "#-", "<@"):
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
