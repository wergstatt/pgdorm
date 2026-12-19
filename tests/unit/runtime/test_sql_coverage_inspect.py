import pytest

import pgdorm as pg
from pgdorm.enums import SqlBranchKind
from pgdorm.query import extract_coverage_cols, prepare, table_range_cols
from tests.test_support.dorm import (
    Booking,
    DoorEvent,
    Dormitory,
    Guest,
    MudBath,
    Region,
    Room,
    StageGuestFeed,
    Task,
)

pytestmark = pytest.mark.unit


def test_inspect_coverage_zero_docker_verifiable_and_all_skip_reasons() -> None:

    from pgdorm.testing import inspect_coverage as testing_inspect_coverage

    assert pg.inspect_coverage is testing_inspect_coverage

    # Verifiable SELECT with WHERE branches
    sel = pg.select(Guest).where(Guest.peanut_points > 10).tag("desk.vip_guests")
    cov_sel = pg.inspect_coverage(sel)
    assert cov_sel.is_probeable is True
    assert cov_sel.unprobeable_reason is None
    assert cov_sel.unprobeable_ack_reason is None
    assert cov_sel.op_tag == "desk.vip_guests"
    assert cov_sel.executions == 0
    assert len(cov_sel.branches) >= 2
    assert cov_sel.hit_counts == (0,) * len(cov_sel.branches)
    assert cov_sel.probe_sql is not None
    assert cov_sel.probe_timing == "read_only"

    # Branchless SELECT -> probe_sql=None, probe_timing=None
    cov_branchless = pg.inspect_coverage(pg.select(Region))
    assert cov_branchless.is_probeable is True
    assert cov_branchless.branches == ()
    assert cov_branchless.probe_sql is None
    assert cov_branchless.probe_timing is None

    # Verifiable UPDATE, MERGE, SetOp, WithQuery, Returning
    upd = pg.update(Guest).set(peanut_points=10).where(Guest.guest_id == 1)
    cov_upd = pg.inspect_coverage(upd)
    assert cov_upd.is_probeable is True
    assert cov_upd.probe_timing == "before_main"
    assert any(b.kind is SqlBranchKind.DML_MATCH for b in cov_upd.branches)

    cov_ret = pg.inspect_coverage(upd.returning(Guest.guest_id))
    assert cov_ret.is_probeable is True
    assert len(cov_ret.branches) == len(cov_upd.branches)

    mrg = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
    )
    assert pg.inspect_coverage(mrg).is_probeable is True

    set_op = pg.union_all(
        pg.select(Region).where(Region.code == "EU"),
        pg.select(Region).where(Region.code == "NA"),
    )
    assert pg.inspect_coverage(set_op).is_probeable is True

    read_cte = pg.cte("eu_regions", pg.select(Region).where(Region.code == "EU"))
    cov_with = pg.inspect_coverage(
        pg.with_(read_cte, query=pg.select(read_cte).columns(read_cte[Region.region_id]))
    )
    assert cov_with.is_probeable is True

    # Un-bound PreparedQuery and BoundQuery preserve branches and allow_unprobeable
    prep = prepare(
        lambda min_pts: (
            pg.select(Guest)
            .where(Guest.peanut_points >= min_pts)
            .allow_unprobeable(reason="  stale check  ")
        )
    )
    cov_prep = pg.inspect_coverage(prep)
    assert cov_prep.is_probeable is True
    assert len(cov_prep.branches) >= 2
    assert cov_prep.unprobeable_ack_reason == "stale check"
    cov_bound = pg.inspect_coverage(prep.bind(min_pts=25))
    assert cov_bound.shape_hash == cov_prep.shape_hash
    assert cov_bound.unprobeable_ack_reason == "stale check"

    # All 5 ProbeSkipReason kinds
    wcte = pg.cte(
        "bumped",
        pg.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.guest_id == 1)
        .returning(Guest.guest_id),
    )
    cov_wcte = pg.inspect_coverage(
        pg.with_(wcte, query=pg.select(wcte).columns(wcte[Guest.guest_id])).allow_unprobeable(
            reason="atomic bump"
        )
    )
    assert cov_wcte.is_probeable is False
    assert cov_wcte.unprobeable_reason == "writable_cte"
    assert cov_wcte.unprobeable_ack_reason == "atomic bump"

    cov_vol = pg.inspect_coverage(pg.select_expr(pg.func("uuidv7")))
    assert cov_vol.is_probeable is False
    assert cov_vol.unprobeable_reason == "volatile_function:uuidv7"

    cov_srf = pg.inspect_coverage(pg.select_expr(pg.func("generate_series", 1, 3)))
    assert cov_srf.is_probeable is False
    assert cov_srf.unprobeable_reason == "set_returning_expr:generate_series"

    cov_skip = pg.inspect_coverage(
        pg.select(Task).where(Task.done.is_false()).for_update(skip_locked=True)
    )
    assert cov_skip.is_probeable is False
    assert cov_skip.unprobeable_reason == "skip_locked"

    cov_ack = pg.inspect_coverage(
        pg.select(Task)
        .where(Task.done.is_false())
        .for_update(skip_locked=True)
        .allow_unprobeable(reason="worker queue claim")
    )
    assert cov_ack.is_probeable is False
    assert cov_ack.unprobeable_reason == "skip_locked"
    assert cov_ack.unprobeable_ack_reason == "worker queue claim"


