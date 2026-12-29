"""Unit tests for interval text parsing, `is_pg_interval`, and CTE/LATERAL source columns."""

import importlib
from datetime import timedelta

import pytest

import pgdorm as pgd
from pgdorm.enums import PgInfinity
from pgdorm.model import Interval
from tests.test_support.dorm import FrontDeskNote, Guest
from tests.test_support.model_fixtures import ReadParityParent, ScalarTypeFixture

_tp = importlib.import_module("pgdorm.runtime._primitives._pg_text_parse")
_jc = importlib.import_module("pgdorm.runtime._primitives._hydrate_jsonb_coerce")
_cc = importlib.import_module("pgdorm.query._compile._compile_core")
_pi = importlib.import_module("pgdorm.query._ast._proj_infer")

pytestmark = pytest.mark.unit


def test_is_pg_interval_distinguishes_timedelta_and_interval() -> None:
    assert ScalarTypeFixture.elapsed.is_pg_interval is False
    assert ScalarTypeFixture.calendar_span.is_pg_interval is True
    assert ReadParityParent.stay.is_pg_interval is False
    assert ReadParityParent.calendar_span.is_pg_interval is True


def test_parse_pg_interval_text_and_jsonb_coercion() -> None:
    assert _tp.parse_pg_interval_text("00:00:00") == timedelta(0)
    assert _tp.parse_pg_interval_text("2 days 03:00:00") == timedelta(days=2, hours=3)
    assert _tp.parse_pg_interval_text("-3 days -04:05:06.5") == timedelta(
        days=-3, hours=-4, minutes=-5, seconds=-6, microseconds=-500_000
    )
    assert _tp.parse_pg_interval_text("1 year 2 mons 3 days 04:05:06.123456") == Interval(
        months=14, days=3, microseconds=(4 * 3600 + 5 * 60 + 6) * 1_000_000 + 123_456
    )
    assert _tp.parse_pg_interval_text("-1 mon") == Interval(months=-1, days=0, microseconds=0)
    assert _tp.parse_pg_interval_text("infinity") is PgInfinity.POSITIVE
    assert _tp.parse_pg_interval_text("-infinity") is PgInfinity.NEGATIVE

    for bad in ("", "   ", "bogus", "2 days bogus", "12:34", "1:2:3"):
        with pytest.raises(ValueError, match="Invalid PostgreSQL interval"):
            _tp.parse_pg_interval_text(bad)

    assert _jc.coerce_jsonb_table_value("2 days 03:00:00", ReadParityParent.stay) == timedelta(
        days=2, hours=3
    )
    assert _jc.coerce_jsonb_table_value(
        "1 year 2 mons", ReadParityParent.calendar_span
    ) == Interval(months=14, days=0, microseconds=0)


