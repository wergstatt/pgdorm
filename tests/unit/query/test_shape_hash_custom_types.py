"""Unit tests for ShapeHash discrimination across distinct custom PostgreSQL parameter types."""

import pytest

import pgdorm as pg


@pytest.mark.xfail(
    strict=True,
    reason=(
        "compute_shape_hash hashes PgType::Custom(_).pg_oid() == 0 identically across distinct "
        "custom types, producing identical shape_hash values for custom:citext and custom:ltree"
    ),
)
def test_shape_hash_distinguishes_distinct_custom_pg_types() -> None:
    q_citext = pg.compile(pg.select_expr(pg.lit("a", pg_type="custom:citext")))
    q_ltree = pg.compile(pg.select_expr(pg.lit("a", pg_type="custom:ltree")))
    assert q_citext.shape_hash != q_ltree.shape_hash
