"""Unit tests for Rust `RustExpr.to_ddl_sql()` compilation and `model` expr helpers."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.model import (
    cast,
    coalesce,
    extract,
    func,
    greatest,
    least,
    lit,
    nullif,
    tuple_,
)


class DdlSample(pg.Table):
    ddl_sample_id: pg.Col[int] = pg.pk(default=pg.identity())
    retries: pg.Col[int]
    amount: pg.Col[Decimal]
    label: pg.Col[str]
    active: pg.Col[bool]
    deleted_at: pg.Col[datetime | None]
    created_on: pg.Col[date]
    start_at: pg.Col[time]
    span: pg.Col[timedelta]
    token: pg.Col[UUID]


@pytest.mark.unit
def test_rust_expr_to_ddl_sql_compiles_unqualified_predicates_and_literals() -> None:
    assert (DdlSample.retries >= 0)._rust.to_ddl_sql() == '"retries" >= 0'
    assert (
        (DdlSample.retries >= 0) & DdlSample.deleted_at.is_null()
    )._rust.to_ddl_sql() == '("retries" >= 0) AND ("deleted_at" IS NULL)'
    assert (DdlSample.label == "o'hare")._rust.to_ddl_sql() == "\"label\" = 'o''hare'"
    assert DdlSample.active.is_false()._rust.to_ddl_sql() == '"active" IS FALSE'
    assert (
        DdlSample.label.in_any(["open", "closed"])._rust.to_ddl_sql()
        == "\"label\" = ANY (ARRAY['open', 'closed']::TEXT[])"
    )
    assert func("lower", DdlSample.label)._rust.to_ddl_sql() == 'lower("label")'
    assert (
        coalesce(DdlSample.deleted_at, lit(datetime(2025, 1, 1, tzinfo=UTC)))._rust.to_ddl_sql()
        == "COALESCE(\"deleted_at\", '2025-01-01 00:00:00+00'::timestamptz)"
    )
    assert (
        extract(pg.enums.ExtractField.YEAR, DdlSample.created_on)._rust.to_ddl_sql()
        == 'EXTRACT(YEAR FROM "created_on")'
    )
    assert cast(DdlSample.retries, "text")._rust.to_ddl_sql() == 'CAST("retries" AS TEXT)'
    assert greatest(DdlSample.retries, 0)._rust.to_ddl_sql() == 'GREATEST("retries", 0)'
    assert least(DdlSample.retries, 10)._rust.to_ddl_sql() == 'LEAST("retries", 10)'
    assert nullif(DdlSample.label, "")._rust.to_ddl_sql() == "NULLIF(\"label\", '')"
    assert tuple_(DdlSample.retries, DdlSample.label)._rust.to_ddl_sql() == '("retries", "label")'


@pytest.mark.unit
def test_rust_expr_to_ddl_sql_rejects_non_ddl_constructs() -> None:
    with pytest.raises(ValueError, match="parameter slots"):
        (DdlSample.retries >= pg.param("min_retries", int))._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="EXCLUDED"):
        (pg.excluded(DdlSample.retries) >= 0)._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="window and aggregate"):
        pg.row_number().over(order_by=[DdlSample.retries.asc()])._rust.to_ddl_sql()
    with pytest.raises(ValueError, match="NUL bytes"):
        (DdlSample.label == "bad\x00value")._rust.to_ddl_sql()