def test_allow_unprobeable_all_builders_wrappers_and_validation() -> None:
    from dataclasses import dataclass

    from pgdorm.query import extract_unprobeable_ack_reason

    @dataclass
    class _IdRow:
        guest_id: int

    # Empty or whitespace-only reason raises QueryBuildError
    for bad in ("", "   ", "\t\n"):
        with pytest.raises(pg.QueryBuildError, match="non-empty reason"):
            pg.select(Region).allow_unprobeable(reason=bad)

    assert extract_unprobeable_ack_reason(None) is None

    # ShapeHash & SQL are 100% invariant under .allow_unprobeable(...)
    base_q = pg.select(Guest).where(Guest.peanut_points > 5)
    ack_q = base_q.allow_unprobeable(reason="  trimmed reason  ")
    c_base = pg.compile(base_q)
    c_ack = pg.compile(ack_q)
    assert c_base.sql == c_ack.sql
    assert c_base.shape_hash == c_ack.shape_hash
    assert extract_unprobeable_ack_reason(ack_q) == "trimmed reason"

    # All 12 builder classes + Returning (before/after) + Insert.from_select + WriteWithQuery.into
    sample_region = Region(code="EU", name="Europe")
    wcte = pg.cte(
        "w",
        pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1).returning(Guest.guest_id),
    )
    rcte = pg.cte("r", pg.select(Region))

    builders: list[pg.Executable[object]] = [
        pg.select(Region).allow_unprobeable(reason="sel"),
        pg.union_all(pg.select(Region), pg.select(Region)).allow_unprobeable(reason="setop"),
        pg.with_(rcte, query=pg.select(rcte)).allow_unprobeable(reason="with"),
        pg.with_(wcte, query=pg.select(wcte)).allow_unprobeable(reason="wwith").into(_IdRow),
        pg.insert(Region).values(sample_region).allow_unprobeable(reason="ins"),
        pg.insert_many(Region, [sample_region]).allow_unprobeable(reason="insm"),
        pg.insert(Region)
        .allow_unprobeable(reason="ins_from_sel")
        .from_select(
            pg.select(Region).columns(Region.code, Region.name), [Region.code, Region.name]
        ),
        pg.update(Region).set(name="X").where(Region.code == "EU").allow_unprobeable(reason="upd"),
        pg.delete(Region).where(Region.code == "EU").allow_unprobeable(reason="del"),
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
        .allow_unprobeable(reason="mrg"),
        # Returning before & after .allow_unprobeable
        pg.update(Region)
        .set(name="X")
        .where(Region.code == "EU")
        .allow_unprobeable(reason="before_ret")
        .returning(Region.code),
        pg.update(Region)
        .set(name="X")
        .where(Region.code == "EU")
        .returning(Region.code)
        .allow_unprobeable(reason="after_ret"),
        pg.insert(MudBath)
        .values(MudBath(bath_id=1, mud_temp_c=38))
        .returning(MudBath.mud_bath_id)
        .allow_unprobeable(reason="ins_ret"),
    ]
    for b in builders:
        assert extract_unprobeable_ack_reason(b) is not None


