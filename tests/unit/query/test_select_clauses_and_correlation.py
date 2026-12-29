import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement as compile_stmt
from tests.test_support.dorm import Booking, CleaningTask, Dormitory, Guest, Region, Room, Task

pytestmark = pytest.mark.unit


def test_select_distinct_and_distinct_on() -> None:
    q1 = pgd.compile(pgd.select(Dormitory).columns(Dormitory.city).distinct())
    assert q1.sql == "SELECT DISTINCT city\nFROM core.dormitory"

    q2 = pgd.compile(
        pgd.select(Dormitory)
        .columns(Dormitory.city, Dormitory.dormitory_id)
        .distinct(Dormitory.city)
        .order_by(Dormitory.city.asc(), Dormitory.dormitory_id.desc())
    )
    assert q2.sql == (
        "SELECT DISTINCT ON (city) city, dormitory_id\n"
        "FROM core.dormitory\n"
        "ORDER BY city ASC, dormitory_id DESC"
    )

    q3 = pgd.compile(pgd.select(Dormitory).distinct(Dormitory.city, Dormitory.dormitory_id + 1))
    assert q3.sql.startswith("SELECT DISTINCT ON (city, dormitory_id + $1) ")


def test_correlated_exists_qualifies_columns_and_selects_1() -> None:
    q = compile_stmt(
        pgd.select(Room).where(
            pgd.exists(pgd.select(Dormitory).where(Dormitory.dormitory_id == Room.dormitory_id))
        )
    )
    expected = (
        "EXISTS (\n"
        "  SELECT 1\n"
        "  FROM core.dormitory\n"
        "  WHERE dormitory.dormitory_id = room.dormitory_id\n"
        ")"
    )
    assert expected in q.sql


def test_group_by_reuses_select_param_slots() -> None:
    member = Guest.first_name.concat(" ").concat(Guest.last_name).alias("member")
    q = compile_stmt(pgd.select(Guest).columns(member).group_by(member))
    assert q.sql.count("$1") == 2
    assert "$2" not in q.sql


def test_window_order_by_expr_and_nulls_first() -> None:
    total = pgd.fn.sum(Guest.peanut_points).alias("total")
    rk = pgd.fn.rank().over(order_by=[total.desc(nulls_first=True)]).alias("rk")
    q = compile_stmt(
        pgd.select(Guest)
        .columns(Guest.guest_id, total, rk)
        .group_by(Guest.guest_id)
        .order_by(Guest.peanut_points.asc(nulls_first=True))
    )
    assert "OVER (ORDER BY sum(peanut_points) DESC NULLS FIRST)" in q.sql
    assert "ORDER BY peanut_points ASC NULLS FIRST" in q.sql

    unaliased_q = compile_stmt(
        pgd.select(Guest).order_by((Guest.peanut_points + 1).desc(nulls_first=True))
    )
    assert "ORDER BY peanut_points + $1 DESC NULLS FIRST" in unaliased_q.sql


def test_select_except_projection_and_validation() -> None:
    q = pgd.compile(pgd.select(Region).select_except(Region.region_id, Region.parent_region_id))
    assert q.sql == "SELECT code, name\nFROM core.region"

    q_none = pgd.compile(pgd.select(Region).select_except())
    assert q_none.sql == "SELECT region_id, code, name, parent_region_id\nFROM core.region"

    r = Region.alias("r")
    q_alias = pgd.compile(pgd.select(r).select_except(r.region_id, r.parent_region_id))
    assert q_alias.sql == "SELECT r.code, r.name\nFROM core.region AS r"

    q_cti = pgd.compile(pgd.select(CleaningTask).select_except(Task.summary))
    assert "summary" not in q_cti.sql
    assert "cleaning_task.task_id" in q_cti.sql or "task_id" in q_cti.sql

    with pytest.raises(pgd.errors.QueryBuildError, match="requires a Table or TypeTable source"):
        pgd.select_expr(pgd.lit(1)).select_except(Region.code)

    with pytest.raises(pgd.errors.QueryBuildError, match="expects column references"):
        pgd.select(Region).select_except("code")

    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong to Region"):
        pgd.select(Region).select_except(Guest.email)

    with pytest.raises(pgd.errors.QueryBuildError, match="does not belong to Region"):
        pgd.select(Region).select_except(Dormitory.name)

    with pytest.raises(pgd.errors.QueryBuildError, match="excluded all columns"):
        pgd.select(Region).select_except(
            Region.region_id,
            Region.code,
            Region.name,
            Region.parent_region_id,
        )


