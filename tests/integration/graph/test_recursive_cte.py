from typing import Any

import pytest

import pgdorm as pg
from tests.test_support.dorm import Region
from tests.test_support.factories import DormSeededEnv


async def test_recursive_cte_search_depth_and_cycle_guard(dorm_seeded: DormSeededEnv) -> None:
    bad_dml: Any = pg.delete(Region).where(Region.region_id == 1)
    with pytest.raises(pg.QueryBuildError, match="must include a non-empty"):
        pg.cte("bad", bad_dml)

    region_tree = pg.recursive_cte(
        "region_tree",
        base=pg.select(Region)
        .columns(Region.region_id, Region.name, Region.parent_region_id)
        .where(Region.parent_region_id.is_null()),
        step=lambda self_ref: (
            pg.select(Region)
            .columns(Region.region_id, Region.name, Region.parent_region_id)
            .join_cte(self_ref, Region.parent_region_id, self_ref[Region.region_id])
        ),
        columns=("region_id", "name", "parent_region_id"),
        search=pg.SearchClause(
            order=pg.enums.SearchOrder.DEPTH, by=(Region.region_id,), set_col="order_col"
        ),
        cycle=pg.CycleClause(columns=(Region.region_id,), set_col="is_cycle", using_col="path"),
    )
    q = pg.with_(
        region_tree,
        query=(
            pg.select(region_tree)
            .columns(region_tree[Region.name], region_tree.cycle_flag)
            .order_by(region_tree.search_col.asc())
        ),
    ).tag("graph.region_tree_recursive")
    assert await dorm_seeded.pool.all(q) == [
        ("Europe", False),
        ("Iberia", False),
        ("Portugal", False),
        ("Spain", False),
    ]