def test_builtins_session_mutators_rejection() -> None:
    for banned in (
        "loread",
        "lowrite",
        "setseed",
        "pg_replication_origin_session_setup",
        "pg_replication_origin_session_reset",
        "lo_open",
        "public.dblink_connect",
    ):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(banned)


def test_inspect_coverage_flags_nested_unprobeable_constructs() -> None:
    q_skip = pg.select(Guest).where(Guest.guest_id == 1).for_update(skip_locked=True)
    nested_unprobeable = [
        (
            pg.union_all(pg.select(Guest).where(pg.func("random") > 0.5), pg.select(Guest)),
            "volatile_function:random",
        ),
        (pg.select(Booking).where(pg.exists(q_skip)), "skip_locked"),
        (
            pg.with_(
                c := pg.cte("locked_g", q_skip),
                query=pg.select(c).columns(c[Guest.guest_id]),
            ),
            "skip_locked",
        ),
        (
            pg.merge(Guest).using(q_skip).on(Guest.guest_id).when_matched_delete(),
            "skip_locked",
        ),
        (
            pg.select(Dormitory).columns(
                Dormitory.code,
                pg.subquery(
                    pg.select(Room).columns(Room.room_id).for_update(skip_locked=True).limit(1)
                ).alias("r"),
            ),
            "skip_locked",
        ),
        (
            pg.select(Booking).where(
                pg.in_subquery(
                    Booking.primary_guest_id,
                    pg.select(Guest).columns(Guest.guest_id).for_update(skip_locked=True),
                )
            ),
            "skip_locked",
        ),
        (
            pg.update(Guest)
            .set(peanut_points=1)
            .where(Guest.guest_id == 1)
            .returning(pg.func("random").alias("r")),
            "volatile_function:random",
        ),
        (pg.select(Guest).order_by(pg.func("random").asc()), "volatile_function:random"),
        (
            pg.select(Guest).columns(Guest.country).group_by(Guest.country, pg.func("random")),
            "volatile_function:random",
        ),
        (
            pg.select(Guest)
            .columns(Guest.country)
            .group_by(Guest.country)
            .having(pg.func("random") > 0.5),
            "volatile_function:random",
        ),
        (pg.select(Guest).distinct(pg.func("random")), "volatile_function:random"),
        (
            pg.select(Guest).columns(pg.func("count", pg.lit(1)).filter(pg.func("random") > 0.5)),
            "volatile_function:random",
        ),
        (
            pg.select(Guest).columns(pg.func("row_number").over(partition_by=[pg.func("random")])),
            "volatile_function:random",
        ),
        (
            pg.with_(
                pg.cte("w", pg.delete(Task).where(Task.task_id == 1).returning(Task.task_id)),
                query=pg.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1),
            ),
            "writable_cte",
        ),
    ]
    for stmt, expected_reason in nested_unprobeable:
        cov = pg.inspect_coverage(stmt)
        assert cov.is_probeable is False
        assert cov.unprobeable_reason == expected_reason
        assert cov.unprobeable_ack_reason is None


