"""Unit tests for ShapeHash discrimination and compiler boundary validation."""

import importlib
from collections.abc import Callable
from datetime import UTC, time
from ipaddress import ip_network
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.model import PgType, ResolvedForeignKey, ResolvedIndex, TableIrSpec, WindowFrame
from pgdorm.query._internal import CompiledDdl
from tests.test_support.dorm import Guest


def test_shape_hash_distinguishes_distinct_custom_pg_types() -> None:
    import hashlib

    shape_mod = importlib.import_module("pgdorm.query._compile._shape_hash")
    expected_64 = int.from_bytes(
        hashlib.sha256(b"pgdorm-shape-v1\x00SELECT 1\x00types:").digest()[:8], "big"
    )
    assert shape_mod.compute_shape_hash("SELECT 1", ()) == expected_64
    assert expected_64 >= 2**56

    q_citext = pgd.compile(pgd.select_expr(pgd.lit("a", pg_type="custom:citext")))
    q_ltree = pgd.compile(pgd.select_expr(pgd.lit("a", pg_type="custom:ltree")))
    assert q_citext.shape_hash != q_ltree.shape_hash


_BAD_DEL: Any = pgd.delete(Guest).where(Guest.guest_id == 1)
_BAD_OP = ResolvedIndex(
    name="ix_room", columns=("room_id",), opclasses=("gist_trgm_ops; DROP TABLE x",)
)
_BAD_ORD = ResolvedIndex(name="ix_room", columns=("room_id",), column_orders=("SIDEWAYS",))
_BAD_FK = ResolvedForeignKey(
    name="fk_bad",
    columns=("room_id",),
    ref_schema="public",
    ref_table="room",
    ref_columns=("room_id",),
    on_delete="EXPLODE",
)
_BAD_TBL = TableIrSpec(schema="public", name="demo", columns=(), foreign_keys=(_BAD_FK,))


def test_ddl_partition_index_table_and_grant_validation() -> None:
    ddl = CompiledDdl
    ok_part = ddl.create_partition(
        "public", "events", "events_p1", for_values="FROM ('a''b') TO ('c')"
    )
    assert "FOR VALUES FROM ('a''b') TO ('c')" in ok_part.sql
    assert "DEFAULT" in ddl.create_partition("public", "events", "events_def", is_default=True).sql
    with pytest.raises(ValueError, match="for_values"):
        ddl.create_partition("public", "events", "events_missing")
    for bad_fv in (
        "BAD ('a')",
        "FROM ('a\0') TO ('b')",
        "FROM ('a') TO ('b'); DROP TABLE x",
        "FROM ('a') TO ('b') -- comment",
        "FROM ('a') TO ('b') /* comment */",
        "FROM ('a')) TO ('b')",
        "FROM ('a') TO ('b)",
        "FROM ('a') TO ('b'",
    ):
        with pytest.raises(ValueError, match="FOR VALUES"):
            ddl.create_partition("public", "events", "events_bad", for_values=bad_fv)
    vmod = importlib.import_module("pgdorm.query._compile._ddl_validate")
    ddl_cases: tuple[tuple[str, Callable[[], object]], ...] = (
        (
            r"opclass|operator class",
            lambda: ddl.create_index(_BAD_OP, schema="public", table="room"),
        ),
        ("SIDEWAYS", lambda: ddl.create_index(_BAD_ORD, schema="public", table="room")),
        ("MAGIC", lambda: vmod.validate_partition_strategy("MAGIC")),
        ("EXPLODE", lambda: ddl.create_table(_BAD_TBL)),
    )
    for match, call in ddl_cases:
        with pytest.raises(ValueError, match=match):
            call()


@pytest.mark.parametrize(
    ("exc", "fn", "args"),
    [
        (TypeError, PgType.parse, ("custom:INT); DROP TABLE x",)),
        (
            TypeError,
            lambda v, t: pgd.compile(pgd.select_expr(pgd.lit(v, pg_type=t))),
            (True, "int4"),
        ),
        (
            TypeError,
            lambda v, t: pgd.compile(pgd.select_expr(pgd.lit(v, pg_type=t))),
            (time(12, 0, tzinfo=UTC), "time"),
        ),
        (
            TypeError,
            lambda v, t: pgd.compile(pgd.select_expr(pgd.lit(v, pg_type=t))),
            (pgd.enums.PgInfinity.POSITIVE, "text"),
        ),
        (
            TypeError,
            lambda v, t: pgd.compile(pgd.select_expr(pgd.lit(v, pg_type=t))),
            (pgd.enums.PgInfinity.NEGATIVE, "text"),
        ),
        ((ValueError, TypeError), Guest.email.collate, ("",)),
        ((ValueError, TypeError), pgd.fn.extract, ("NOT_A_FIELD", Guest.created_at)),
        ((ValueError, TypeError), pgd.exists, (_BAD_DEL,)),
        ((ValueError, TypeError), pgd.in_subquery, (Guest.guest_id, _BAD_DEL)),
        ((ValueError, TypeError), pgd.subquery, (_BAD_DEL,)),
    ],
)
def test_pg_type_and_expr_error_paths(exc: Any, fn: Any, args: tuple[Any, ...]) -> None:
    with pytest.raises(exc):
        fn(*args)


def test_pg_type_valid_and_window_errors() -> None:
    t_int4 = PgType.parse("int4")
    assert (t_int4.sql, t_int4.canonical, t_int4.oid) == ("INTEGER", "integer", 23)
    assert "INTEGER" in repr(t_int4)
    for mr, oid, aoid in (
        ("int4multirange", 4451, 6150),
        ("nummultirange", 4532, 6151),
        ("tsmultirange", 4533, 6152),
        ("tstzmultirange", 4534, 6153),
        ("datemultirange", 4535, 6155),
        ("int8multirange", 4536, 6157),
    ):
        parsed = PgType.parse(mr)
        assert (parsed.oid, parsed.sql, PgType.parse(f"{mr}[]").oid) == (oid, mr.upper(), aoid)
    for val, pt in (
        (ip_network("10.0.0.0/8"), "cidr"),
        (ip_network("2001:db8::/32"), "inet"),
        ("10.0.0.1/24", "cidr"),
        ("2001:db8::/32", "cidr"),
        ("2001:db8::1/64", "inet"),
    ):
        pgd.compile(pgd.select_expr(pgd.lit(val, pg_type=pt)))
    assert "DROP INDEX" in CompiledDdl.drop_index("public", "ix_room").sql
    assert CompiledDdl.deallocate_all().sql == "DEALLOCATE ALL"
    bad_frames: tuple[dict[str, Any], ...] = (
        {"units": "bogus", "start": pgd.enums.FrameBoundKind.CURRENT_ROW},
        {"units": pgd.enums.FrameUnits.ROWS, "start": "bogus_bound"},
        {"units": pgd.enums.FrameUnits.ROWS, "start": (1, "sideways")},
    )
    for kw in bad_frames:
        with pytest.raises((ValueError, TypeError)):
            WindowFrame(**kw)
