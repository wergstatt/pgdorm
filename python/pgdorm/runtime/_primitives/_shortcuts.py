"""Shared compiled shortcut builders for `get`, `exists`, `scalar`, `insert`, and `update`.

Routing executors (`Pool`/`ReadPool`/`Transaction`/`ReadTransaction`) and pipelines
(`Pipeline`/`ReadPipeline`) through one builder per operation preserves 1-RTT template
caching and keeps `--pgdorm-sql-cov-source=pgdorm` attribution on a single statement site.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from typing import overload
from uuid import UUID
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery, RustExpr, ddl_as_query
from pgdorm.model import ColBase, Create, Expr, PartitionBounds, Patch, QueryBuildError, Table
from pgdorm.query import Delete, Returning, Select, select_expr
from pgdorm.query import delete as build_delete
from pgdorm.query import exists as pg_exists
from pgdorm.query import insert as build_insert
from pgdorm.query import select as build_select
from pgdorm.query import update as build_update
from pgdorm.query._internal import compile_create_partition, compile_statement

# Scalar PK value types for single-column PK updates (excludes Table/dataclass DTOs).
# fmt: off
type PgKeyValue = (
    bool | int | float | str | bytes | bytearray | UUID | date | time | datetime | timedelta
    | Decimal | IPv4Address | IPv6Address | IPv4Interface | IPv6Interface
    | IPv4Network | IPv6Network | Enum
)
# fmt: on

_COL_TEMPLATE_CACHE: WeakKeyDictionary[
    type[Table],
    dict[tuple[str, str, str | None], tuple[ColBase, Select[object], RustCompiledQuery]],
] = WeakKeyDictionary()


def _col_eq_param(col: ColBase, value: object) -> Expr[bool]:
    return Expr(
        RustExpr.binary(
            col._rust_col(),
            "=",
            RustExpr.param(col._bind_value(value), col.rust_pg_type),
        ).with_origin("shortcut_pk_match")
    )


def _require_single_pk_col(table: type[Table], *, op: str) -> ColBase:
    if not (isinstance(table, type) and issubclass(table, Table)) or table.__pg_abstract__:
        raise QueryBuildError(f"{op} requires a concrete pg.Table class, got {table!r}")
    pk_cols = [c for c in table.__pg_columns__.values() if c.primary_key]
    if len(pk_cols) != 1:
        raise QueryBuildError(
            f"{table.__name__} has {len(pk_cols)} primary key columns; "
            f"{op} requires a single-column primary key"
        )
    return pk_cols[0]


def validate_lookup_col(col: ColBase, *, op: str, require_unique: bool) -> type[Table]:
    if col.table_alias is not None:
        raise QueryBuildError(
            f"{op} does not support aliased columns; pass an unaliased Table.column"
        )
    owner = col.owner
    if not (isinstance(owner, type) and issubclass(owner, Table)) or owner.__pg_abstract__:
        raise QueryBuildError(
            f"{op} requires a concrete pg.Table column, got {owner.__name__}.{col.name}"
        )
    if require_unique:
        is_single_pk = owner.__pg_pk_order__ == (col.name,)
        is_single_uq = col.unique or any(
            uq.columns == (col.name,) for uq in owner.__pg_resolved_uniques__
        )
        if not (is_single_pk or is_single_uq):
            raise QueryBuildError(
                f"{owner.__name__}.{col.name} is not a single-column primary key or UNIQUE "
                f"column; use select({owner.__name__}).where(...) instead"
            )
    return owner


def _lookup_col_template(
    kind: str,
    table: type[Table],
    col: ColBase,
    search_path: str | None,
) -> tuple[ColBase, Select[object], RustCompiledQuery]:
    per_table = _COL_TEMPLATE_CACHE.setdefault(table, {})
    key = (kind, col.name, search_path)
    entry = per_table.get(key)
    if entry is None:
        slot_name = "pk" if kind == "get" else "k"
        pred: Expr[bool] = Expr(
            RustExpr.binary(col._rust_col(), "=", RustExpr.param_slot(slot_name, col.rust_pg_type))
        )
        base = build_select(table).where(pred)
        stmt: Select[object] = base if kind == "get" else select_expr(pg_exists(base))
        entry = (col, stmt, compile_statement(stmt, search_path=search_path))
        per_table[key] = entry
    return entry


def get_pk_template[T: Table](
    table: type[T], search_path: str | None
) -> tuple[ColBase, Select[object], RustCompiledQuery]:
    pk_col = _require_single_pk_col(table, op="get()")
    return _lookup_col_template("get", table, pk_col, search_path)


def prepare_get_query(
    target: type[Table] | ColBase, value: object, *, search_path: str | None
) -> tuple[type[Table], Select[object], RustCompiledQuery]:
    if isinstance(target, ColBase):
        table = validate_lookup_col(target, op="get()", require_unique=True)
        if value is None:
            raise QueryBuildError(f"get({table.__name__}.{target.name}, ...) cannot look up NULL")
        col, stmt, tmpl = _lookup_col_template("get", table, target, search_path)
    else:
        table = target
        col, stmt, tmpl = get_pk_template(table, search_path)
        if value is None:
            raise QueryBuildError(f"get({table.__name__}, ...) cannot look up NULL")
    return table, stmt, tmpl.bind_slots({"pk": col._bind_value(value)})


def prepare_exists_query(
    target: Select[object] | type[Table] | ColBase,
    value: object,
    *,
    has_value: bool,
    search_path: str | None,
) -> tuple[Select[object], RustCompiledQuery]:
    if isinstance(target, Select):
        if has_value:
            raise QueryBuildError("exists(Select) does not accept a second argument")
        stmt: Select[object] = select_expr(pg_exists(target))
        return stmt, compile_statement(stmt, search_path=search_path)
    if not has_value:
        raise QueryBuildError(
            "exists(Table, pk_value) and exists(Table.col, value) require a lookup value"
        )
    if isinstance(target, ColBase):
        table = validate_lookup_col(target, op="exists()", require_unique=False)
        if value is None:
            raise QueryBuildError(
                f"exists({table.__name__}.{target.name}, ...) cannot look up NULL"
            )
        col, stmt, tmpl = _lookup_col_template("exists", table, target, search_path)
        return stmt, tmpl.bind_slots({"k": col._bind_value(value)})
    col = _require_single_pk_col(target, op="exists()")
    if value is None:
        raise QueryBuildError(f"exists({target.__name__}, ...) cannot look up NULL")
    _, stmt, tmpl = _lookup_col_template("exists", target, col, search_path)
    return stmt, tmpl.bind_slots({"k": col._bind_value(value)})


def scalar_shape_error(row: object) -> QueryBuildError:
    detail = f"tuple of length {len(row)}" if isinstance(row, tuple) else type(row).__name__
    return QueryBuildError(
        f"scalar() requires a single-column query returning a 1-tuple, got {detail}"
    )


def unwrap_scalar_row(row: object) -> object:
    if not isinstance(row, tuple) or len(row) != 1:
        raise scalar_shape_error(row)
    return row[0]


@overload
def build_insert_stmt[T: Table](
    row: T | Create[T], *, into: None = None, tag: str | None = None
) -> Returning[T]: ...


@overload
def build_insert_stmt[T: Table, OutT](
    row: T | Create[T], *, into: type[OutT], tag: str | None = None
) -> Returning[OutT]: ...


@overload
def build_insert_stmt[T: Table, OutT](
    row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
) -> Returning[T] | Returning[OutT]: ...


def build_insert_stmt[T: Table, OutT](
    row: T | Create[T], *, into: type[OutT] | None = None, tag: str | None = None
) -> Returning[T] | Returning[OutT]:
    tbl: type[T] = row.target if isinstance(row, Create) else type(row)
    stmt: Returning[T] | Returning[OutT] = build_insert(tbl).values(row).returning(tbl)
    if into is not None:
        stmt = stmt.into(into)
    if tag is not None:
        stmt = stmt.tag(tag)
    return stmt


def _update_pred_for_key[T: Table](
    key: object, patch: Patch[T], by: ColBase | None
) -> tuple[type[T], Expr[bool]]:
    tbl = patch.target
    if key is None:
        raise QueryBuildError(f"update({tbl.__name__}, ...) key cannot be None")
    if by is None:
        key_col = _require_single_pk_col(tbl, op="update(key, patch)")
    else:
        if not isinstance(by, ColBase):
            raise QueryBuildError(
                f"update(..., by=...) expects a Table column, got {type(by).__name__}"
            )
        owner = validate_lookup_col(by, op="update(..., by=...)", require_unique=True)
        if owner is not tbl:
            raise QueryBuildError(
                f"update(..., by={owner.__name__}.{by.name}) does not belong to "
                f"patch target {tbl.__name__}"
            )
        key_col = by
    return tbl, _col_eq_param(key_col, key)


def _pk_pred_for_instance(instance: Table, tbl: type[Table], *, op: str) -> Expr[bool]:
    pk_order = tbl.__pg_pk_order__
    if not pk_order:
        raise QueryBuildError(f"{tbl.__name__} has no primary key; cannot use {op}(instance, ...)")
    pred: Expr[bool] | None = None
    for pk_name in pk_order:
        pk_col = tbl.__pg_columns__[pk_name]
        val = getattr(instance, pk_col.slot_name)
        col_idx = tbl.__pg_column_order__.index(pk_name)
        if val is None or bool((instance._pg_omitted_mask >> col_idx) & 1):
            raise QueryBuildError(
                f"Cannot {op} {tbl.__name__} instance with unset primary key {pk_name!r}"
            )
        eq_expr = _col_eq_param(pk_col, val)
        pred = eq_expr if pred is None else (pred & eq_expr)
    assert pred is not None
    return pred


def _update_pred_for_instance(
    instance: Table, patch: Patch[Table], by: ColBase | None
) -> tuple[type[Table], Patch[Table], Expr[bool]]:
    if by is not None:
        raise QueryBuildError(
            "update(instance, patch) does not accept by=; pass update(key, patch, by=...) instead"
        )
    tbl = patch.target
    if not isinstance(instance, tbl):
        raise QueryBuildError(
            f"update(instance, patch) table mismatch: instance is {type(instance).__name__}, "
            f"patch targets {tbl.__name__}"
        )
    return tbl, patch, _pk_pred_for_instance(instance, tbl, op="update")


def _finalize_update_stmt[T: Table](
    tbl: type[T],
    patch: Patch[T],
    pred: Expr[bool],
    *,
    into: type[object] | None,
    tag: str | None,
) -> Returning[object]:
    stmt: Returning[object] = (
        replace(build_update(tbl), _origin="shortcut_update_by_pk")
        .patch(patch)
        .where(pred)
        .returning(tbl)
    )
    if into is not None:
        stmt = stmt.into(into)
    if tag is not None:
        stmt = stmt.tag(tag)
    return stmt


def build_update_stmt(
    target: object,
    patch: object,
    *,
    by: ColBase | None = None,
    into: type[object] | None = None,
    tag: str | None = None,
) -> Returning[object]:
    if not isinstance(patch, Patch):
        if isinstance(target, Patch):
            raise QueryBuildError(
                "update() expects (target, patch) — pass update(key, patch, by=...) or "
                "update(instance, patch) instead of update(patch, key)"
            )
        raise QueryBuildError(
            f"update(target, patch) expects a Patch as second argument, got {type(patch).__name__}"
        )
    if isinstance(target, Table):
        tbl_i, patch_i, pred_i = _update_pred_for_instance(target, patch, by)
        return _finalize_update_stmt(tbl_i, patch_i, pred_i, into=into, tag=tag)
    tbl_p, pred_p = _update_pred_for_key(target, patch, by)
    return _finalize_update_stmt(tbl_p, patch, pred_p, into=into, tag=tag)


def _delete_target_pred(
    target: object, value: object, *, has_value: bool
) -> tuple[type[Table], Expr[bool]]:
    if isinstance(target, Table):
        if has_value:
            raise QueryBuildError("delete(instance) does not accept a second positional argument")
        tbl = type(target)
        return tbl, _pk_pred_for_instance(target, tbl, op="delete")
    if isinstance(target, ColBase):
        owner = validate_lookup_col(target, op="delete()", require_unique=True)
        if not has_value or value is None:
            raise QueryBuildError(
                f"delete({owner.__name__}.{target.name}, value) requires a non-None value"
            )
        return owner, _col_eq_param(target, value)
    if isinstance(target, type) and issubclass(target, Table):
        pk_col = _require_single_pk_col(target, op="delete()")
        if not has_value or value is None:
            raise QueryBuildError(f"delete({target.__name__}, pk_value) requires a non-None key")
        return target, _col_eq_param(pk_col, value)
    raise QueryBuildError(
        f"delete() expects a Table instance, Table class, or unique Table column, got {target!r}"
    )


def build_delete_stmt(
    target: object,
    value: object,
    *,
    has_value: bool,
    into: type[object] | None = None,
    tag: str | None = None,
) -> Delete[Table] | Returning[object]:
    tbl, pred = _delete_target_pred(target, value, has_value=has_value)
    stmt = build_delete(tbl).where(pred)
    if into is not None:
        ret_stmt: Returning[object] = stmt.returning(tbl)
        if into is not tbl:
            ret_stmt = ret_stmt.into(into)
        return ret_stmt.tag(tag) if tag is not None else ret_stmt
    return stmt.tag(tag) if tag is not None else stmt


def compile_create_partitions_batch(
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    if_not_exists: bool = True,
    search_path: str | None = None,
) -> tuple[list[RustCompiledQuery], list[str]]:
    """Compile multiple `CREATE TABLE ... PARTITION OF` statements for 1-RTT execution."""
    ddls: list[RustCompiledDdl] = [
        compile_create_partition(
            parent,
            name=name,
            bounds=bounds,
            if_not_exists=if_not_exists,
            search_path=search_path,
        )
        for name, bounds in specs
    ]
    return [ddl_as_query(ddl) for ddl in ddls], [ddl.sql for ddl in ddls]