def test_range_cols_srf_and_session_mutators_inspection() -> None:
    from datetime import date

    assert table_range_cols(Booking) == ("stay",)
    assert table_range_cols(Guest) == ()
    nn_cols, range_cols = extract_coverage_cols(pg.select(Booking))
    assert dict(range_cols)["booking"] == ("stay",)
    assert dict(range_cols)["desk.booking"] == ("stay",)
    assert "booking_id" in dict(nn_cols)["booking"]

    # Range lower()/upper() on NOT NULL Booking.stay must retain `unknown` via FFI range_cols.
    cov_range_lower = pg.inspect_coverage(
        pg.select(Booking).where(pg.func("lower", Booking.stay, returns=date) > date(2025, 1, 1))
    )
    assert cov_range_lower.is_probeable is True
    assert {
        b.outcome for b in cov_range_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false", "unknown"}

    # Text lower() on NOT NULL Guest.first_name still prunes `unknown`.
    cov_text_lower = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("lower", Guest.first_name, returns=str) == "jumbo")
    )
    assert {
        b.outcome for b in cov_text_lower.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
    } == {"true", "false"}

    # Strict PG functions that can return NULL on non-null args must retain `unknown`.
    for expr in (
        pg.func("substring", Guest.first_name, "xyz", returns=str) == "a",
        pg.func("to_char", Booking.created_at, "YYYY", returns=str) == "2025",
    ):
        tbl = Booking if expr is not None and "created_at" in str(expr) else Guest
        cov = pg.inspect_coverage(pg.select(tbl).where(expr))
        assert cov.is_probeable is True
        if "is_not_null" not in str(expr) and "IS NOT NULL" not in cov.sql:
            assert "unknown" in {
                b.outcome for b in cov.branches if b.kind is SqlBranchKind.WHERE_PREDICATE
            }

    # Deceptive STABLE xact-id inspectors are marked unprobeable.
    for xact_fn in ("pg_current_xact_id_if_assigned", "txid_current_if_assigned"):
        cov_x = pg.inspect_coverage(pg.select(Guest).where(pg.func(xact_fn).is_not_null()))
        assert cov_x.unprobeable_reason == f"volatile_function:{xact_fn}"

    # SRFs nested inside CASE / COALESCE / WHERE are marked set_returning_expr.
    for stmt, expected_fn in (
        (
            pg.select(Guest).columns(
                pg.case(
                    (Guest.peanut_points > 0, pg.func("generate_series", 1, 2)), else_=pg.lit(0)
                )
            ),
            "generate_series",
        ),
        (
            pg.select(Guest).columns(pg.coalesce(pg.func("generate_series", 1, 2), pg.lit(0))),
            "generate_series",
        ),
        (
            pg.select(Guest).where(pg.func("jsonb_object_keys", pg.to_jsonb(Guest)) == "x"),
            "jsonb_object_keys",
        ),
    ):
        assert pg.inspect_coverage(stmt).unprobeable_reason == f"set_returning_expr:{expected_fn}"

    # Session-state-mutating built-ins are rejected at query-build time.
    for bad_fn in ("loread", "lowrite", "setseed", "lo_open", "pg_catalog.lo_unlink"):
        with pytest.raises(pg.QueryBuildError, match="mutates session state"):
            pg.func(bad_fn, 1)

    cov_pg = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_catalog.lower", Guest.first_name, returns=str) == "a")
    )
    assert cov_pg.is_probeable is True


def test_sugar_provenance_and_sti_inspection() -> None:
    from dataclasses import dataclass

    from tests.test_support.dorm import CleaningTask, FrontDeskNote, Room

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _RoomRow:
        number: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DormWithRooms:
        code: str
        room: list[_RoomRow]

    # 1. Select.include() emits INCLUDE_CHILDREN instead of raw lateral join noise.
    cov_inc = pg.inspect_coverage(pg.select(Dormitory).include(Room).into(_DormWithRooms))
    assert {b.kind for b in cov_inc.branches} == {SqlBranchKind.INCLUDE_CHILDREN}

    # 2. seek_after emits SEEK_CURSOR instead of compound tuple comparison explosion.
    cov_seek = pg.inspect_coverage(
        pg.select(Guest).order_by(Guest.guest_id.asc()).seek_after(10).limit(5)
    )
    assert {b.kind for b in cov_seek.branches} == {SqlBranchKind.SEEK_CURSOR}

    # 3. semi_join / anti_join strip internal auto-FK correlation noise.
    cov_semi = pg.inspect_coverage(pg.select(Dormitory).semi_join(Room))
    assert {b.kind for b in cov_semi.branches} == {SqlBranchKind.WHERE_PREDICATE}
    assert len(cov_semi.branches) == 2

    # 4. asof_join / knn_join emit concise join_match outcomes.
    cov_asof = pg.inspect_coverage(
        pg.select(Booking)
        .asof_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_asof.branches} == {SqlBranchKind.JOIN_MATCH}
    cov_knn = pg.inspect_coverage(
        pg.select(Booking)
        .knn_join(
            DoorEvent,
            on_at=(Booking.created_at, DoorEvent.scanned_at),
            by=(Booking.dormitory_id, DoorEvent.dormitory_id),
            k=2,
        )
        .allow_seq_scan(reason="unit inspection")
    )
    assert {b.kind for b in cov_knn.branches} == {SqlBranchKind.JOIN_MATCH}

    # 5. STI CleaningTask inspection includes discriminator predicate branches.
    cov_sti = pg.inspect_coverage(
        pg.select(CleaningTask).where(CleaningTask.done.is_false()).tag("sti.cleaning")
    )
    assert cov_sti.is_probeable is True
    assert cov_sti.total_count >= 2
    assert FrontDeskNote.__pg_optimistic_lock__ is True


