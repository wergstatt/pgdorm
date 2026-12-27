"""Unit tests for ShapeHash discrimination and compiler boundary validation."""

from dataclasses import dataclass, field
from datetime import UTC, time
from ipaddress import ip_network
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.model import PgType, WindowFrame
from pgdorm.query._internal import CompiledDdl
from tests.test_support.dorm import Guest


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexSpec:
    schema: str = "public"
    table: str = "room"
    name: str = "ix_room"
    columns: list[str] = field(default_factory=lambda: ["room_id"])
    unique: bool = False
    nulls_not_distinct: bool = False
    concurrently: bool = False
    where_sql: str | None = None
    column_orders: list[str] | None = None
    using: str | None = None
    opclasses: tuple[str | None, ...] = ()
    exprs: list[str | None] = field(default_factory=list)


@dataclass(frozen=True, kw_only=True, slots=True)
class _PartitionSpec:
    strategy: str
    columns: list[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class _FkSpec:
    name: str = "fk_bad"
    columns: list[str] = field(default_factory=lambda: ["room_id"])
    ref_schema: str | None = "public"
    ref_table: str = "room"
    ref_columns: list[str] = field(default_factory=lambda: ["room_id"])
    on_delete: str | None = None
    on_delete_columns: list[str] = field(default_factory=list)
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class _CreateTableSpec:
    schema: str = "public"
    name: str = "demo"
    columns: list[object] = field(default_factory=list)
    pk_columns: list[str] = field(default_factory=list)
    uniques: list[object] = field(default_factory=list)
    temporals: list[object] = field(default_factory=list)
    fks: list[_FkSpec] = field(default_factory=list)
    checks: list[object] = field(default_factory=list)
    partition_by: _PartitionSpec | None = None


def test_shape_hash_distinguishes_distinct_custom_pg_types() -> None:
    q_citext = pgd.compile(pgd.select_expr(pgd.lit("a", pg_type="custom:citext")))
    q_ltree = pgd.compile(pgd.select_expr(pgd.lit("a", pg_type="custom:ltree")))
    assert q_citext.shape_hash != q_ltree.shape_hash


def test_ddl_partition_index_table_and_grant_validation() -> None:
    ddl_cls = CompiledDdl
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
        ddl_cls.create_index(_IndexSpec(opclasses=("gist_trgm_ops; DROP TABLE x",)))
    with pytest.raises(ValueError, match="SIDEWAYS"):
        ddl_cls.create_index(_IndexSpec(column_orders=["SIDEWAYS"]))
    with pytest.raises(ValueError, match="MAGIC"):
        ddl_cls.create_table(
            _CreateTableSpec(partition_by=_PartitionSpec(strategy="MAGIC", columns=["id"]))
        )
    with pytest.raises(ValueError, match="EXPLODE"):
        ddl_cls.create_table(_CreateTableSpec(fks=[_FkSpec(on_delete="EXPLODE")]))


def test_pg_type_and_expr_param_validation() -> None:
    t_int4 = PgType.parse("int4")
    assert t_int4.sql == "INTEGER"
    assert t_int4.canonical == "integer"
    assert t_int4.oid == 23
    assert "INTEGER" in repr(t_int4)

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
