import json
import uuid

import pytest

import pgdorm as pg
from pgdorm.migrate import (
    AlterColumnType,
    CreateIndex,
    CreateOrReplaceFunction,
    DropIndex,
    IndexSnapshot,
    apply_ddl,
)
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.stream() and Pool.explain() omit transaction-local search_path under "
        "PoolMode.TRANSACTION, executing against 'public' instead of the configured schema"
    ),
)
async def test_transaction_pool_mode_stream_and_explain_enforce_search_path(
    dorm_db: TestDB,
) -> None:
    schema_name = f"tenant_sp_{uuid.uuid4().hex[:8]}"
    await dorm_db.create_schema(schema_name, if_not_exists=True)
    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        search_path=schema_name,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    try:
        assert await pool.one(pg.select_expr(pg.func("current_schema"))) == (schema_name,)

        streamed = [batch async for batch in pool.stream(pg.select_expr(pg.func("current_schema")))]
        assert streamed == [[(schema_name,)]]

        plan = await pool.explain(
            pg.select_expr(pg.func("current_schema")).where(
                pg.func("current_schema") == pg.lit(schema_name)
            ),
            analyze=True,
        )
        plan_json = json.loads(plan.raw_json)
        assert plan_json[0]["Plan"]["Actual Rows"] == 1
    finally:
        await pool.close()
        await dorm_db.drop_schema(schema_name, if_exists=True, cascade=True)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.pipeline() under PoolMode.TRANSACTION with search_path fails with 0A000 after "
        "ALTER COLUMN TYPE instead of evicting the stale prepared plan and retrying"
    ),
)
async def test_transaction_pool_mode_pipeline_recovers_from_stale_plan_0a000(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="SP-1", name="Original"))

    pool = await pg.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path="core",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    try:
        query = pg.select(Region).where(Region.code == "SP-1")
        async with pool.pipeline() as pipe:
            warm = pipe.add(query)
        assert warm.one().name == "Original"

        await apply_ddl(
            pg_db,
            AlterColumnType(table="region", column="name", new_type="varchar(120)"),
            schema="core",
        )

        async with pool.pipeline() as pipe:
            after_alter = pipe.add(query)
        assert after_alter.one().name == "Original"
    finally:
        await pool.close()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "CONCURRENTLY DDL executed via Pool._execute_ddl under PoolMode.TRANSACTION omits "
        "search_path, failing with 42883 when referencing schema-local functions"
    ),
)
async def test_transaction_pool_mode_concurrent_ddl_preserves_search_path(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    fn_schema = f"tenant_fn_{uuid.uuid4().hex[:8]}"
    idx_name = f"idx_region_norm_{uuid.uuid4().hex[:8]}"
    await pg_db.create_schema(fn_schema, if_not_exists=True)
    try:
        await apply_ddl(
            pg_db,
            CreateOrReplaceFunction(
                schema=fn_schema,
                name="norm_code",
                definition=(
                    f"CREATE OR REPLACE FUNCTION {fn_schema}.norm_code(val text) "
                    "RETURNS text LANGUAGE sql IMMUTABLE AS $$ SELECT lower(val) $$"
                ),
            ),
            schema=fn_schema,
        )

        pool = await pg.Pool.connect(
            pg_db.dsn,
            max_size=1,
            search_path=fn_schema,
            pool_mode=pg.enums.PoolMode.TRANSACTION,
        )
        try:
            idx = IndexSnapshot(name=idx_name, columns=(), exprs=("norm_code(code)",))
            await apply_ddl(
                pool,
                CreateIndex(table="region", index=idx),
                schema="core",
                online=True,
            )
        finally:
            await pool.close()
    finally:
        await apply_ddl(pg_db, DropIndex(table="region", name=idx_name), schema="core")
        await pg_db.drop_schema(fn_schema, if_exists=True, cascade=True)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.create_database under PoolMode.TRANSACTION with search_path wraps CREATE DATABASE "
        "in BEGIN ... COMMIT, failing with 25001 cannot run inside a transaction block"
    ),
)
async def test_transaction_pool_mode_create_database_avoids_transaction_block(
    dorm_db: TestDB,
) -> None:
    db_name = f"tx_mode_db_{uuid.uuid4().hex[:8]}"
    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        search_path="core",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
    )
    try:
        await pool.create_database(db_name)
    finally:
        await pool.close()
        await dorm_db.drop_database(db_name, if_exists=True, force=True)


@pytest.mark.pool_mode("direct")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pool.connect(search_path=...) in PoolMode.DIRECT does not escape spaces in startup "
        "options, causing PostgreSQL to reject the connection with 22023"
    ),
)
async def test_direct_pool_search_path_with_spaces_connects_cleanly(
    dorm_db: TestDB,
) -> None:
    schema_name = f"my schema {uuid.uuid4().hex[:6]}"
    await dorm_db.create_schema(schema_name, if_not_exists=True)
    try:
        pool = await pg.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            search_path=schema_name,
            pool_mode=pg.enums.PoolMode.DIRECT,
        )
        try:
            assert await pool.one(pg.select_expr(pg.func("current_schema"))) == (schema_name,)
        finally:
            await pool.close()
    finally:
        await dorm_db.drop_schema(schema_name, if_exists=True, cascade=True)


async def test_transaction_pool_mode_create_all_allows_permanent_tables(pg_db: TestDB) -> None:
    pool = await pg.Pool.connect(
        pg_db.dsn,
        max_size=1,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=False,
    )
    try:
        ddls = await pool.create_all(Region)
        assert any("region" in d for d in ddls)
        inserted = await pool.insert(Region(code="TX-REG", name="TxPoolRegion"))
        assert inserted.code == "TX-REG"
    finally:
        await pool.close()
