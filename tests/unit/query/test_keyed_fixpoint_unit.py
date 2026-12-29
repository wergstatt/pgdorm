"""Pure-Python unit tests for `pgdorm.query._keyed` (`USING KEY` fixpoint plans)."""

from typing import Any, cast

import pytest

import pgdorm as pgd
from pgdorm.enums import PoolMode
from pgdorm.query._internal import (
    build_keyed_fixpoint_plan,
    target_table_of,
    validate_keyed_state_table,
)
from schema._types import CoreTable
from schema.core import Region, StageRegionDepth, StageRegionDepthSession
from schema.desk import StageGuestFeed


def test_target_table_of_dml_returning_cte_and_select() -> None:
    ins = pgd.insert(StageRegionDepth).values(StageRegionDepth(region_id=1, depth=0))
    assert target_table_of(ins) is StageRegionDepth
    assert target_table_of(ins.returning(StageRegionDepth.region_id)) is StageRegionDepth

    upd_cte = pgd.cte("s", pgd.select(StageRegionDepth).columns(StageRegionDepth.region_id))
    wwq = pgd.with_(
        upd_cte,
        query=pgd.update(StageRegionDepth)
        .from_(upd_cte)
        .set(depth=StageRegionDepth.depth + pgd.lit(1))
        .where(StageRegionDepth.region_id == upd_cte[StageRegionDepth.region_id]),
    )
    assert target_table_of(wwq) is StageRegionDepth
    assert target_table_of(pgd.select(StageRegionDepth)) is None


@pytest.mark.parametrize(
    ("match", "tbl", "mode"),
    [
        (r"concrete pg\.Table", CoreTable, PoolMode.DIRECT),
        (r"concrete pg\.Table", cast(type[pgd.Table], object), PoolMode.DIRECT),
        (r"temp=OnCommit\.\*", Region, PoolMode.DIRECT),
        (r"OnCommit\.DROP", StageRegionDepthSession, PoolMode.TRANSACTION),
        (r"pg\.pk\(\)", StageGuestFeed, PoolMode.DIRECT),
    ],
)
def test_validate_keyed_state_table_guardrails(
    match: str, tbl: type[pgd.Table], mode: PoolMode
) -> None:
    with pytest.raises(pgd.errors.QueryBuildError, match=match):
        validate_keyed_state_table(tbl, mode)


def test_build_keyed_fixpoint_plan_variants_and_errors() -> None:
    seed_sel = (
        pgd.select(Region)
        .where(Region.parent_region_id.is_null())
        .columns(Region.region_id, pgd.lit(0).alias("depth"))
    )
    relax = (
        pgd.insert(StageRegionDepth)
        .from_select(
            pgd.select(StageRegionDepth)
            .join(Region, on=Region.parent_region_id == StageRegionDepth.region_id)
            .columns(Region.region_id, (StageRegionDepth.depth + pgd.lit(1)).alias("depth"))
        )
        .on_conflict_do_update(
            StageRegionDepth.region_id,
            depth=pgd.excluded(StageRegionDepth.depth),
            where=pgd.excluded(StageRegionDepth.depth) < StageRegionDepth.depth,
        )
    )

    # 1. Select seed auto-wrapped + callable single-statement step + reset_existing=True
    p1 = build_keyed_fixpoint_plan(
        StageRegionDepth,
        seed=seed_sel,
        step=lambda _tbl: relax,
        reset_existing=True,
    )
    assert p1.ddl
    assert p1.reset_stmt is not None
    assert p1.seed_stmt is not None
    assert target_table_of(p1.seed_stmt) is StageRegionDepth
    assert p1.tracked_indices == (0,)

    # 2. Explicit DML seed + multi-statement step mixing helper & state_table + create_ddl=False
    helper_reset = pgd.delete(StageGuestFeed).allow_full_table(reason="clear helper buffer")
    p2 = build_keyed_fixpoint_plan(
        StageRegionDepth,
        seed=pgd.insert(StageRegionDepth).values(StageRegionDepth(region_id=1, depth=0)),
        step=(helper_reset, relax),
        create_ddl=False,
    )
    assert p2.ddl == ()
    assert p2.reset_stmt is None
    assert p2.tracked_indices == (1,)

    # 3. seed=None + direct single-Executable step
    p3 = build_keyed_fixpoint_plan(StageRegionDepth, seed=None, step=relax)
    assert p3.seed_stmt is None
    assert p3.tracked_indices == (0,)

    # 4. Error paths
    wrong_seed = pgd.delete(StageGuestFeed).allow_full_table(reason="wrong target")
    wcte = pgd.cte(
        "w",
        pgd.insert(StageRegionDepth)
        .values(StageRegionDepth(region_id=1, depth=0))
        .returning(StageRegionDepth.region_id),
    )
    non_dml_main = pgd.with_(wcte, query=pgd.select(wcte))
    for match, kw in (
        ("seed statement must target StageRegionDepth", {"seed": wrong_seed, "step": relax}),
        ("seed statement must target StageRegionDepth", {"seed": non_dml_main, "step": relax}),
        ("seed must be a Select", {"seed": "bad-seed", "step": relax}),
        ("Executable or sequence", {"step": "not-a-step"}),
        ("at least one statement", {"step": ()}),
        ("must be Executable", {"step": ("not-exec",)}),
        ("at least one DML statement targeting", {"step": (helper_reset,)}),
    ):
        with pytest.raises(pgd.errors.QueryBuildError, match=match):
            build_keyed_fixpoint_plan(StageRegionDepth, **cast(dict[str, Any], kw))
