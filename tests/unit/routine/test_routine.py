"""Unit tests for `pgdorm.routine`, `pg.scalar`, and `pgm.legacy_routines`."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.routine import Arg, FunctionVariant, SqlFunction, function
from tests.test_support.dorm import Guest, Rate, immutable_unaccent, nightly_price


@pytest.mark.unit
def test_dormitory_immutable_unaccent_ddl_and_call() -> None:
    ddls = immutable_unaccent.to_ddl()
    assert len(ddls) == 2
    assert "CREATE OR REPLACE FUNCTION" in ddls[0].sql
    assert "desk.immutable_unaccent(value TEXT)" in ddls[0].sql
    assert "LANGUAGE sql\nIMMUTABLE\nPARALLEL SAFE\nSTRICT\nRETURN public.unaccent(" in ddls[0].sql
    assert (
        ddls[1].sql == "COMMENT ON FUNCTION desk.immutable_unaccent(TEXT) "
        "IS 'unaccent dictionary is pinned to public.unaccent'"
    )

    drop_ddls = immutable_unaccent.to_drop_ddl(if_exists=True, cascade=True)
    assert len(drop_ddls) == 1
    assert drop_ddls[0].sql == "DROP FUNCTION IF EXISTS desk.immutable_unaccent(TEXT) CASCADE"

    expr = immutable_unaccent(Guest.last_name)
    assert "desk.immutable_unaccent" in expr._rust.to_ddl_sql()
    assert immutable_unaccent.qualified_name == "desk.immutable_unaccent"
    assert immutable_unaccent.volatility is pg.enums.Volatility.IMMUTABLE
    assert len(immutable_unaccent.variants) == 1
    assert isinstance(immutable_unaccent.variants[0], FunctionVariant)


@pytest.mark.unit
def test_dormitory_nightly_price_begin_atomic_ddl() -> None:
    ddls = nightly_price.to_ddl(or_replace=False)
    assert len(ddls) == 1
    sql = ddls[0].sql
    assert "CREATE FUNCTION desk.nightly_price(dorm_id INT8, stay_date DATE)" in sql
    assert "RETURNS NUMERIC\nLANGUAGE sql\nSTABLE\nPARALLEL SAFE\nBEGIN ATOMIC" in sql
    assert "FROM desk.rate" in sql
    assert "LIMIT 1;\nEND" in sql


@pytest.mark.unit
def test_function_overloads_and_comment_merge() -> None:
    @function(
        schema="desk",
        volatility=pg.enums.Volatility.IMMUTABLE,
        parallel=pg.enums.Parallel.RESTRICTED,
        comment="Normalize guest label",
        volatility_override="ASCII-only folding",
    )
    def norm_label(value: Arg[str]) -> str:
        return pg.func("lower", value, returns=str)  # ty: ignore[invalid-explicit-return]

    @norm_label.overload(
        volatility=pg.enums.Volatility.IMMUTABLE,
        parallel=pg.enums.Parallel.SAFE,
        strict=True,
    )
    def _(first: Arg[str], last: Arg[str]) -> str:
        return pg.func("lower", first.concat(" ").concat(last), returns=str)  # ty: ignore[invalid-explicit-return]

    assert isinstance(norm_label, SqlFunction)
    assert len(norm_label.variants) == 2
    ddls = norm_label.to_ddl()
    assert len(ddls) == 3  # 2 CREATE + 1 COMMENT
    assert "Normalize guest label (volatility override: ASCII-only folding)" in ddls[1].sql
    assert "PARALLEL RESTRICTED" in ddls[0].sql
    assert "PARALLEL SAFE\nSTRICT" in ddls[2].sql

    assert "desk.norm_label" in norm_label(Guest.first_name)._rust.to_ddl_sql()
    assert "desk.norm_label" in norm_label(Guest.first_name, Guest.last_name)._rust.to_ddl_sql()

    with pytest.raises(TypeError, match="expects \\[1, 2\\] arguments, got 3"):
        norm_label(Guest.first_name, Guest.last_name, "extra")

    with pytest.raises(pg.SchemaLintError, match="Duplicate overload signature"):

        @norm_label.overload()
        def _dup(x: Arg[str]) -> str:
            return x  # ty: ignore[invalid-explicit-return]


@pytest.mark.unit
def test_function_select_body_and_calling_other_function() -> None:
    @pg.function(schema="desk", volatility=pg.enums.Volatility.STABLE)
    def rate_lookup(dorm_id: pg.Arg[int]) -> Decimal | None:
        return (
            pg.select(Rate).columns(Rate.nightly_price).where(Rate.dormitory_id == dorm_id).limit(1)  # ty: ignore[invalid-explicit-return]
        )

    assert "BEGIN ATOMIC" in rate_lookup.to_ddl()[0].sql

    @pg.function(schema="desk", volatility=pg.enums.Volatility.STABLE)
    def wrapped_rate(dorm_id: pg.Arg[int], stay_date: pg.Arg[date]) -> Decimal | None:
        return nightly_price(dorm_id, stay_date)  # ty: ignore[invalid-explicit-return]

    assert "desk.nightly_price" in wrapped_rate.to_ddl()[0].sql

    @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
    def clean_upper(value: pg.Arg[str]) -> str:
        return pg.func("upper", value, returns=str)  # ty: ignore[invalid-explicit-return]

    @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
    def double_clean(value: pg.Arg[str]) -> str:
        return clean_upper(value)  # ty: ignore[invalid-explicit-return]

    assert "desk.clean_upper" in double_clean.to_ddl()[0].sql


@pytest.mark.unit
def test_volatility_guardrails_and_lint_errors() -> None:
    with pytest.raises(pg.SchemaLintError, match="non-empty schema name"):
        pg.function(schema="  ")

    with pytest.raises(pg.SchemaLintError, match="volatility_override must be a non-empty"):

        @pg.function(
            schema="desk",
            volatility=pg.enums.Volatility.IMMUTABLE,
            volatility_override="   ",
        )
        def _blank(v: pg.Arg[str]) -> str:
            return v  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.SchemaLintError, match="return type annotation"):

        @pg.function(schema="desk")
        def _no_ret(v: pg.Arg[str]):  # noqa: ANN202 — negative test for missing return annotation
            return v

    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with pg\.Arg"):

        @pg.function(schema="desk")
        def _no_param_ann(v) -> str:  # noqa: ANN001 — negative test for missing param annotation
            return pg.lit("x")  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.SchemaLintError, match=r"must be annotated with pg\.Arg"):

        @pg.function(schema="desk")
        def _wrong_param_ann(v: str) -> str:
            return pg.lit("x")  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.SchemaLintError, match=r"body must return a pg\.Expr"):

        @pg.function(schema="desk")
        def _bad_body(v: pg.Arg[str]) -> str:
            return "raw string"

    with pytest.raises(pg.SchemaLintError, match="reads a table"):

        @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
        def _imm_table(dorm_id: pg.Arg[int]) -> Decimal | None:
            return pg.scalar(  # ty: ignore[invalid-explicit-return]
                pg.select(Rate).columns(Rate.nightly_price).where(Rate.dormitory_id == dorm_id)
            )

    with pytest.raises(pg.SchemaLintError, match="calls non-immutable function"):

        @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
        def _imm_calls_stable(dorm_id: pg.Arg[int], stay_date: pg.Arg[date]) -> Decimal | None:
            return nightly_price(dorm_id, stay_date)  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.SchemaLintError, match="invokes non-immutable SQL function"):

        @pg.function(schema="desk", volatility=pg.enums.Volatility.IMMUTABLE)
        def _imm_unaccent(value: pg.Arg[str]) -> str:
            return pg.func("public.unaccent", value, returns=str)  # ty: ignore[invalid-explicit-return]

    with pytest.raises(pg.SchemaLintError, match="invokes volatile SQL function 'random'"):

        @pg.function(schema="desk", volatility=pg.enums.Volatility.STABLE)
        def _stable_select_volatile(dorm_id: pg.Arg[int]) -> Decimal | None:
            return (
                pg.select(Rate)  # ty: ignore[invalid-explicit-return]
                .columns(Rate.nightly_price)
                .where((Rate.dormitory_id == dorm_id) & (pg.func("random", returns=float) > 0.5))
                .limit(1)
            )


@pytest.mark.unit
def test_scalar_validation_and_type_inference() -> None:
    expr = pg.scalar(pg.select(Rate).columns(Rate.nightly_price).limit(1))
    assert expr._pg_type == "numeric(10,2)"

    expr_from_expr = pg.scalar(
        pg.select(Guest).columns(pg.func("lower", Guest.last_name, returns=str)).limit(1)
    )
    assert expr_from_expr._pg_type is None

    with pytest.raises(TypeError, match=r"pg\.scalar\(\) requires a Select query"):
        pg.scalar(Guest.last_name)  # ty: ignore[invalid-argument-type]


@pytest.mark.unit
def test_legacy_routines_checksum_and_dependencies(tmp_path: Path) -> None:
    sql_file = tmp_path / "legacy_pricing.sql"
    sql_file.write_text(
        "CREATE OR REPLACE FUNCTION public.legacy_add(a int, b int) RETURNS int "
        "LANGUAGE plpgsql AS $$ BEGIN RETURN a + b; END; $$;",
        encoding="utf-8",
    )
    loaded = pgm.legacy_routines(
        sql_file,
        depends_on=(Rate, Guest),
        check=pg.enums.RoutineCheck.PLPGSQL_CHECK,
    )
    assert loaded.has_changed(None) is True
    assert loaded.has_changed(loaded.checksum) is False
    assert loaded.needs_recheck([Rate]) is True
    assert loaded.needs_recheck([("desk", "guest")]) is True
    assert loaded.needs_recheck([("core", "dormitory")]) is False
    ddl = loaded.to_ddl()
    assert "legacy_add" in ddl.sql

    empty_file = tmp_path / "empty.sql"
    empty_file.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty SQL file"):
        pgm.legacy_routines(empty_file)

    comment_only = tmp_path / "comment_only.sql"
    comment_only.write_text("-- comment only\n", encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty SQL file"):
        pgm.legacy_routines(comment_only)

    bad_sql = tmp_path / "bad.sql"
    bad_sql.write_text("DELETE FROM x;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="only allows CREATE/COMMENT FUNCTION/PROCEDURE DDL"):
        pgm.legacy_routines(bad_sql)

    no_semi = tmp_path / "no_semi.sql"
    no_semi.write_text(
        "CREATE OR REPLACE FUNCTION public.f1() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;;\n"
        "CREATE OR REPLACE FUNCTION public.f2() RETURNS int LANGUAGE sql AS $$ SELECT 2 $$",
        encoding="utf-8",
    )
    assert "f2" in pgm.legacy_routines(no_semi).to_ddl().sql


def test_overloaded_function_falls_back_to_first_variant_for_untyped_literal() -> None:
    @pg.function(schema="core")
    def fmt_val(x: pg.Arg[int]) -> int:
        return x  # ty: ignore[invalid-explicit-return]

    @fmt_val.overload()
    def _(x: pg.Arg[str]) -> str:
        return x  # ty: ignore[invalid-explicit-return]

    assert fmt_val(42)._pg_type == "int8"
