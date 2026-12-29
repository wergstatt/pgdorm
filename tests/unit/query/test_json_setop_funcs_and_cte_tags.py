"""Unit tests for JSON xmin omission, SetOp ORDER BY aliases, CTE/lateral fn, void, and tags."""

import importlib

import pytest

import pgdorm as pgd
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    CardPayment,
    Charge,
    FrontDeskNote,
    Guest,
    Payment,
    Room,
)
from tests.test_support.model_fixtures import SoftDeleteCardPay, SoftDeleteNote

_cj = importlib.import_module("pgdorm.query._compile._compile_json")
_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_ext_types = importlib.import_module("pgdorm.runtime._primitives._ext_types")
_hydrate = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_pg_loaders = importlib.import_module("pgdorm.runtime._primitives._pg_loaders")
_wire_types = importlib.import_module("pgdorm.runtime._primitives._wire_types")


def test_json_server_mode_omits_xmin_on_optimistic_lock_tables_and_sti_variants() -> None:
    # FrontDeskNote uses optimistic_lock=True; Payment hierarchy uses STI.
    for tbl in (FrontDeskNote, Payment):
        c = pgd.compile(pgd.select(tbl))
        j = _cj.compile_server_json(c, single=False)
        assert j is not None
        assert "json_build_object" in j.sql
        assert "xmin" not in j.sql.split("FROM (")[0]

    # Tuple-row client JSON path also strips internal xmin for optimistic_lock tables
    cols = (
        _wire_types.ColumnDesc(name="note_id", type_oid=_oids.OID_INT8, format_code=1),
        _wire_types.ColumnDesc(name="xmin", type_oid=_oids.OID_XID, format_code=1),
    )
    rows = _hydrate._decoded_table_rows_to_dicts(FrontDeskNote, [(1, 667)], cols)
    assert rows == [{"note_id": 1}]

    # Non-optimistic-lock STI variants and regular tables compile cleanly
    for tbl in (Booking, CardPayment, BankTransfer, SoftDeleteCardPay, SoftDeleteNote):
        c = pgd.compile(pgd.select(tbl))
        j = _cj.compile_server_json(c, single=False)
        assert j is not None


def test_setop_order_by_aliased_computed_column_and_validation() -> None:
    score_a = (Room.floor + 1).alias("rank_val")
    score_b = (Room.floor + 2).alias("rank_val")
    a = pgd.select(Room).columns(Room.room_id, score_a)
    b = pgd.select(Room).columns(Room.room_id, score_b)

    for combiner in (pgd.union, pgd.union_all, pgd.intersect, pgd.except_):
        q = combiner(a, b).order_by(score_a.desc(nulls_last=True))
        sql = pgd.compile(q).sql
        assert "ORDER BY rank_val DESC NULLS LAST" in sql
        assert "floor + $" not in sql.split("ORDER BY")[1]

    # Chained 3-arm union
    c = pgd.select(Room).columns(Room.room_id, (Room.floor + 3).alias("rank_val"))
    sql3 = pgd.compile(pgd.union_all(a, b).union_all(c).order_by(score_a.asc())).sql
    assert "ORDER BY rank_val ASC" in sql3

    # Unaliased computed expression rejected at build time
    with pytest.raises(pgd.errors.QueryBuildError, match=r"\.alias"):
        pgd.union_all(a, b).order_by(Room.floor + 1)

    # Alias not in result columns rejected at build time
    with pytest.raises(pgd.errors.QueryBuildError, match=r"not in the result columns"):
        pgd.union_all(a, b).order_by((Room.floor + 1).alias("missing_col"))


def test_fn_min_max_and_aggregates_on_cte_and_lateral_columns() -> None:
    base_cte = pgd.cte(
        "charge_src",
        pgd.select(Charge).columns(Charge.booking_id, Charge.amount),
    )
    lat = pgd.lateral(
        pgd.select(Charge).where(Charge.booking_id == Booking.booking_id).columns(Charge.amount),
        alias="lat_charge",
    )

    for expr in (
        base_cte[Charge.amount],
        base_cte.col("amount", int),
        lat[Charge.amount],
        lat.col("amount", int),
    ):
        for agg_fn in (pgd.fn.min, pgd.fn.max, pgd.fn.sum, pgd.fn.avg, pgd.fn.count):
            out = agg_fn(expr)
            assert out.node is not None

    q_cte = pgd.with_(
        base_cte,
        query=pgd.select(base_cte).columns(
            pgd.fn.min(base_cte[Charge.amount]).alias("lo"),
            pgd.fn.max(base_cte[Charge.amount]).alias("hi"),
        ),
    )
    sql = pgd.compile(q_cte).sql
    assert "min(amount)" in sql
    assert "max(amount)" in sql


def test_with_propagates_inner_query_tag_and_allows_outer_override() -> None:
    c = pgd.cte("g_cte", pgd.select(Guest).columns(Guest.guest_id))
    q_inner = pgd.with_(c, query=pgd.select(c).columns(c[Guest.guest_id]).tag("inner.op"))
    compiled = pgd.compile(q_inner)
    assert compiled.op_tag == "inner.op"
    assert "/* op:inner.op */" in compiled.sql

    q_outer = q_inner.tag("outer.op")
    compiled_outer = pgd.compile(q_outer)
    assert compiled_outer.op_tag == "outer.op"
    assert "/* op:outer.op */" in compiled_outer.sql


def test_void_func_returns_none_and_oid_void_decoding() -> None:
    expr = pgd.func("pg_notify", "board", "hello", returns=None)
    assert expr._pg_type == "void"
    compiled = pgd.compile(pgd.select_expr(expr))
    assert "pg_notify($1, $2)" in compiled.sql
    assert _oids.OID_VOID in _oids.BINARY_CAPABLE_OIDS
    assert _oids.oid_for_pg_type_name("void") == _oids.OID_VOID
    assert _pg_loaders._decode_void(b"") is None
    assert _pg_loaders._decode_void("") is None

    # OID_VOID must not raise raw-bytes TypeError even if column was marked str
    _ext_types.validate_str_result_cols(
        (_wire_types.ColumnDesc(name="pg_notify", type_oid=_oids.OID_VOID, format_code=1),),
        (0,),
    )
    # Genuine raw bytea declared as str still fails clearly mentioning post-execution
    with pytest.raises(TypeError, match="after the statement executed"):
        _ext_types.validate_str_result_cols(
            (_wire_types.ColumnDesc(name="raw_col", type_oid=_oids.OID_BYTEA, format_code=1),),
            (0,),
        )
