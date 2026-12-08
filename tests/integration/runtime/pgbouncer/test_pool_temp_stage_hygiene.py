import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.integration.runtime.pgbouncer.schema import StageDeleteRows

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18"), pytest.mark.pool_mode("direct")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Rolling back a savepoint that staged an OnCommit.DELETE_ROWS temp table leaves stale "
        "temp-init state on the pooled connection, causing subsequent transactions to fail "
        "with 42P01"
    ),
)
async def test_savepoint_rollback_does_not_poison_pooled_temp_table_cache(
    dorm_db: TestDB,
) -> None:
    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1, pool_mode=pg.enums.PoolMode.DIRECT)
    try:
        async with pool.transaction() as tx1:

            async def _stage_and_abort() -> None:
                async with tx1.savepoint():
                    await tx1.stage(
                        StageDeleteRows,
                        [StageDeleteRows(email="rolled-back@dorm.test")],
                        analyze=False,
                    )
                    raise RuntimeError("abort_savepoint")

            with pytest.raises(RuntimeError, match="abort_savepoint"):
                await _stage_and_abort()

        async with pool.transaction() as tx2:
            await tx2.stage(
                StageDeleteRows,
                [StageDeleteRows(email="subsequent@dorm.test")],
                analyze=False,
            )
            staged = await tx2.all(pg.select(StageDeleteRows))
            assert [r.email for r in staged] == ["subsequent@dorm.test"]
    finally:
        await pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.drop_all on an OnCommit.DELETE_ROWS temp table does not invalidate the pooled "
        "connection's temp-init cache, causing subsequent tx.stage calls to fail with 42P01"
    ),
)
async def test_drop_all_temp_table_clears_pooled_temp_table_cache(
    dorm_db: TestDB,
) -> None:
    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1, pool_mode=pg.enums.PoolMode.DIRECT)
    try:
        async with pool.transaction() as tx1:
            await tx1.stage(
                StageDeleteRows,
                [StageDeleteRows(email="first@dorm.test")],
                analyze=False,
            )

        await pool.drop_all(StageDeleteRows)

        async with pool.transaction() as tx2:
            await tx2.stage(
                StageDeleteRows,
                [StageDeleteRows(email="second@dorm.test")],
                analyze=False,
            )
            staged = await tx2.all(pg.select(StageDeleteRows))
            assert [r.email for r in staged] == ["second@dorm.test"]
    finally:
        await pool.close()