def test_inspect_coverage_dynamic_safe_functions() -> None:
    stmt = pg.select(Guest).where(pg.func("similarity", Guest.first_name, "jumbo") > 0.3)
    cov_default = pg.inspect_coverage(stmt)
    assert cov_default.is_probeable is False
    assert cov_default.unprobeable_reason == "volatile_function:similarity"

    cov_safe = pg.inspect_coverage(stmt, safe_functions=("similarity",))
    assert cov_safe.is_probeable is True
    assert cov_safe.total_count == 3

    # Deceptive-stable built-ins remain hard-blocked even if listed in safe_functions.
    cov_deceptive = pg.inspect_coverage(
        pg.select(Guest).where(pg.func("pg_current_xact_id_if_assigned").is_not_null()),
        safe_functions=("pg_current_xact_id_if_assigned",),
    )
    assert cov_deceptive.is_probeable is False
    assert cov_deceptive.unprobeable_reason == "volatile_function:pg_current_xact_id_if_assigned"


def test_greatest_least_default_and_strict_profile_inspection() -> None:
    from tests.test_support.dorm import Room

    # GREATEST / LEAST are extracted by default (strict=False).
    q_gl = pg.select(Guest).columns(
        pg.greatest(Guest.peanut_points, pg.lit(10)).alias("hi"),
        pg.least(Guest.peanut_points, pg.lit(50)).alias("lo"),
    )
    cov_gl = pg.inspect_coverage(q_gl)
    assert cov_gl.is_probeable is True
    assert SqlBranchKind.GREATEST_LEAST_ARG in {b.kind for b in cov_gl.branches}

    # INNER JOIN, LIMIT, DISTINCT, and = ANY($1) expand only under strict=True.
    q_inner = pg.select(Dormitory).join(Room)
    assert pg.inspect_coverage(q_inner).total_count == 0
    assert SqlBranchKind.JOIN_MATCH in {
        b.kind for b in pg.inspect_coverage(q_inner, strict=True).branches
    }

    q_lim = pg.select(Guest).order_by(Guest.guest_id.asc()).limit(2)
    assert pg.inspect_coverage(q_lim).total_count == 0
    assert SqlBranchKind.LIMIT_OFFSET in {
        b.kind for b in pg.inspect_coverage(q_lim, strict=True).branches
    }

    q_dist = pg.select(Guest).columns(Guest.country).distinct()
    assert pg.inspect_coverage(q_dist).total_count == 0
    assert SqlBranchKind.DISTINCT_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_dist, strict=True).branches
    }

    q_any = pg.select(Guest).where(Guest.country.in_any(["KE", "PT"]))
    assert SqlBranchKind.ARRAY_PRED_OUTCOME not in {
        b.kind for b in pg.inspect_coverage(q_any).branches
    }
    assert SqlBranchKind.ARRAY_PRED_OUTCOME in {
        b.kind for b in pg.inspect_coverage(q_any, strict=True).branches
    }
