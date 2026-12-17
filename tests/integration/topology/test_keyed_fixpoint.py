"""Live PostgreSQL & PgBouncer tests for `tx.iterate_keyed()` (`USING KEY` fixpoint)."""

from typing import cast

import pytest

import pgdorm as pg
import pgdorm.typing as pgt
from pgdorm.testing import TestDB
from schema.core import Region, StageRegionDepth


async def test_iterate_keyed_region_depth_reuse_pre_staged_and_guards(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    eu = await pg_db.one(
        pg.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    iber = await pg_db.one(
        pg.insert(Region)
        .values(Region(code="IBER", name="Iberia", parent_region_id=eu.region_id))
        .returning(Region)
    )
    pt = await pg_db.one(
        pg.insert(Region)
        .values(Region(code="PT", name="Portugal", parent_region_id=iber.region_id))
        .returning(Region)
    )
    lisbon = await pg_db.one(
        pg.insert(Region)
        .values(Region(code="PT-LIS", name="Lisbon", parent_region_id=pt.region_id))
        .returning(Region)
    )

    def make_step(state: type[StageRegionDepth]) -> pgt.InsertFromSelect[StageRegionDepth]:
        return (
            pg.insert(state)
            .from_select(
                pg.select(state)
                .join(Region, on=Region.parent_region_id == state.region_id)
                .columns(Region.region_id, state.depth + pg.lit(1))
            )
            .on_conflict_do_update(
                state.region_id,
                depth=pg.excluded(state.depth),
                where=pg.excluded(state.depth) < state.depth,
            )
        )

    async with pg_db.transaction() as tx:
        # 1. Seed root + relax down the region tree via ON CONFLICT DO UPDATE ... WHERE
        res = await tx.iterate_keyed(
            StageRegionDepth,
            seed=(
                pg.select(Region)
                .where(Region.parent_region_id.is_null())
                .columns(Region.region_id, pg.lit(0))
            ),
            step=make_step,
        )
        assert res.table is StageRegionDepth
        assert res.row_count == 4
        assert res.rounds == 4
        assert res.total_updates == 3

        depths = dict(
            await tx.all(
                pg.select(StageRegionDepth)
                .join(Region, on=Region.region_id == StageRegionDepth.region_id)
                .columns(Region.code, StageRegionDepth.depth)
            )
        )
        assert depths == {"EU": 0, "IBER": 1, "PT": 2, "PT-LIS": 3}

        # 2. Re-run with a new seed in the SAME tx (exercises automatic reset_existing=True!)
        #    Start from IBER with depth=10, then also seed PT with depth=0 -> PT=0, PT-LIS=1
        res2 = await tx.iterate_keyed(
            StageRegionDepth,
            seed=(
                pg.select(Region)
                .where(Region.region_id == iber.region_id)
                .columns(Region.region_id, pg.lit(10))
            ),
            step=make_step,
        )
        assert res2.row_count == 3
        depths2 = dict(
            await tx.all(
                pg.select(StageRegionDepth)
                .join(Region, on=Region.region_id == StageRegionDepth.region_id)
                .columns(Region.code, StageRegionDepth.depth)
            )
        )
        assert depths2 == {"IBER": 10, "PT": 11, "PT-LIS": 12}

        # 3. Continue with seed=None after injecting a shorter path into the existing state table
        #    (exercises ON CONFLICT DO UPDATE improving existing rows: PT 11->0, PT-LIS 12->1)
        await tx.execute(
            pg.update(StageRegionDepth)
            .set(depth=pg.lit(0))
            .where(StageRegionDepth.region_id == pt.region_id)
        )
        res3 = await tx.iterate_keyed(StageRegionDepth, seed=None, step=make_step)
        assert res3.total_updates == 1
        assert (
            await tx.scalar(
                pg.select(StageRegionDepth)
                .columns(StageRegionDepth.depth)
                .where(StageRegionDepth.region_id == lisbon.region_id)
            )
            == 1
        )

        # 4. max_rounds guards
        with pytest.raises(pg.QueryBuildError, match="positive int"):
            await tx.iterate_keyed(StageRegionDepth, seed=None, step=make_step, max_rounds=0)
        with pytest.raises(pg.QueryBuildError, match="positive int"):
            await tx.iterate_keyed(
                StageRegionDepth, seed=None, step=make_step, max_rounds=cast(int, True)
            )
        with pytest.raises(pg.QueryBuildError, match="did not converge"):
            await tx.iterate_keyed(
                StageRegionDepth,
                seed=(
                    pg.select(Region)
                    .where(Region.parent_region_id.is_null())
                    .columns(Region.region_id, pg.lit(0))
                ),
                step=make_step,
                max_rounds=1,
            )
