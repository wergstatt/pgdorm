import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from pgdorm.enums import SqlBranchKind
from pgdorm.query import prepare
from pgdorm.runtime import inspect_coverage as runtime_inspect_coverage
from pgdorm.testing import inspect_coverage
from tests.test_support.dorm import (
    Booking,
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
    assert runtime_inspect_coverage is inspect_coverage
    assert not hasattr(pg, "inspect_coverage")

    # Verifiable SELECT with WHERE branches
    sel = pg.select(Guest).where(Guest.peanut_points > 10).tag("desk.vip_guests")
    cov_sel = inspect_coverage(sel)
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
    cov_branchless = inspect_coverage(pg.select(Region))
    assert cov_branchless.is_probeable is True
    assert cov_branchless.branches == ()
    assert cov_branchless.probe_sql is None
    assert cov_branchless.probe_timing is None

    # Verifiable UPDATE, MERGE, SetOp, WithQuery, Returning
    upd = pg.update(Guest).set(peanut_points=10).where(Guest.guest_id == 1)
    cov_upd = inspect_coverage(upd)
    assert cov_upd.is_probeable is True
    assert cov_upd.probe_timing == "before_main"
    assert any(b.kind is SqlBranchKind.DML_MATCH for b in cov_upd.branches)

    cov_ret = inspect_coverage(upd.returning(Guest.guest_id))
    assert cov_ret.is_probeable is True
    assert len(cov_ret.branches) == len(cov_upd.branches)

    mrg = (
        pg.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
    )
    assert inspect_coverage(mrg).is_probeable is True

    set_op = pg.union_all(
        pg.select(Region).where(Region.code == "EU"),
        pg.select(Region).where(Region.code == "NA"),
    )
    assert inspect_coverage(set_op).is_probeable is True

    read_cte = pg.cte("eu_regions", pg.select(Region).where(Region.code == "EU"))
    cov_with = inspect_coverage(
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
    cov_prep = inspect_coverage(prep)
    assert cov_prep.is_probeable is True
    assert len(cov_prep.branches) >= 2
    assert cov_prep.unprobeable_ack_reason == "stale check"
    cov_bound = inspect_coverage(prep.bind(min_pts=25))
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
    cov_wcte = inspect_coverage(
        pg.with_(wcte, query=pg.select(wcte).columns(wcte[Guest.guest_id])).allow_unprobeable(
            reason="atomic bump"
        )
    )
    assert cov_wcte.is_probeable is False
    assert cov_wcte.unprobeable_reason == "writable_cte"
    assert cov_wcte.unprobeable_ack_reason == "atomic bump"

    cov_vol = inspect_coverage(pg.select_expr(pg.func("uuidv7")))
    assert cov_vol.is_probeable is False
    assert cov_vol.unprobeable_reason == "volatile_function:uuidv7"

    cov_srf = inspect_coverage(pg.select_expr(pg.func("generate_series", 1, 3)))
    assert cov_srf.is_probeable is False
    assert cov_srf.unprobeable_reason == "set_returning_expr:generate_series"

    cov_skip = inspect_coverage(
        pg.select(Task).where(Task.done.is_false()).for_update(skip_locked=True)
    )
    assert cov_skip.is_probeable is False
    assert cov_skip.unprobeable_reason == "skip_locked"

    cov_ack = inspect_coverage(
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

    from pgdorm.query._internal import extract_unprobeable_ack_reason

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

    builders: list[pgt.Executable[object]] = [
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
        cov = inspect_coverage(stmt)
        assert cov.is_probeable is False
        assert cov.unprobeable_reason == expected_reason
        assert cov.unprobeable_ack_reason is None
