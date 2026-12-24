"""Unit tests for ShapeHash discrimination and Rust FFI boundary validation."""

from dataclasses import dataclass, field
from datetime import UTC, time
from ipaddress import ip_network
from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.query._internal import compile_statement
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


def test_ffi_ddl_partition_index_table_and_grant_validation() -> None:
    ddl_cls = pgd._pgdorm.RustCompiledDdl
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

    with pytest.raises(ValueError, match="operator class"):
        ddl_cls.create_index(
            _IndexSpec(opclasses=("gist_trgm_ops; DROP TABLE x",))  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValueError, match="SIDEWAYS"):
        ddl_cls.create_index(
            _IndexSpec(column_orders=["SIDEWAYS"])  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValueError, match="MAGIC"):
        ddl_cls.create_table(
            _CreateTableSpec(partition_by=_PartitionSpec(strategy="MAGIC", columns=["id"]))  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(ValueError, match="EXPLODE"):
        ddl_cls.create_table(
            _CreateTableSpec(fks=[_FkSpec(on_delete="EXPLODE")])  # ty: ignore[invalid-argument-type]
        )


def test_ffi_pg_type_and_expr_param_validation() -> None:
    pg_type_cls = pgd._pgdorm.RustPgType
    expr_cls = pgd._pgdorm.RustExpr
    ddl_cls = pgd._pgdorm.RustCompiledDdl
    t_int4 = pg_type_cls.parse("int4")
    assert t_int4.sql == "INTEGER"
    assert t_int4.canonical == "integer"
    assert t_int4.oid == 23
    assert "INTEGER" in repr(t_int4)

    with pytest.raises(TypeError, match="custom"):
        pg_type_cls.parse("custom:INT); DROP TABLE x")
    with pytest.raises(TypeError, match="boolean"):
        expr_cls.param(True, "int4")
    with pytest.raises(TypeError, match=r"naive datetime\.time"):
        expr_cls.param(time(12, 0, tzinfo=UTC), "time")
    with pytest.raises(TypeError, match="PgInfinity"):
        expr_cls.param(pgd.enums.PgInfinity.POSITIVE, "text")
    with pytest.raises(TypeError, match="PgInfinity"):
        expr_cls.param(pgd.enums.PgInfinity.NEGATIVE, "text")

    _ = expr_cls.param(ip_network("10.0.0.0/8"), "cidr")
    _ = expr_cls.param(ip_network("2001:db8::/32"), "inet")
    _ = expr_cls.param("10.0.0.1/24", "cidr")
    _ = expr_cls.param("2001:db8::/32", "cidr")
    _ = expr_cls.param("2001:db8::1/64", "inet")

    c1 = expr_cls.column("a")
    c2 = expr_cls.column("b")
    with pytest.raises(ValueError, match="unknown BinOp"):
        expr_cls.binary(c1, "INVALID_OP", c2)  # ty: ignore[invalid-argument-type]
    non_select = ddl_cls.drop_index("public", "ix_room")
    assert "DROP INDEX" in non_select.sql


def test_ffi_expr_ddl_and_set_op_error_paths() -> None:
    expr_any: Any = pgd._pgdorm.RustExpr
    query_any: Any = pgd._pgdorm.RustCompiledQuery
    ddl_cls = pgd._pgdorm.RustCompiledDdl

    c1 = expr_any.column("a", "t")
    fn_expr = expr_any.func("lower", [c1])
    assert fn_expr.referenced_functions() == ["lower"]
    assert fn_expr.referenced_columns() == ["a"]
    assert fn_expr.referenced_tables() == ["t"]

    assert ddl_cls.deallocate_all().sql == "DEALLOCATE ALL"
    non_sel_q = pgd._pgdorm.ddl_as_query(ddl_cls.deallocate_all())
    sel_q = compile_statement(pgd.select(Guest).columns(Guest.guest_id))

    with pytest.raises(ValueError, match="collation"):
        expr_any.collate(c1, "")
    with pytest.raises(ValueError, match="EXTRACT"):
        expr_any.extract("NOT_A_FIELD", c1)
    with pytest.raises(ValueError, match="SELECT"):
        expr_any.exists(non_sel_q, False)
    with pytest.raises(ValueError, match="SELECT"):
        expr_any.in_subquery(c1, non_sel_q, False)
    with pytest.raises(ValueError, match="SELECT"):
        expr_any.scalar_subquery(non_sel_q)

    with pytest.raises(ValueError, match="unknown set op"):
        query_any.compile_set_op("bogus", sel_q, sel_q)
    with pytest.raises(ValueError, match="left operand"):
        query_any.compile_set_op("union", non_sel_q, sel_q)
    with pytest.raises(ValueError, match="right operand"):
        query_any.compile_set_op("union", sel_q, non_sel_q)

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadFrame:
        units: str
        start: object
        end: object = None

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadWin:
        partition_by: list[object]
        order_by: list[object]
        frame: _BadFrame
        agg_order_by: list[object]
        within_group: list[object]

    for bad_frame, pat in (
        (_BadFrame(units="bogus", start="current_row"), "unknown window frame units"),
        (_BadFrame(units="rows", start="bogus_bound"), "invalid window frame bound"),
        (_BadFrame(units="rows", start=(1, "sideways")), "invalid window frame offset"),
    ):
        win = _BadWin(
            partition_by=[], order_by=[], frame=bad_frame, agg_order_by=[], within_group=[]
        )
        with pytest.raises(ValueError, match=pat):
            expr_any.func("sum", [c1], window=win)
