"""Unit and live-PG tests for SQL grammar-keyword handling in pgd.func()."""

import pytest

import pgdorm as pgd
from pgdorm.model import to_ddl_sql
from pgdorm.testing import TestDB
from tests.test_support.dorm import Guest


@pytest.mark.unit
def test_func_rejects_special_grammar_and_niladic_keywords_at_build_time() -> None:
    # Dedicated pgdorm builders: error names the replacement helper.
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.extract"):
        pgd.func("extract", "year", Guest.created_at)
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.extract"):
        pgd.func("pg_catalog.extract", "year", Guest.created_at)
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.cast"):
        pgd.func("cast", Guest.first_name, "text")
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.current_date"):
        pgd.func("current_date")
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.now"):
        pgd.func("current_timestamp")
    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.now"):
        pgd.func("current_timestamp", 3)

    # Niladic keywords without arguments / without builders.
    for kw in (
        "current_user",
        "session_user",
        "current_role",
        "current_schema",
        "current_catalog",
        "current_time",
        "localtime",
        "localtimestamp",
        "system_user",
        "user",
    ):
        with pytest.raises(pgd.errors.SchemaLintError, match=kw):
            pgd.func(kw)

    # Special SQL grammar constructs that cannot be called via name(...).
    for kw in (
        "collation",
        "treat",
        "xmlattributes",
        "xmlelement",
        "xmlforest",
        "xmlnamespaces",
        "xmlparse",
        "xmlpi",
        "xmlroot",
        "xmlserialize",
        "xmltable",
    ):
        with pytest.raises(pgd.errors.SchemaLintError, match=kw):
            pgd.func(kw, Guest.first_name)

    # Multi-word grammar syntax rejected by function-name validation.
    with pytest.raises(ValueError, match="Invalid SQL function name"):
        pgd.func("collation for", Guest.first_name)

    # SQL/JSON grammar keywords rejected by JSON guardrail.
    for kw in ("json_array", "json_exists", "json_query", "json_value", "json_table"):
        with pytest.raises(pgd.errors.QueryBuildError, match=kw):
            pgd.func(kw, Guest.first_name)

    # Quoted callable grammar keywords render quoted in both DDL and DML.
    assert to_ddl_sql(pgd.func("position", Guest.first_name, "/").node) == (
        "\"position\"(first_name, '/')"
    )
    assert (
        '"position"(first_name, $1)'
        in pgd.compile(pgd.select(Guest).columns(pgd.func("position", Guest.first_name, "/"))).sql
    )
    assert to_ddl_sql(pgd.func("normalize", Guest.first_name, "NFC").node) == (
        "\"normalize\"(first_name, 'NFC')"
    )
    assert to_ddl_sql(pgd.func("xmlexists", "//a", Guest.first_name).node) == (
        "\"xmlexists\"('//a', first_name)"
    )
    # Schema-qualified calls are not double-quoted.
    assert to_ddl_sql(pgd.func("pg_catalog.position", Guest.first_name, "/").node) == (
        "pg_catalog.position(first_name, '/')"
    )


@pytest.mark.integration
@pytest.mark.pg(">=18")
async def test_func_callable_grammar_keywords_execute_live(dorm_db: TestDB) -> None:
    xml_doc = pgd.cast("<a/>", "xml", returns=str)
    xml_doc2 = pgd.cast("<b/>", "xml", returns=str)
    row = await dorm_db.one(
        pgd.select_expr(
            pgd.func("position", "a/b/c", "/", returns=int),
            pgd.func("pg_catalog.position", "a/b/c", "/", returns=int),
            pgd.func("overlay", "abcdef", "XY", 2, 3, returns=str),
            pgd.func("substring", "abcdef", 2, 3, returns=str),
            pgd.func("trim", "  abc  ", returns=str),
            pgd.func("trim", "xabcx", "x", returns=str),
            pgd.func("normalize", "abc", returns=str),
            pgd.func("normalize", "abc", "NFC", returns=str),
            pgd.func("xmlexists", "//a", xml_doc, returns=bool),
            pgd.func("xmlconcat", xml_doc, xml_doc2, returns=str),
        )
    )
    assert row == (2, 2, "aXYef", "bcd", "abc", "abc", "abc", "abc", True, "<a/><b/>")
