"""Live PostgreSQL & PgBouncer tests for `tx.iterate_keyed()` (`USING KEY` fixpoint)."""

from typing import cast

import pytest

import pgdorm as pgd
import pgdorm.typing as pgt
from pgdorm.testing import TestDB
from schema.core import Region, StageRegionDepth


async def test_iterate_keyed_region_depth_reuse_pre_staged_and_guards(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    eu = await pg_db.one(
        pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
    )
    iber = await pg_db.one(
        pgd.insert(Region)
        .values(Region(code="IBER", name="Iberia", parent_region_id=eu.region_id))
        .returning(Region)
    )
    pt = await pg_db.one(
        pgd.insert(Region)
        .values(Region(code="PT", name="Portugal", parent_region_id=iber.region_id))
        .returning(Region)
    )
    lisbon = await pg_db.one(
        pgd.insert(Region)
        .values(Region(code="PT-LIS", name="Lisbon", parent_region_id=pt.region_id))
        .returning(Region)
    )

    def make_step(state: type[StageRegionDepth]) -> pgt.InsertFromSelect[StageRegionDepth]:
        return (
            pgd.insert(state)
            .from_select(
                pgd.select(state)
                .join(Region, on=Region.parent_region_id == state.region_id)
                .columns(Region.region_id, (state.depth + pgd.lit(1)).alias("depth"))
            )
            .on_conflict_do_update(
                state.region_id,
                depth=pgd.excluded(state.depth),
                where=pgd.excluded(state.depth) < state.depth,
            )
        )

    async with pg_db.transaction() as tx:
        # 1. Seed root + relax down the region tree via ON CONFLICT DO UPDATE ... WHERE
        res = await tx.iterate_keyed(
            StageRegionDepth,
            seed=(
                pgd.select(Region)
                .where(Region.parent_region_id.is_null())
                .columns(Region.region_id, pgd.lit(0).alias("depth"))
            ),
            step=make_step,
        )
        assert res.table is StageRegionDepth
        assert res.row_count == 4
        assert res.rounds == 4
        assert res.total_updates == 3

        depths = dict(
            await tx.all(
                pgd.select(StageRegionDepth)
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
                pgd.select(Region)
                .where(Region.region_id == iber.region_id)
                .columns(Region.region_id, pgd.lit(10).alias("depth"))
            ),
            step=make_step,
        )
        assert res2.row_count == 3
        depths2 = dict(
            await tx.all(
                pgd.select(StageRegionDepth)
                .join(Region, on=Region.region_id == StageRegionDepth.region_id)
                .columns(Region.code, StageRegionDepth.depth)
            )
        )
        assert depths2 == {"IBER": 10, "PT": 11, "PT-LIS": 12}

        # 3. Continue with seed=None after injecting a shorter path into the existing state table
        #    (exercises ON CONFLICT DO UPDATE improving existing rows: PT 11->0, PT-LIS 12->1)
        await tx.execute(
            pgd.update(StageRegionDepth)
            .set(depth=pgd.lit(0))
            .where(StageRegionDepth.region_id == pt.region_id)
        )
        res3 = await tx.iterate_keyed(StageRegionDepth, seed=None, step=make_step)
        assert res3.total_updates == 1
        assert (
            await tx.scalar(
                pgd.select(StageRegionDepth)
                .columns(StageRegionDepth.depth)
                .where(StageRegionDepth.region_id == lisbon.region_id)
            )
            == 1
        )

        # 4. Empty-seed reset (dml_match:matched) followed by re-seed on empty table
        #    (exercises dml_match:zero_rows on plan.reset_stmt for 100% SQL branch cov)
        res_empty = await tx.iterate_keyed(
            StageRegionDepth,
            seed=(
                pgd.select(Region)
                .where(Region.region_id == -1)
                .columns(Region.region_id, pgd.lit(0).alias("depth"))
            ),
            step=make_step,
        )
        assert res_empty.row_count == 0
        assert res_empty.rounds == 1
        assert res_empty.total_updates == 0

        res_reseed = await tx.iterate_keyed(
            StageRegionDepth,
            seed=(
                pgd.select(Region)
                .where(Region.parent_region_id.is_null())
                .columns(Region.region_id, pgd.lit(0).alias("depth"))
            ),
            step=make_step,
        )
        assert res_reseed.row_count == 4
        assert res_reseed.rounds == 4
        assert res_reseed.total_updates == 3

        # 5. max_rounds & non-Table guards
        with pytest.raises(pgd.errors.QueryBuildError, match=r"concrete pg\.Table"):
            await tx.iterate_keyed(cast(type[StageRegionDepth], object), seed=None, step=make_step)
        with pytest.raises(pgd.errors.QueryBuildError, match="positive int"):
            await tx.iterate_keyed(StageRegionDepth, seed=None, step=make_step, max_rounds=0)
        with pytest.raises(pgd.errors.QueryBuildError, match="positive int"):
            await tx.iterate_keyed(
                StageRegionDepth, seed=None, step=make_step, max_rounds=cast(int, True)
            )
        with pytest.raises(pgd.errors.QueryBuildError, match="did not converge"):
            await tx.iterate_keyed(
                StageRegionDepth,
                seed=(
                    pgd.select(Region)
                    .where(Region.parent_region_id.is_null())
                    .columns(Region.region_id, pgd.lit(0).alias("depth"))
                ),
                step=make_step,
                max_rounds=1,
            )

    # 6. Fresh transaction with pre-staged state table and seed=None (create_ddl=True, seed=None)
    async with pg_db.transaction() as tx:
        await tx.stage(StageRegionDepth, [StageRegionDepth(region_id=eu.region_id, depth=0)])
        res_prestaged = await tx.iterate_keyed(StageRegionDepth, seed=None, step=make_step)
        assert res_prestaged.row_count == 4
        assert res_prestaged.rounds == 4
        assert res_prestaged.total_updates == 3
