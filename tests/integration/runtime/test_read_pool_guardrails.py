import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ReadPool.nested_json executes outside BEGIN READ ONLY, allowing INSERT statements "
        "to commit rows permanently to PostgreSQL"
    ),
)
async def test_read_pool_nested_json_enforces_read_only_transaction(
    dorm_db: TestDB,
) -> None:
    ro = dorm_db.read_only()
    write_stmt = (
        pg.insert(Region)
        .values(Region(code="RO-WR", name="ReadPoolWrite"))
        .returning(Region.region_id, Region.code)
    )
    child_stmt = pg.select(Region).columns(Region.region_id, Region.code)

    with pytest.raises(pg.ReadOnlyTransactionError) as exc_info:
        await ro.nested_json(
            write_stmt,  # ty: ignore[invalid-argument-type]
            child_stmt,
            on=(Region.region_id, Region.region_id),
            alias="items",
        )
    assert exc_info.value.sqlstate == "25006"

    persisted = await dorm_db.one_or_none(pg.select(Region).where(Region.code == "RO-WR"))
    assert persisted is None


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ReadPool.explain(..., analyze=True) runs BEGIN without READ ONLY and accepts DML, "
        "executing INSERT plans and permanently advancing PostgreSQL sequences"
    ),
)
async def test_read_pool_explain_analyze_rejects_dml_mutations(
    dorm_db: TestDB,
) -> None:
    ro = dorm_db.read_only()
    before = await dorm_db.insert(Region(code="SEQ-A", name="Before"))

    with pytest.raises(pg.ReadOnlyTransactionError) as exc_info:
        await ro.explain(
            pg.insert(Region).values(Region(code="SEQ-RO", name="ExplainWrite")),
            analyze=True,
        )
    assert exc_info.value.sqlstate == "25006"

    after = await dorm_db.insert(Region(code="SEQ-B", name="After"))
    assert after.region_id == before.region_id + 1


@pytest.mark.xfail(
    strict=True,
    reason=(
        "ReadPool.stream() does not close its underlying read-only transaction when iteration "
        "raises a PostgresError, leaking the pool permit and exhausting the pool"
    ),
)
async def test_read_pool_stream_releases_connection_on_sql_error(
    dorm_db: TestDB,
) -> None:
    pool = await pg.Pool.connect(dorm_db.dsn, max_size=1, acquire_timeout=0.3)
    try:
        ro = pool.read_only()
        stream = ro.stream(pg.select_expr(pg.lit(1) / pg.lit(0)))
        try:
            with pytest.raises(pg.PostgresError) as err_info:
                async for _ in stream:
                    pass
            assert err_info.value.sqlstate == "22012"

            assert pool.stats().connections_in_use == 0
            assert await ro.one(pg.select_expr(pg.lit(1))) == (1,)
        finally:
            await stream.aclose()
    finally:
        await pool.close()
