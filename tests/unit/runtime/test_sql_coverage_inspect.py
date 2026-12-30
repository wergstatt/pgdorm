from dataclasses import dataclass

import pytest

import pgdorm as pgd
from pgdorm.enums import SqlBranchKind
from pgdorm.query import prepare
from pgdorm.query._internal import extract_unprobeable_ack_reason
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


@dataclass
class _IdRow:
    guest_id: int


def test_inspect_coverage_zero_docker_verifiable_and_all_skip_reasons() -> None:
    assert runtime_inspect_coverage is inspect_coverage
    assert not hasattr(pgd, "inspect_coverage")

    sel = pgd.select(Guest).where(Guest.peanut_points > 10).tag("desk.vip_guests")
    cov_sel = inspect_coverage(sel)
    assert (cov_sel.is_probeable, cov_sel.unprobeable_reason, cov_sel.unprobeable_ack_reason) == (
        True,
        None,
        None,
    )
    assert (cov_sel.op_tag, cov_sel.executions, cov_sel.probe_timing) == (
        "desk.vip_guests",
        0,
        "read_only",
    )
    assert len(cov_sel.branches) >= 2
    assert cov_sel.hit_counts == (0,) * len(cov_sel.branches)
    assert cov_sel.probe_sql is not None

    cov_bl = inspect_coverage(pgd.select(Region))
    assert (cov_bl.is_probeable, cov_bl.branches, cov_bl.probe_sql, cov_bl.probe_timing) == (
        True,
        (),
        None,
        None,
    )

    upd = pgd.update(Guest).set(peanut_points=10).where(Guest.guest_id == 1)
    cov_upd = inspect_coverage(upd)
    assert cov_upd.is_probeable
    assert cov_upd.probe_timing == "before_main"
    assert any(b.kind is SqlBranchKind.DML_MATCH for b in cov_upd.branches)
    assert len(inspect_coverage(upd.returning(Guest.guest_id)).branches) == len(cov_upd.branches)

    rcte = pgd.cte("eu_regions", pgd.select(Region).where(Region.code == "EU"))
    for stmt in (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points),
        pgd.union_all(
            pgd.select(Region).where(Region.code == "EU"),
            pgd.select(Region).where(Region.code == "NA"),
        ),
        pgd.with_(rcte, query=pgd.select(rcte).columns(rcte[Region.region_id])),
    ):
        assert inspect_coverage(stmt).is_probeable is True

    prep = prepare(
        lambda min_pts: (
            pgd.select(Guest)
            .where(Guest.peanut_points >= min_pts)
            .allow_unprobeable(reason="  stale check  ")
        )
    )
    cov_prep = inspect_coverage(prep)
    assert cov_prep.is_probeable
    assert len(cov_prep.branches) >= 2
    assert cov_prep.unprobeable_ack_reason == "stale check"
    cov_bound = inspect_coverage(prep.bind(min_pts=25))
    assert (cov_bound.shape_hash, cov_bound.unprobeable_ack_reason) == (
        cov_prep.shape_hash,
        "stale check",
    )

    wcte = pgd.cte(
        "bumped",
        pgd.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.guest_id == 1)
        .returning(Guest.guest_id),
    )
    skip_q = pgd.select(Task).where(Task.done.is_false()).for_update(skip_locked=True)
    cov_skip = inspect_coverage(skip_q)
    assert cov_skip.is_probeable is True
    assert cov_skip.probe_sql is not None
    assert "SKIP LOCKED" not in cov_skip.probe_sql
    assert any("skip_locked" in n for n in cov_skip.probe_notes)

    skip_cases = [
        (
            pgd.with_(wcte, query=pgd.select(wcte).columns(wcte[Guest.guest_id])).allow_unprobeable(
                reason="atomic bump"
            ),
            "writable_cte: main query depends on bumped",
            "atomic bump",
        ),
        (
            pgd.select(Guest).where(Guest.email == pgd.func("uuidv7").cast(str)),
            "volatile_function:uuidv7",
            None,
        ),
        (
            pgd.select_expr(pgd.func("generate_series", 1, 3)),
            "set_returning_expr:generate_series",
            None,
        ),
    ]
    for stmt, reason, ack in skip_cases:
        cov = inspect_coverage(stmt)
        assert (cov.is_probeable, cov.unprobeable_reason, cov.unprobeable_ack_reason) == (
            False,
            reason,
            ack,
        )


@pytest.mark.parametrize("bad", ["", "   ", "\t\n"])
def test_allow_unprobeable_rejects_blank(bad: str) -> None:
    with pytest.raises(pgd.errors.QueryBuildError, match="non-empty reason"):
        pgd.select(Region).allow_unprobeable(reason=bad)