def test_variadic_where_apply_if_when_and_aggregate_filters() -> None:
    base = pgd.select(Guest)
    assert base.where() is base
    assert base.where(None, None) is base
    multi = base.where(None, Guest.peanut_points > 0, None, Guest.last_name == "Tusk")
    assert pgd.compile(multi).sql.endswith("WHERE peanut_points > $1 AND last_name = $2")

    upd_base = pgd.update(Guest).set(peanut_points=1)
    assert upd_base.where(None, None) is upd_base
    upd_multi = upd_base.where(None, Guest.guest_id == 1, Guest.peanut_points >= 0)
    assert "WHERE guest_id = $2 AND peanut_points >= $3" in pgd.compile(upd_multi).sql

    del_multi = pgd.delete(Guest).where(Guest.guest_id == 1, None, Guest.peanut_points == 0)
    assert "WHERE guest_id = $1 AND peanut_points = $2" in pgd.compile(del_multi).sql

    q_fluent = (
        pgd.select(Guest)
        .apply_if(None, lambda q, v: q.where(Guest.last_name == v))
        .apply_if(0, lambda q, pts: q.where(Guest.peanut_points >= pts))
        .when(False, lambda q: q.limit(1, allow_unordered=True, reason="fluent branch test"))
        .when(True, lambda q: q.limit(10, allow_unordered=True, reason="fluent branch test"))
    )
    assert pgd.compile(q_fluent).sql.endswith("WHERE peanut_points >= $1\nLIMIT $2")

    agg_sql = pgd.compile(
        pgd.select(Guest).columns(
            pgd.fn.count(filter=Guest.marketing_opt_in.is_true()),
            pgd.fn.count(Guest.country, distinct=True, filter=Guest.peanut_points > 0),
            pgd.fn.sum(Guest.peanut_points, filter=Guest.marketing_opt_in.is_true()),
            pgd.fn.avg(Guest.peanut_points, filter=Guest.peanut_points > 0),
            pgd.fn.min(Guest.peanut_points, filter=Guest.peanut_points > 0),
            pgd.fn.max(Guest.peanut_points, filter=Guest.peanut_points > 0),
        )
    ).sql
    assert "count(*) FILTER (WHERE marketing_opt_in IS TRUE)" in agg_sql
    assert "count(DISTINCT country) FILTER (WHERE peanut_points > $1)" in agg_sql
    assert "sum(peanut_points) FILTER (WHERE marketing_opt_in IS TRUE)" in agg_sql
    assert "avg(peanut_points) FILTER (WHERE peanut_points > $2)" in agg_sql
    assert "min(peanut_points) FILTER (WHERE peanut_points > $3)" in agg_sql
    assert "max(peanut_points) FILTER (WHERE peanut_points > $4)" in agg_sql


def test_pipe_handle_one_or_none() -> None:
    from pgdorm.runtime import PipeHandle

    unflushed: PipeHandle[int] = PipeHandle()
    with pytest.raises(RuntimeError, match="not flushed"):
        unflushed.one_or_none()

    empty: PipeHandle[int] = PipeHandle()
    empty._resolve([], 0)
    assert empty.one_or_none() is None

    single: PipeHandle[int] = PipeHandle()
    single._resolve([42], 1)
    assert single.one_or_none() == 42

    many: PipeHandle[int] = PipeHandle()
    many._resolve([1, 2], 2)
    with pytest.raises(pgd.errors.MultipleResultsError, match="Expected at most 1 row, got 2"):
        many.one_or_none()


