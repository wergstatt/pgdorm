"""Unit tests for ShapeHash discrimination and compiler boundary validation."""

import importlib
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


def test_ddl_partition_index_table_and_grant_validation() -> None:
    ddl_cls = CompiledDdl
    validate_mod = importlib.import_module("pgdorm.query._compile._ddl_validate")
    ok_part = ddl_cls.create_partition(
        "public", "events", "events_p1", for_values="FROM ('a''b') TO ('c')"
    )
    assert "FOR VALUES FROM ('a''b') TO ('c')" in ok_part.sql
    default_part = ddl_cls.create_partition("public", "events", "events_def", is_default=True)
    assert "DEFAULT" in default_part.sql

    with pytest.raises(ValueError, match="for_values"):
        ddl_cls.create_partition("public", "events", "events_missing")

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
            ddl_cls.create_partition("public", "events", "events_bad", for_values=bad_fv)

    with pytest.raises(ValueError, match=r"opclass|operator class"):
        ddl_cls.create_index(
            ResolvedIndex(
                name="ix_room",
                columns=("room_id",),
                opclasses=("gist_trgm_ops; DROP TABLE x",),
            ),
            schema="public",
            table="room",
        )
    with pytest.raises(ValueError, match="SIDEWAYS"):
        ddl_cls.create_index(
            ResolvedIndex(
                name="ix_room",
                columns=("room_id",),
                column_orders=("SIDEWAYS",),
            ),
            schema="public",
            table="room",
        )
    with pytest.raises(ValueError, match="MAGIC"):
        validate_mod.validate_partition_strategy("MAGIC")
    with pytest.raises(ValueError, match="EXPLODE"):
        ddl_cls.create_table(
            TableIrSpec(
                schema="public",
                name="demo",
                columns=(),
                foreign_keys=(
                    ResolvedForeignKey(
                        name="fk_bad",
                        columns=("room_id",),
                        ref_schema="public",
                        ref_table="room",
                        ref_columns=("room_id",),
                        on_delete="EXPLODE",
                    ),
                ),
            )
        )


def test_pg_type_and_expr_param_validation() -> None:
    t_int4 = PgType.parse("int4")
    assert t_int4.sql == "INTEGER"
    assert t_int4.canonical == "integer"
    assert t_int4.oid == 23
    assert "INTEGER" in repr(t_int4)

    for mr_name, exp_oid, exp_arr_oid in (
        ("int4multirange", 4451, 6150),
        ("nummultirange", 4532, 6151),
        ("tsmultirange", 4533, 6152),
        ("tstzmultirange", 4534, 6153),
        ("datemultirange", 4535, 6155),
        ("int8multirange", 4536, 6157),
    ):
        parsed = PgType.parse(mr_name)
        assert parsed.oid == exp_oid
        assert parsed.sql == mr_name.upper()
        assert PgType.parse(f"{mr_name}[]").oid == exp_arr_oid

    with pytest.raises(TypeError, match="custom"):
        PgType.parse("custom:INT); DROP TABLE x")
    with pytest.raises(TypeError, match="bool"):
        pgd.compile(pgd.select_expr(pgd.lit(True, pg_type="int4")))
    with pytest.raises(TypeError, match=r"naive datetime\.time|time"):
        pgd.compile(pgd.select_expr(pgd.lit(time(12, 0, tzinfo=UTC), pg_type="time")))
    with pytest.raises(TypeError, match="PgInfinity"):
        pgd.compile(pgd.select_expr(pgd.lit(pgd.enums.PgInfinity.POSITIVE, pg_type="text")))
    with pytest.raises(TypeError, match="PgInfinity"):
        pgd.compile(pgd.select_expr(pgd.lit(pgd.enums.PgInfinity.NEGATIVE, pg_type="text")))

    _ = pgd.compile(pgd.select_expr(pgd.lit(ip_network("10.0.0.0/8"), pg_type="cidr")))
    _ = pgd.compile(pgd.select_expr(pgd.lit(ip_network("2001:db8::/32"), pg_type="inet")))
    _ = pgd.compile(pgd.select_expr(pgd.lit("10.0.0.1/24", pg_type="cidr")))
    _ = pgd.compile(pgd.select_expr(pgd.lit("2001:db8::/32", pg_type="cidr")))
    _ = pgd.compile(pgd.select_expr(pgd.lit("2001:db8::1/64", pg_type="inet")))

    non_select = CompiledDdl.drop_index("public", "ix_room")
    assert "DROP INDEX" in non_select.sql


def test_expr_ddl_and_window_error_paths() -> None:
    assert CompiledDdl.deallocate_all().sql == "DEALLOCATE ALL"

    bad_any: Any = "NOT_A_FIELD"
    with pytest.raises((ValueError, TypeError)):
        Guest.email.collate("")
    with pytest.raises((ValueError, TypeError)):
        pgd.extract(bad_any, Guest.created_at)

    bad_stmt: Any = pgd.delete(Guest).where(Guest.guest_id == 1)
    with pytest.raises((ValueError, TypeError)):
        pgd.exists(bad_stmt)
    with pytest.raises((ValueError, TypeError)):
        pgd.in_subquery(Guest.guest_id, bad_stmt)
    with pytest.raises((ValueError, TypeError)):
        pgd.subquery(bad_stmt)

    bad_units: Any = "bogus"
    bad_bound: Any = "bogus_bound"
    bad_dir: Any = (1, "sideways")
    with pytest.raises((ValueError, TypeError)):
        WindowFrame(units=bad_units, start=pgd.enums.FrameBoundKind.CURRENT_ROW)
    with pytest.raises((ValueError, TypeError)):
        WindowFrame(units=pgd.enums.FrameUnits.ROWS, start=bad_bound)
    with pytest.raises((ValueError, TypeError)):
        WindowFrame(units=pgd.enums.FrameUnits.ROWS, start=bad_dir)