def test_allow_unprobeable_all_builders_and_invariance() -> None:
    assert extract_unprobeable_ack_reason(None) is None
    base_q = pgd.select(Guest).where(Guest.peanut_points > 5)
    ack_q = base_q.allow_unprobeable(reason="  trimmed reason  ")
    c_base, c_ack = pgd.compile(base_q), pgd.compile(ack_q)
    assert (c_base.sql, c_base.shape_hash) == (c_ack.sql, c_ack.shape_hash)
    assert extract_unprobeable_ack_reason(ack_q) == "trimmed reason"

    sample_region = Region(code="EU", name="Europe")
    upd_base = pgd.update(Region).set(name="X").where(Region.code == "EU")
    wcte = pgd.cte(
        "w",
        pgd.update(Guest).set(peanut_points=1).where(Guest.guest_id == 1).returning(Guest.guest_id),
    )
    rcte = pgd.cte("r", pgd.select(Region))
    builders = [
        pgd.select(Region).allow_unprobeable(reason="sel"),
        pgd.union_all(pgd.select(Region), pgd.select(Region)).allow_unprobeable(reason="setop"),
        pgd.with_(rcte, query=pgd.select(rcte)).allow_unprobeable(reason="with"),
        pgd.with_(wcte, query=pgd.select(wcte)).allow_unprobeable(reason="wwith").into(_IdRow),
        pgd.insert(Region).values(sample_region).allow_unprobeable(reason="ins"),
        pgd.insert(Region).values([sample_region]).allow_unprobeable(reason="insm"),
        pgd.insert(Region)
        .allow_unprobeable(reason="ins_from_sel")
        .from_select(
            pgd.select(Region).columns(Region.code, Region.name), [Region.code, Region.name]
        ),
        upd_base.allow_unprobeable(reason="upd"),
        pgd.delete(Region).where(Region.code == "EU").allow_unprobeable(reason="del"),
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
        .allow_unprobeable(reason="mrg"),
        upd_base.allow_unprobeable(reason="before_ret").returning(Region.code),
        upd_base.returning(Region.code).allow_unprobeable(reason="after_ret"),
        pgd.insert(MudBath)
        .values(MudBath(bath_id=1, mud_temp_c=38))
        .returning(MudBath.mud_bath_id)
        .allow_unprobeable(reason="ins_ret"),
    ]
    assert all(extract_unprobeable_ack_reason(b) is not None for b in builders)


@pytest.mark.parametrize(
    "banned",
    [
        "loread",
        "lowrite",
        "setseed",
        "pg_replication_origin_session_setup",
        "pg_replication_origin_session_reset",
        "lo_open",
        "public.dblink_connect",
    ],
)
def test_builtins_session_mutators_rejection(banned: str) -> None:
    with pytest.raises(pgd.errors.QueryBuildError, match="mutates session state"):
        pgd.func(banned)


def test_inspect_coverage_flags_nested_unprobeable_constructs() -> None:
    q_skip = pgd.select(Guest).where(Guest.guest_id == 1).for_update(skip_locked=True)
    rand = pgd.func("random")
    skip_id = pgd.select(Guest).columns(Guest.guest_id).for_update(skip_locked=True)
    c = pgd.cte("locked_g", q_skip)
    for skip_stmt in (
        pgd.select(Booking).where(pgd.exists(q_skip)),
        pgd.with_(c, query=pgd.select(c).columns(c[Guest.guest_id])),
        pgd.merge(Guest).using(q_skip).on(Guest.guest_id).when_matched_delete(),
        pgd.select(Dormitory).columns(
            Dormitory.code,
            pgd.subquery(
                pgd.select(Room).columns(Room.room_id).for_update(skip_locked=True).limit(1)
            ).alias("r"),
        ),
        pgd.select(Booking).where(pgd.in_subquery(Booking.primary_guest_id, skip_id)),
    ):
        cov = inspect_coverage(skip_stmt)
        assert cov.is_probeable is True
        assert any("skip_locked" in n for n in cov.probe_notes)
        if cov.probe_sql is not None:
            assert "SKIP LOCKED" not in cov.probe_sql

    cases = [
        (
            pgd.union_all(pgd.select(Guest).where(rand > 0.5), pgd.select(Guest)),
            "volatile_function:random",
        ),
        (
            pgd.update(Guest)
            .set(peanut_points=1)
            .where(Guest.guest_id == 1)
            .returning(pgd.case((rand > 0.5, 1), else_=0).alias("r")),
            "volatile_function:random",
        ),
        (pgd.select(Guest).order_by(rand.asc()), "volatile_function:random"),
        (
            pgd.select(Guest).columns(Guest.country).group_by(Guest.country, rand),
            "volatile_function:random",
        ),
        (
            pgd.select(Guest).columns(Guest.country).group_by(Guest.country).having(rand > 0.5),
            "volatile_function:random",
        ),
        (pgd.select(Guest).distinct(rand), "volatile_function:random"),
        (
            pgd.select(Guest).columns(pgd.func("count", pgd.lit(1)).filter(rand > 0.5)),
            "volatile_function:random",
        ),
        (
            pgd.with_(
                w := pgd.cte(
                    "w", pgd.delete(Task).where(Task.task_id == 1).returning(Task.task_id)
                ),
                query=pgd.update(Guest)
                .set(peanut_points=1)
                .from_(w)
                .where(Guest.guest_id == w.col("task_id", int)),
            ),
            "writable_cte: main query depends on w",
        ),
    ]
    for stmt, expected in cases:
        cov = inspect_coverage(stmt)
        assert (cov.is_probeable, cov.unprobeable_reason, cov.unprobeable_ack_reason) == (
            False,
            expected,
            None,
        )
