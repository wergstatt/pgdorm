"""Unit tests for typed SQL clause combinators and PEP 750 template rendering (`_sql_fmt.py`)."""

from textwrap import dedent, indent

import pytest

from pgdorm.model import QueryBuildError
from pgdorm.query._internal import (
    Ident,
    QualIdent,
    Sql,
    SqlJoin,
    SqlLit,
    format_constraint_prefix,
    format_cte_block,
    format_ddl_drop,
    format_exists_probe,
    format_period_cols,
    format_probe_array_cte,
    format_set_clause,
    format_unnest_with_ordinality,
    render_sql_template,
)


def test_render_sql_template_all_markers_and_static_template() -> None:
    assert render_sql_template(t"SELECT 1") == "SELECT 1"

    rendered = render_sql_template(
        t"SELECT {Ident('order')}, {SqlLit("it's")} "
        t"FROM {QualIdent('dorm', 'guest')} "
        t"WHERE {SqlJoin(['a = $1', 'b = $2'], ' AND ')} {Sql('LIMIT 1')}"
    )
    assert rendered == """SELECT "order", 'it''s' FROM dorm.guest WHERE a = $1 AND b = $2 LIMIT 1"""

    unqualified = render_sql_template(t"SELECT * FROM {QualIdent(None, 'room')}")
    assert unqualified == "SELECT * FROM room"


def test_render_sql_template_rejects_raw_untagged_interpolations() -> None:
    raw_str = "1; DROP TABLE guest"
    with pytest.raises(TypeError, match="got raw str"):
        render_sql_template(t"SELECT {raw_str}")

    raw_int = 42
    with pytest.raises(TypeError, match="got raw int"):
        render_sql_template(t"SELECT {raw_int}")

    raw_none: object = None
    with pytest.raises(TypeError, match="got raw NoneType"):
        render_sql_template(t"SELECT {raw_none}")


def test_render_sql_template_rejects_non_template_and_format_specs() -> None:
    not_a_template: object = "SELECT 1"
    with pytest.raises(TypeError, match="expects a PEP 750 Template"):
        render_sql_template(not_a_template)  # ty: ignore[invalid-argument-type]

    with pytest.raises(QueryBuildError, match="forbid conversions and format specs"):
        render_sql_template(t"SELECT {Sql('1')!r}")

    with pytest.raises(QueryBuildError, match="forbid conversions and format specs"):
        render_sql_template(t"SELECT {Sql('1'):>5}")


def test_format_set_clause() -> None:
    assert format_set_clause(["name = $1"]) == "SET name = $1"
    assert format_set_clause(["name = $1", "age = $2"]) == "SET\n  name = $1,\n  age = $2"
    assert format_set_clause(
        ["name = s.name"],
        prefix="  UPDATE SET",
        indent="    ",
        single_inline=False,
    ) == indent(
        dedent(
            """\
            UPDATE SET
              name = s.name"""
        ),
        "  ",
    )
    assert format_set_clause(
        ["name = s.name", "updated_at = now()"],
        prefix="  UPDATE SET",
        indent="    ",
        single_inline=False,
    ) == indent(
        dedent(
            """\
            UPDATE SET
              name = s.name,
              updated_at = now()"""
        ),
        "  ",
    )


def test_format_unnest_with_ordinality() -> None:
    assert (
        format_unnest_with_ordinality(["$1", "$2"], ["id", "order"])
        == 'unnest($1, $2) WITH ORDINALITY AS _u(id, "order", ord)'
    )
    assert (
        format_unnest_with_ordinality(["$1"], ["c0"], alias="u", ordinality_col="_cov_ord")
        == "unnest($1) WITH ORDINALITY AS u(c0, _cov_ord)"
    )
    assert (
        format_unnest_with_ordinality(["$1", "$2"], ["a", "b"], alias="_ms", ordinality_col=None)
        == "unnest($1, $2) AS _ms(a, b)"
    )


def test_format_ddl_drop_constraint_prefix_and_period_cols() -> None:
    assert format_ddl_drop("TABLE", "dorm.guest") == "DROP TABLE IF EXISTS dorm.guest"
    assert (
        format_ddl_drop("TABLE", "dorm.guest", if_exists=False, cascade=True)
        == "DROP TABLE dorm.guest CASCADE"
    )
    assert (
        format_ddl_drop("INDEX", "dorm.idx_g", if_exists=True, concurrently=True)
        == "DROP INDEX CONCURRENTLY IF EXISTS dorm.idx_g"
    )
    assert (
        format_ddl_drop("DATABASE", "app_db", if_exists=True, suffix=" WITH (FORCE)")
        == "DROP DATABASE IF EXISTS app_db WITH (FORCE)"
    )

    assert format_constraint_prefix(None) == ""
    assert format_constraint_prefix("") == ""
    assert format_constraint_prefix("pk__guest") == "CONSTRAINT pk__guest "
    assert format_constraint_prefix("order") == 'CONSTRAINT "order" '

    assert format_period_cols(["a", "b"], without_overlaps=False) == "a, b"
    assert format_period_cols([], without_overlaps=True) == ""
    assert format_period_cols(["room_id", "during"], without_overlaps=True) == (
        "room_id, during WITHOUT OVERLAPS"
    )


def test_format_cte_block() -> None:
    assert format_cte_block("_p", "SELECT 1\nFROM dorm.guest") == (
        "_p AS (\n  SELECT 1\n  FROM dorm.guest\n)"
    )
    assert (
        format_cte_block("_p", "SELECT 1", materialized=True)
        == "_p AS MATERIALIZED (\n  SELECT 1\n)"
    )
    assert (
        format_cte_block("recent", "SELECT 1", columns=("id", "order"), materialized=False)
        == 'recent (id, "order") AS NOT MATERIALIZED (\n  SELECT 1\n)'
    )
    assert (
        format_cte_block("_cov_p0", "  SELECT ARRAY[true] AS b", already_indented=True)
        == "_cov_p0 AS (\n  SELECT ARRAY[true] AS b\n)"
    )


def test_format_probe_array_cte_and_exists_probe() -> None:
    assert format_probe_array_cte(["a > 0", "b > 0"]) == indent(
        dedent(
            """\
            SELECT ARRAY[
              a > 0,
              b > 0
            ] AS b"""
        ),
        "  ",
    )
    assert format_probe_array_cte(["a > 0"], from_sql="dorm.guest", where_sql="active") == indent(
        dedent(
            """\
            SELECT ARRAY[
              a > 0
            ] AS b
            FROM dorm.guest
            WHERE active"""
        ),
        "  ",
    )
    assert format_probe_array_cte(["a > 0", "b > 0"], from_sql="dorm.guest", multiline=False) == (
        indent(
            dedent(
                """\
                SELECT ARRAY[a > 0, b > 0] AS b
                FROM dorm.guest"""
            ),
            "  ",
        )
    )

    assert format_exists_probe("dorm.guest") == "EXISTS (SELECT 1 FROM dorm.guest)"
    assert format_exists_probe("dorm.guest", "active IS TRUE") == (
        "EXISTS (SELECT 1 FROM dorm.guest WHERE active IS TRUE)"
    )
    assert format_exists_probe("dorm.guest", "active IS TRUE", negated=True) == (
        "NOT EXISTS (SELECT 1 FROM dorm.guest WHERE active IS TRUE)"
    )