def test_seek_after_and_seek_before_sql_and_errors() -> None:
    with pytest.raises(pgd.errors.QueryBuildError, match=r"requires \.order_by"):
        pgd.select(Guest).seek_after(1)
    with pytest.raises(pgd.errors.QueryBuildError, match="expects 2 cursor value"):
        pgd.select(Guest).order_by(Guest.last_name.asc(), Guest.guest_id.asc()).seek_after("A")
    with pytest.raises(pgd.errors.QueryBuildError, match="only supports column ORDER BY"):
        pgd.select(Guest).order_by((Guest.peanut_points + 1).asc()).seek_after(1)
    cte = pgd.cte("g_cte", pgd.select(Guest).columns(Guest.guest_id))
    with pytest.raises(pgd.errors.QueryBuildError, match="could not resolve ORDER BY column"):
        pgd.select(cte).columns(cte[Guest.guest_id]).order_by(Guest.guest_id.asc()).seek_after(1)
    with pytest.raises(
        pgd.errors.QueryBuildError, match="requires explicit nulls_first=True or nulls_last=True"
    ):
        pgd.select(Guest).order_by(Guest.country.asc(), Guest.guest_id.asc()).seek_after("PT", 1)
    with pytest.raises(pgd.errors.QueryBuildError, match="cannot be None"):
        pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_after(None)

    # Single non-null column
    assert (
        "WHERE guest_id > $1"
        in pgd.compile(pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_after(5)).sql
    )
    assert (
        "WHERE guest_id < $1"
        in pgd.compile(pgd.select(Guest).order_by(Guest.guest_id.asc()).seek_before(5)).sql
    )
    assert (
        "WHERE guest_id < $1"
        in pgd.compile(pgd.select(Guest).order_by(Guest.guest_id.desc()).seek_after(5)).sql
    )

    # Uniform multi-column non-null -> row-value tuple comparison (also with pg.param)
    q_uni_asc = (
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.guest_id.asc())
        .seek_after("Kalahari", pgd.param("gid", int))
    )
    assert "WHERE (last_name, guest_id) > ($1, $2)" in pgd.compile(q_uni_asc).sql
    q_uni_desc = (
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.desc())
        .seek_after("Kalahari", 1)
    )
    assert "WHERE (last_name, guest_id) < ($1, $2)" in pgd.compile(q_uni_desc).sql
    q_uni_before = (
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.desc())
        .seek_before("Kalahari", 1)
    )
    assert "WHERE (last_name, guest_id) > ($1, $2)" in pgd.compile(q_uni_before).sql

    # Mixed-direction NOT NULL -> 100%-coverable trichotomy (NEVER tautological `=`)
    q_mixed = (
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.guest_id.asc())
        .seek_after("Kalahari", 10)
    )
    mixed_sql = pgd.compile(q_mixed).sql
    assert "WHERE last_name <= $1 AND (last_name < $2 OR guest_id > $3)" in mixed_sql
    assert "last_name = " not in mixed_sql

    q_mixed3 = (
        pgd.select(Guest)
        .order_by(Guest.last_name.desc(), Guest.peanut_points.asc(), Guest.guest_id.desc())
        .seek_before("Kalahari", 50, 10)
    )
    mixed3_sql = pgd.compile(q_mixed3).sql
    assert (
        "WHERE last_name >= $1 AND (last_name > $2 OR peanut_points <= $3 "
        "AND (peanut_points < $4 OR guest_id > $5))"
    ) in mixed3_sql

    # Joined & aliased columns in ORDER BY + CTE join skipped cleanly
    d_alias = Dormitory.alias("d")
    q_joined = (
        pgd.select(Room)
        .join(d_alias)
        .join_cte(cte, Room.room_id, cte[Guest.guest_id])
        .order_by(d_alias.code.desc(), Room.room_id.asc())
        .seek_after("LIS", 3)
    )
    assert "d.code <= $1 AND (d.code < $2 OR room.room_id > $3)" in pgd.compile(q_joined).sql

    # Nullable sort columns with explicit nulls_first / nulls_last
    q_nf_val = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_first=True), Guest.guest_id.asc())
        .seek_after("PT", 3)
    )
    assert "WHERE country >= $1 AND (country > $2 OR guest_id > $3)" in pgd.compile(q_nf_val).sql
    q_nl_val = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_last=True), Guest.guest_id.asc())
        .seek_after("PT", 3)
    )
    assert (
        "WHERE (country >= $1 OR country IS NULL) "
        "AND (country > $2 OR country IS NULL OR guest_id > $3)"
    ) in pgd.compile(q_nl_val).sql
    q_nf_none = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_first=True), Guest.guest_id.asc())
        .seek_after(None, 3)
    )
    assert "WHERE country IS NOT NULL OR guest_id > $1" in pgd.compile(q_nf_none).sql
    q_nl_none = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_last=True), Guest.guest_id.asc())
        .seek_after(None, 3)
    )
    assert "WHERE country IS NULL AND guest_id > $1" in pgd.compile(q_nl_none).sql
    with pytest.raises(pgd.errors.QueryBuildError, match="unique tie-breaker"):
        pgd.select(Guest).order_by(Guest.country.asc(nulls_last=True)).seek_after(None)
    with pytest.raises(
        pgd.errors.QueryBuildError, match="Cannot seek past NULL on terminal ORDER BY"
    ):
        pgd.select(Guest).order_by(Guest.country.asc(nulls_last=True)).seek_after(
            None, allow_non_unique_reason="terminal NULL guard check"
        )
    with pytest.raises(pgd.errors.QueryBuildError, match=r"cannot bind pg\.param"):
        pgd.select(Guest).order_by(Guest.country.asc(nulls_last=True)).seek_after(
            pgd.param("c", str), allow_non_unique_reason="nullable param guard check"
        )
    q_single_nf_none = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_first=True))
        .seek_after(None, allow_non_unique_reason="single-column nullable seek check")
    )
    assert "WHERE country IS NOT NULL" in pgd.compile(q_single_nf_none).sql
    q_single_nl_val = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_last=True))
        .seek_after("PT", allow_non_unique_reason="single-column nullable seek check")
    )
    assert "WHERE country > $1 OR country IS NULL" in pgd.compile(q_single_nl_val).sql
    q_single_nf_val = (
        pgd.select(Guest)
        .order_by(Guest.country.asc(nulls_first=True))
        .seek_after("PT", allow_non_unique_reason="single-column nullable seek check")
    )
    assert "WHERE country > $1" in pgd.compile(q_single_nf_val).sql
    # Leading non-null key + trailing nullable key exercises non-null branch inside nullable path
    q_mixed_null_tail = (
        pgd.select(Guest)
        .order_by(Guest.last_name.asc(), Guest.country.asc(nulls_last=True))
        .seek_after(
            "Kalahari", "PT", allow_non_unique_reason="mixed non-null + trailing nullable check"
        )
    )
    assert (
        "WHERE last_name >= $1 AND (last_name > $2 OR country > $3 OR country IS NULL)"
    ) in pgd.compile(q_mixed_null_tail).sql

    # Two nullable columns with NULL cursor parenthesizes OR tail after AND
    q_two_nulls = (
        pgd.select(Guest)
        .order_by(
            Guest.country.asc(nulls_last=True),
            Guest.pillow.asc(nulls_first=True),
            Guest.guest_id.asc(),
        )
        .seek_after(None, None, 2)
    )
    assert (
        "WHERE country IS NULL AND (pillow IS NOT NULL OR guest_id > $1)"
        in pgd.compile(q_two_nulls).sql
    )

    # Outer-joined NOT NULL column requires explicit nulls_first/nulls_last and allows None cursor
    with pytest.raises(
        pgd.errors.QueryBuildError, match="requires explicit nulls_first=True or nulls_last=True"
    ):
        (
            pgd.select(Dormitory)
            .left_join(Room)
            .order_by(Room.floor.asc(), Dormitory.dormitory_id.asc())
            .seek_after(1, 1)
        )
    q_lj_seek = (
        pgd.select(Dormitory)
        .left_join(Room)
        .order_by(Room.floor.asc(nulls_last=True), Dormitory.dormitory_id.asc())
        .seek_after(None, 2)
    )
    assert "WHERE room.floor IS NULL AND dormitory.dormitory_id > $1" in pgd.compile(q_lj_seek).sql
    r_al = Room.alias("r_seek")
    q_lj_alias = (
        pgd.select(Dormitory)
        .left_join(r_al)
        .order_by(r_al.floor.asc(nulls_last=True), Dormitory.dormitory_id.asc())
        .seek_after(None, 2)
    )
    assert "WHERE r_seek.floor IS NULL AND dormitory.dormitory_id > $1" in (
        pgd.compile(q_lj_alias).sql
    )

    # seek_before() + limit() reverses inner ORDER BY (including NULLS) and restores outer order
    q_sb_lim = (
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.peanut_points + 1)
        .order_by(Guest.country.asc(nulls_last=True), Guest.guest_id.asc())
        .seek_before("PT", 8)
        .limit(3)
    )
    sb_sql = pgd.compile(q_sb_lim).sql
    assert "ORDER BY country DESC NULLS FIRST, guest_id DESC" in sb_sql
    assert "FROM (\n" in sb_sql
    assert ") AS _pgd_seek\nORDER BY _pgd_seek._ob0 ASC NULLS LAST, _pgd_seek._ob1 ASC" in sb_sql


