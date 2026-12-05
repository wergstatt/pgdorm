"""Live PG 18 integration tests for `@pg.function`, `pg.scalar`, and `pgm.legacy_routines`."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from tests.test_support.dorm import Guest, Rate, immutable_unaccent, nightly_price


@pytest.mark.integration
async def test_sql_standard_functions_live_pg(dorm_db: pg.Pool) -> None:
    async with dorm_db.transaction() as tx:
        for ddl in immutable_unaccent.to_ddl():
            await tx._rust.execute_ddl(ddl)
        for ddl in nightly_price.to_ddl():
            await tx._rust.execute_ddl(ddl)

        row = await tx.one(pg.select_expr(immutable_unaccent(pg.lit("Éléphant")).alias("clean")))
        assert row[0] == "Elephant"

        price_row = await tx.one(
            pg.select_expr(nightly_price(pg.lit(1), pg.lit(date(2026, 7, 15))).alias("p"))
        )
        assert price_row[0] is None or isinstance(price_row[0], Decimal)


@pytest.mark.integration
async def test_legacy_routines_apply_live_pg(dorm_db: pg.Pool, tmp_path: Path) -> None:
    sql_file = tmp_path / "legacy_double.sql"
    sql_file.write_text(
        "CREATE OR REPLACE FUNCTION public.legacy_double(v int8) RETURNS int8 "
        "LANGUAGE plpgsql AS $$ BEGIN RETURN v * 2; END; $$;",
        encoding="utf-8",
    )
    loaded = pgm.legacy_routines(
        sql_file,
        depends_on=(Rate, Guest),
        check=pg.enums.RoutineCheck.PLPGSQL_CHECK,
    )
    diagnostics = await loaded.apply_and_verify(
        dorm_db,
        changed_tables=[Rate],
        routine_signatures=["public.legacy_double(int8)"],
    )
    assert diagnostics == []

    row = await dorm_db.one(
        pg.select_expr(pg.func("public.legacy_double", pg.lit(21), returns=int).alias("val"))
    )
    assert row[0] == 42
