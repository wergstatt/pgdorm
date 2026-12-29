"""Integration tests for prepared-statement column & row-factory cache invalidation."""

from dataclasses import fields
from datetime import timedelta
from decimal import Decimal

import psycopg

import pgdorm as pgd
from pgdorm.query import CompiledQuery
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import Region


def test_prepared_bind_preserves_compiled_query_metadata() -> None:
    """Binding a PreparedQuery must preserve every CompiledQuery metadata field."""
    prep = pgd.prepare(
        pgd.select(Region)
        .where(Region.region_id == pgd.param("rid", int))
        .tag("region_lookup")
        .timeout(timedelta(milliseconds=500))
    )
    compiled = pgd.compile(prep.bind(rid=7))
    assert compiled.params == (7,)
    assert compiled.is_template is False
    assert compiled.op_tag == "region_lookup"
    assert compiled.timeout_ms == 500
    assert compiled.param_names == ("rid",)
    assert len(fields(CompiledQuery)) == 21


async def test_prepared_col_cache_invalidates_after_alter_table(
    pg_db: TestDB,
) -> None:
    """ALTER TABLE between two calls drops stale column metadata and re-extracts cleanly."""
    prep_region = pgd.prepare(pgd.select(Region).where(Region.region_id == pgd.param("rid", int)))
    pool = await pgd.Pool.connect(pg_db.dsn, max_size=1)
    try:
        await pool.create_schema("core")
        await pool.create_all(Region)
        inserted = await pool.one(
            pgd.insert(Region).values(Region(code="EU", name="Europe")).returning(Region)
        )
        # Warm prepared statement & column cache on the single connection.
        for _ in range(3):
            got = await pool.one(prep_region.bind(rid=inserted.region_id))
            assert got.code == "EU"
            assert got.name == "Europe"

        # Mutate the table out-of-band (adds a new column + alters width), forcing plan reload.
        with psycopg.connect(pg_db.dsn, autocommit=True) as raw:
            raw.execute("ALTER TABLE core.region ADD COLUMN extra_note TEXT NOT NULL DEFAULT 'ok'")

        # Prepared statement still executes cleanly after DDL invalidation.
        got_after = await pool.one(prep_region.bind(rid=inserted.region_id))
        assert got_after.code == "EU"
        assert got_after.name == "Europe"
    finally:
        await pool.close()


async def test_prepared_col_cache_isolated_across_search_path_pools(
    pg_info: PgContainerInfo,
) -> None:
    """Two pools with distinct search_path never cross-contaminate cached result columns."""
    pg_dsn = pg_info.dsn
    schema_a = "prep_sp_a"
    schema_b = "prep_sp_b"

    with psycopg.connect(pg_dsn, autocommit=True) as raw:
        raw.execute('DROP SCHEMA IF EXISTS "prep_sp_a" CASCADE')
        raw.execute('DROP SCHEMA IF EXISTS "prep_sp_b" CASCADE')
        raw.execute('CREATE SCHEMA "prep_sp_a"')
        raw.execute('CREATE SCHEMA "prep_sp_b"')
        raw.execute(
            'CREATE FUNCTION "prep_sp_a".tenant_probe() RETURNS INT LANGUAGE SQL AS $$ SELECT 7 $$'
        )
        raw.execute(
            'CREATE FUNCTION "prep_sp_b".tenant_probe() RETURNS NUMERIC(10, 2) '
            "LANGUAGE SQL AS $$ SELECT 12.34::numeric(10, 2) $$"
        )

    prep_probe_int = pgd.prepare(pgd.select_expr(pgd.func("tenant_probe", returns=int)))
    prep_probe_dec = pgd.prepare(pgd.select_expr(pgd.func("tenant_probe", returns=Decimal)))
    assert prep_probe_int.sql == prep_probe_dec.sql

    pool_a = await pgd.Pool.connect(pg_dsn, max_size=1, search_path=schema_a)
    pool_b = await pgd.Pool.connect(pg_dsn, max_size=1, search_path=schema_b)
    try:
        for _ in range(3):
            assert await pool_a.scalar(prep_probe_int.bind()) == 7
            assert await pool_b.scalar(prep_probe_dec.bind()) == Decimal("12.34")
    finally:
        await pool_a.drop_schema(schema_a, cascade=True)
        await pool_b.drop_schema(schema_b, cascade=True)
        await pool_a.close()
        await pool_b.close()


async def test_prepared_col_cache_handles_late_created_extension_type(
    pg_info: PgContainerInfo,
) -> None:
    """Creating an extension type after pool start invalidates cached columns cleanly."""
    pg_dsn = pg_info.dsn
    schema = "prep_late_ext"
    prep_ping = pgd.prepare(pgd.select_expr(pgd.param("val", str)))

    with psycopg.connect(pg_dsn, autocommit=True) as raw:
        raw.execute('DROP SCHEMA IF EXISTS "prep_late_ext" CASCADE')
        raw.execute('CREATE SCHEMA "prep_late_ext"')

    pool = await pgd.Pool.connect(pg_dsn, max_size=1, search_path=schema)
    try:
        for _ in range(3):
            assert await pool.scalar(prep_ping.bind(val="before")) == "before"

        # Install citext extension after the pool is warm, then run prepared queries using it.
        with psycopg.connect(pg_dsn, autocommit=True) as raw:
            raw.execute("CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA prep_late_ext")

        prep_ext = pgd.prepare(
            pgd.select_expr(
                pgd.cast(pgd.param("email", str), "prep_late_ext.citext", returns=str)
                == pgd.cast(pgd.lit("ada@example.com"), "prep_late_ext.citext", returns=str)
            )
        )
        for _ in range(3):
            assert await pool.scalar(prep_ext.bind(email="Ada@Example.COM")) is True
        assert await pool.scalar(prep_ping.bind(val="after")) == "after"
    finally:
        await pool.drop_schema(schema, cascade=True)
        await pool.close()
