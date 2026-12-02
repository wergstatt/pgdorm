import uuid

import pytest

import pgdorm as pg
from pgdorm.migrate import CreateSchema, DropSchema, apply_ddl
from pgdorm.testing import PgContainerInfo, TestDB

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class W3Alpha(pg.Table):
    w3_alpha_id: pg.Col[int] = pg.pk(default=pg.identity())
    code: pg.Col[str] = pg.col(unique=True)


class W3Beta(pg.Table):
    w3_beta_id: pg.Col[int] = pg.pk(default=pg.identity())
    name: pg.Col[str]


async def test_multi_schema_search_path_direct_and_transaction(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    pg_dsn = pg_info.dsn
    s1 = f"t_{uuid.uuid4().hex[:10]}_s1"
    s2 = f"t_{uuid.uuid4().hex[:10]}_s2"
    await apply_ddl(pg_db, CreateSchema(schema=s1), CreateSchema(schema=s2), schema=s1)
    try:
        p1 = await pg.Pool.connect(pg_dsn, search_path=s1)
        p2 = await pg.Pool.connect(pg_dsn, search_path=s2)
        try:
            await p1.create_all(W3Alpha)
            await p2.create_all(W3Beta)
            await p1.one(
                pg.insert(W3Alpha).values(W3Alpha(code="a1")).returning(W3Alpha.w3_alpha_id)
            )
            await p2.one(pg.insert(W3Beta).values(W3Beta(name="b1")).returning(W3Beta.w3_beta_id))
        finally:
            await p1.close()
            await p2.close()

        direct_pool = await pg.Pool.connect(pg_dsn, search_path=[s1, s2], pool_mode="direct")
        try:
            a_rows = await direct_pool.all(pg.select(W3Alpha))
            b_rows = await direct_pool.all(pg.select(W3Beta))
            assert [r.code for r in a_rows] == ["a1"]
            assert [r.name for r in b_rows] == ["b1"]
        finally:
            await direct_pool.close()

        tx_pool = await pg.Pool.connect(pg_dsn, search_path=[s1, s2], pool_mode="transaction")
        try:
            async with tx_pool.transaction() as tx:
                a_rows = await tx.all(pg.select(W3Alpha))
                b_rows = await tx.all(pg.select(W3Beta))
                assert [r.code for r in a_rows] == ["a1"]
                assert [r.name for r in b_rows] == ["b1"]
        finally:
            await tx_pool.close()
    finally:
        await apply_ddl(
            pg_db,
            DropSchema(schema=s1, if_exists=True, cascade=True),
            DropSchema(schema=s2, if_exists=True, cascade=True),
            schema=s1,
        )


async def test_postgres_error_structured_diagnostics(pg_db: TestDB) -> None:
    await pg_db.create_all(W3Alpha)
    await pg_db.one(pg.insert(W3Alpha).values(W3Alpha(code="dup")).returning(W3Alpha.w3_alpha_id))
    with pytest.raises(pg.UniqueViolationError) as exc_info:
        await pg_db.one(
            pg.insert(W3Alpha).values(W3Alpha(code="dup")).returning(W3Alpha.w3_alpha_id)
        )
    err = exc_info.value
    assert err.sqlstate == "23505"
    assert err.detail is not None
    assert "dup" in err.detail
    assert err.schema_name == pg_db.schema
    assert err.table_name == "w3_alpha"
    assert err.constraint_name is not None
    assert "code" in err.constraint_name
    assert err.hint is None
    assert err.column_name is None