def test_cte_lateral_and_aliased_source_col_propagation() -> None:
    # Aliased expressions preserve ColBase from direct columns and chained NamedExpr
    alias_col = ReadParityParent.code.alias("c_code")
    assert alias_col._source_col is ReadParityParent.code
    expr_alias = (ReadParityParent.price + 1).alias("p1")
    assert expr_alias._source_col is None

    # CTE from table, chained CTE, explicit column names, SetOp, WithQuery, WriteCte, RecursiveCte
    c1 = pgd.cte("c1", pgd.select(ReadParityParent))
    assert c1.col("code")._source_col is ReadParityParent.code
    assert c1[ReadParityParent.code]._source_col is ReadParityParent.code
    assert c1.col("code").alias("c2_code")._source_col is ReadParityParent.code

    c_explicit = pgd.cte(
        "c_exp",
        pgd.select(ReadParityParent).columns(ReadParityParent.code, pgd.lit(1).alias("one")),
        columns=("renamed_code", "renamed_one"),
    )
    assert c_explicit.col("renamed_code")._source_col is ReadParityParent.code
    assert c_explicit.col("renamed_one")._source_col is None

    c_chain = pgd.cte("c_chain", pgd.select(c1))
    assert c_chain.col("prefs")._source_col is ReadParityParent.prefs

    c_setop = pgd.cte(
        "c_setop", pgd.select(ReadParityParent).union_all(pgd.select(ReadParityParent))
    )
    assert c_setop.col("stay")._source_col is ReadParityParent.stay

    c_unnest = pgd.cte("c_un", pgd.select(pgd.unnest(x=[1, 2])))
    assert c_unnest.col("x")._source_col is None
    assert _cc.ast_hydration_target(pgd.select(c_unnest)) is None
    assert _cc.ast_hydration_target(pgd.select(c_unnest).columns(c_unnest.col("x"))) is None

    c_empty = pgd.cte("c_empty", pgd.select(c_unnest), columns=("v", "o"))
    assert c_empty.col("v")._source_col is None

    c_opt_lock = pgd.cte("c_note", pgd.select(FrontDeskNote))
    assert "xmin" in c_opt_lock._projected_cols
    assert "xmin" not in c_opt_lock._projected_col_defs

    # WriteCte returning table (including optimistic-lock table) and returning columns/refs
    wc_tbl = pgd.cte("wc_tbl", pgd.delete(FrontDeskNote).returning(FrontDeskNote))
    assert wc_tbl.col("front_desk_note_id")._source_col is FrontDeskNote.front_desk_note_id
    assert "xmin" not in wc_tbl._projected_col_defs

    wc_cols = pgd.cte(
        "wc_cols",
        pgd.update(ReadParityParent)
        .set(code="X")
        .returning(pgd.old(ReadParityParent.code), ReadParityParent.prefs),
    )
    assert wc_cols.col("code")._source_col is ReadParityParent.code
    assert wc_cols.col("prefs")._source_col is ReadParityParent.prefs

    # RecursiveCte propagates source columns to CteRef and RecursiveCte
    rec = pgd.recursive_cte(
        "rec_p",
        pgd.select(ReadParityParent).columns(
            ReadParityParent.read_parity_parent_id, ReadParityParent.code
        ),
        lambda r: pgd.select(r).columns(r.col("read_parity_parent_id"), r.col("code")),
    )
    assert rec.col("code")._source_col is ReadParityParent.code

    # WithQuery col_map propagation + CTE[NamedExpr] + LATERAL[Col] + LATERAL[NamedExpr]
    wq = pgd.with_(c1, query=pgd.select(c1).columns(c1.col("code")))
    assert _cc.ast_hydration_target(wq) is not None
    assert _pi.explicit_col_map([c1.col("code"), expr_alias]) == {
        "code": ReadParityParent.code,
        "p1": None,
    }
    assert _pi.item_source_col(pgd.old(Guest.email)) is Guest.email
    assert _pi.item_source_col(pgd.lit(1)) is None

    # Empty CteRef fallback via key when _projected_col_defs is empty
    sources_mod = importlib.import_module("pgdorm.query._ast._sources")
    bare_ref = sources_mod.CteRef(name="bare")
    assert bare_ref[ReadParityParent.code]._source_col is ReadParityParent.code
    assert bare_ref[c1.col("code")]._source_col is ReadParityParent.code
    assert bare_ref[expr_alias]._source_col is None

    lat = pgd.lateral(pgd.select(ReadParityParent), alias="lat_p")
    assert lat.col("prefs")._source_col is ReadParityParent.prefs
    assert lat[ReadParityParent.code]._source_col is ReadParityParent.code
    assert lat[c1.col("code")]._source_col is ReadParityParent.code
    bare_lat = sources_mod.LateralSource(query=pgd.select(ReadParityParent), alias_name="bl")
    assert bare_lat[ReadParityParent.code]._source_col is ReadParityParent.code
    assert bare_lat[c1.col("code")]._source_col is ReadParityParent.code
    assert bare_lat[expr_alias]._source_col is None

    # Direct infer_projected_meta on WithQuery, non-returning DML, and explicit mismatch
    setop_cte_mod = importlib.import_module("pgdorm.query._ast._setop_cte")
    assert setop_cte_mod.infer_projected_meta(wq)[1]["code"] is ReadParityParent.code
    assert setop_cte_mod.infer_projected_meta(pgd.delete(ReadParityParent)) == ({}, {})
    assert setop_cte_mod.infer_projected_meta(
        pgd.delete(ReadParityParent), explicit_names=("only_one",)
    ) == ({"only_one": "text"}, {})
    assert setop_cte_mod._col_map_for_into(pgd.select(c1))["code"] is ReadParityParent.code
    assert setop_cte_mod._col_map_for_into(pgd.select(pgd.unnest(x=[1]))) == {}
