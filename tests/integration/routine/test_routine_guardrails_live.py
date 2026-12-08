"""SQL-standard @pg.function compilation, volatility, and overload invariants."""

from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.enums import Volatility
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = pytest.mark.integration


@pytest.mark.xfail(
    strict=True,
    reason=(
        "@pg.function returning pg.scalar(pg.select(...).where(col != literal)) emits '$1' "
        "and drops bound parameters, so PostgreSQL silently binds '$1' to arg 1 instead"
    ),
)
async def test_sql_function_atomic_select_preserves_literal_predicates(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="EU", name="Europe"))
    await pg_db.insert(Region(code="NA", name="North America"))
    await pg_db.insert(Region(code="AP", name="Asia Pacific"))

    @pg.function(schema="core", volatility=Volatility.STABLE)
    def count_non_eu_regions(label: pg.Arg[str]) -> int:
        _ = label
        return pg.scalar(  # ty: ignore[invalid-explicit-return]
            pg.select(Region)
            .columns(pg.func("count", Region.region_id).alias("n"))
            .where(Region.code != "EU")
        )

    for ddl in count_non_eu_regions.to_ddl():
        await pg_db._rust.execute_ddl(ddl)

    with_other_arg = await pg_db.one(
        pg.select_expr(count_non_eu_regions(pg.lit("OTHER")).alias("n"))
    )
    with_eu_arg = await pg_db.one(pg.select_expr(count_non_eu_regions(pg.lit("EU")).alias("n")))
    assert with_other_arg == (2,)
    assert with_eu_arg == (2,)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "check_volatility_guardrail does not flag PG 18 uuidv7(), letting an IMMUTABLE "
        "wrapper constant-fold to duplicate UUIDs across calls"
    ),
)
async def test_immutable_function_guardrail_rejects_uuidv7(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)

    async def _define_and_deploy() -> None:
        @pg.function(schema="core", volatility=Volatility.IMMUTABLE)
        def invalid_immutable_uuid() -> UUID:
            return pg.func("uuidv7")  # ty: ignore[invalid-explicit-return]

        for ddl in invalid_immutable_uuid.to_ddl():
            await pg_db._rust.execute_ddl(ddl)

    with pytest.raises(pg.SchemaLintError, match="uuidv7"):
        await _define_and_deploy()


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SqlFunction._match_variant matches overloads by arity only, inferring int8 "
        "return type for a (str) -> str overload and failing string comparisons with TypeError"
    ),
)
async def test_overloaded_function_resolves_return_type_by_arg_type(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)

    @pg.function(schema="core", volatility=Volatility.IMMUTABLE)
    def format_value(x: pg.Arg[int]) -> int:
        return x + 1  # ty: ignore[invalid-explicit-return]

    @format_value.overload()
    def format_value_str(x: pg.Arg[str]) -> str:
        return pg.func("upper", x)  # ty: ignore[invalid-explicit-return]

    for ddl in format_value.to_ddl():
        await pg_db._rust.execute_ddl(ddl)

    row = await pg_db.one(pg.select_expr((format_value(pg.lit("abc")) == "ABC").alias("ok")))
    assert row == (True,)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "@pg.function passes unresolved 'custom:<type>' strings directly to DDL, "
        "emitting invalid 'RETURNS CUSTOM:TEXT' syntax rejected by PG with 42601"
    ),
)
async def test_function_with_custom_type_annotation_emits_valid_pg_type(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    type CustomText = Annotated[str, pg.CustomType(pg_type="text")]

    @pg.function(schema="core", volatility=Volatility.IMMUTABLE)
    def echo_custom(val: pg.Arg[CustomText]) -> CustomText:
        return val  # ty: ignore[invalid-explicit-return]

    for ddl in echo_custom.to_ddl():
        await pg_db._rust.execute_ddl(ddl)

    row = await pg_db.one(pg.select_expr(echo_custom(pg.lit("hello")).alias("v")))
    assert row == ("hello",)