def test_aliased_default_filter_nested_with_recursive_cycle_and_include_offset() -> None:
    import importlib
    from dataclasses import dataclass

    from tests.test_support.model_fixtures import SoftDeleteNote

    core_mod = importlib.import_module("pgdorm.query._compile._compile_core")

    # 1. Compound __default_filter__ (deleted_at IS NULL) recursively rebinds when aliased
    sn = SoftDeleteNote.alias("sn")
    df_sql = pgd.compile(pgd.select(sn)).sql
    assert "FROM app.soft_delete_note AS sn" in df_sql
    assert "WHERE sn.deleted_at IS NULL" in df_sql
    assert "soft_delete_note.deleted_at" not in df_sql

    # 2. SEARCH / CYCLE with AliasedExpr / NamedExpr + non-default CycleClause TO / DEFAULT
    base = pgd.select(Room).columns(Room.room_id.alias("id"))
    rcte = pgd.recursive_cte(
        "rec",
        base,
        lambda r: pgd.select(r).columns(r.col("id")),
        search=pgd.SearchClause(
            order=pgd.enums.SearchOrder.DEPTH, by=Room.room_id.alias("id"), set_col="seq"
        ),
        cycle=pgd.CycleClause(
            columns=Room.room_id.alias("id"),
            set_col="is_cyc",
            using_col="path",
            mark_value="Y",
            default_value="N",
        ),
    )
    rec_sql = pgd.compile(pgd.with_(rcte, query=pgd.select(rcte).columns(rcte.col("id")))).sql
    assert "SEARCH DEPTH FIRST BY id SET seq" in rec_sql
    assert "CYCLE id SET is_cyc TO 'Y' DEFAULT 'N' USING path" in rec_sql

    # Default boolean CYCLE omits TO/DEFAULT; integer 1/0 preserves explicit TO 1 DEFAULT 0
    rcte_def = pgd.recursive_cte(
        "rec_def",
        base=pgd.select(Room).columns(Room.room_id.alias("id")),
        step=lambda r: pgd.select(r).columns(r.col("id")),
        cycle=pgd.CycleClause(columns="id", set_col="is_cyc", using_col="path"),
    )
    rec_def_sql = pgd.compile(
        pgd.with_(rcte_def, query=pgd.select(rcte_def).columns(rcte_def.col("id")))
    ).sql
    assert "CYCLE id SET is_cyc USING path" in rec_def_sql
    assert " TO " not in rec_def_sql

    rcte_int = pgd.recursive_cte(
        "rec_int",
        base=pgd.select(Room).columns(Room.room_id.alias("id")),
        step=lambda r: pgd.select(r).columns(r.col("id")),
        cycle=pgd.CycleClause(
            columns="id", set_col="is_cyc", using_col="path", mark_value=1, default_value=0
        ),
    )
    rec_int_sql = pgd.compile(
        pgd.with_(rcte_int, query=pgd.select(rcte_int).columns(rcte_int.col("id")))
    ).sql
    assert "CYCLE id SET is_cyc TO 1 DEFAULT 0 USING path" in rec_int_sql

    # ROLLUP reuses cached parameterized expressions from SELECT ($1 shared, not duplicated)
    day_bucket = pgd.func("date_trunc", "day", Booking.created_at)
    q_rollup_cached = pgd.compile(
        pgd.select(Booking)
        .columns(day_bucket.alias("day"), pgd.fn.count().alias("cnt"))
        .group_by(pgd.fn.rollup(day_bucket))
    )
    assert q_rollup_cached.params == ("day",)
    assert "ROLLUP (date_trunc($1, created_at))" in q_rollup_cached.sql

    # 3. Nested WithQuery wrapping WITH RECURSIVE flattens cleanly without duplicate CTEs
    c1 = pgd.cte("c1", pgd.select(Room).columns(Room.room_id))
    nested_rec = pgd.with_(
        c1, query=pgd.with_(rcte, query=pgd.select(rcte).columns(rcte.col("id")))
    )
    nested_sql = pgd.compile(nested_rec).sql
    assert nested_sql.startswith("WITH RECURSIVE c1 AS (")
    assert nested_sql.count("rec AS (") == 1
    assert ",\nRECURSIVE " not in nested_sql

    # Duplicate distinct CTE name across nested WithQuery & unbound CTEs raises QueryBuildError
    c1_dup = pgd.cte("c1", pgd.select(Room).columns(Room.floor))
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate CTE name 'c1'"):
        pgd.compile(
            pgd.with_(c1, query=pgd.with_(c1_dup, query=pgd.select(c1).columns(c1.col("room_id"))))
        )
    with pytest.raises(pgd.errors.QueryBuildError, match="Duplicate CTE name 'c1'"):
        pgd.compile(pgd.with_(c1, query=pgd.select(c1_dup).columns(c1_dup.col("floor"))))
    same_nested = pgd.compile(
        pgd.with_(c1, query=pgd.with_(c1, query=pgd.select(c1).columns(c1.col("room_id"))))
    ).sql
    assert same_nested.count("c1 AS (") == 1

    # _merge_with_clauses composes structured (is_recursive, cte_blocks) tuples directly
    assert core_mod._merge_with_clauses(
        (False, ["a AS (SELECT 1)"]), (True, ["b AS (SELECT 1)"]), "SELECT 1"
    ) == ("WITH RECURSIVE a AS (SELECT 1),\nb AS (SELECT 1)\nSELECT 1")
    assert core_mod._merge_with_clauses(
        (True, ["a AS (SELECT 1)"]), (True, ["b AS (SELECT 1)"]), "SELECT 1"
    ) == ("WITH RECURSIVE a AS (SELECT 1),\nb AS (SELECT 1)\nSELECT 1")

    # 4. Select.include() preserves ORDER BY inside _pgd_inc_base when offset is set without limit
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomIdDto:
        room_id: int

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormOffsetDto:
        dormitory_id: int
        rooms: list[_RoomIdDto]

    q_off = pgd.compile(
        pgd.select(Dormitory)
        .order_by(Dormitory.dormitory_id.asc())
        .offset(5)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),)))
        .into(_DormOffsetDto)
    )
    assert "ORDER BY dormitory_id ASC\n  OFFSET $1\n)" in q_off.sql

    # Include with limit (no custom on=) + single=True without ORDER BY in JsonMode.SERVER
    q_inc_lim = (
        pgd.select(Dormitory)
        .include(pgd.include(Room, alias="rooms", order_by=(Room.room_id.asc(),), limit=2))
        .into(_DormOffsetDto)
    )
    lim_json = pgd.compile(q_inc_lim).wrap_server_json(single=True).sql
    assert "CROSS JOIN LATERAL (" in lim_json
    assert "LIMIT $1" in lim_json
    assert "ORDER BY _p." not in lim_json

    # 5. DISTINCT + nested DTO without includes (non-ColBase ORDER BY) avoids trailing comma in JSON
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormCityOnly:
        city: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BookingDormDistinct:
        booking_id: int
        dormitory: _DormCityOnly | None

    q_dist_no_inc = (
        pgd.select(Booking)
        .distinct()
        .left_join(Dormitory)
        .order_by((Booking.booking_id + 1).asc())
        .into(_BookingDormDistinct)
    )
    dist_json = pgd.compile(q_dist_no_inc).wrap_server_json(single=False).sql
    assert ", \n" not in dist_json
    assert "SELECT DISTINCT booking.booking_id AS _c0, dormitory.city AS _c1\n" in dist_json


def test_distinct_on_reuses_cached_expression_slots_in_projection_and_order_by() -> None:
    from dataclasses import dataclass

    bucket = pgd.case((Guest.first_name.in_any(["Ada", "Grace"]), Guest.first_name), else_="Others")
    q = (
        pgd.select(Guest)
        .distinct(bucket)
        .columns(bucket, Guest.peanut_points)
        .order_by(bucket.asc(), Guest.peanut_points.desc())
    )
    compiled = pgd.compile(q)
    assert compiled.params == (["Ada", "Grace"], "Others")
    assert "$3" not in compiled.sql

    q_seek_before = (
        pgd.select(Guest)
        .distinct(Guest.guest_id, bucket)
        .columns(Guest.guest_id, bucket)
        .order_by(Guest.guest_id.asc())
        .seek_before(10)
        .limit(5)
    )
    c_seek = pgd.compile(q_seek_before)
    # 2 slots for `bucket` + 1 seek cursor slot + 1 LIMIT slot = 4 (not 6).
    assert len(c_seek.params) == 4

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormBucketRooms:
        dormitory_id: int
        bucket: str
        rooms: list[Room]

    dorm_bucket = pgd.case((Dormitory.city == "Lisbon", Dormitory.city), else_="Other")
    q_inc = (
        pgd.select(Dormitory)
        .distinct(dorm_bucket)
        .columns(Dormitory.dormitory_id, dorm_bucket.alias("bucket"))
        .order_by(dorm_bucket.asc())
        .include(pgd.include(Room, alias="rooms"))
        .into(_DormBucketRooms)
    )
    assert pgd.compile(q_inc).params == ("Lisbon", "Other")
