"""Constant-shape `pg.update_many()` lowering onto `Update.from_(UnnestSource)`."""

from collections.abc import Mapping, Sequence
from typing import Literal, overload

from pgdorm._pgdorm import RustExpr
from pgdorm.model import (
    ColBase,
    Expr,
    PgValue,
    QueryBuildError,
    Table,
    and_,
)
from pgdorm.query._ast._dml_insert_update import Update
from pgdorm.query._clauses import (
    JoinLintError,
    UnnestSource,
    ensure_not_bare_sti_root,
    ensure_writable,
)

_UNNEST_ALIAS = "_u"


def _resolve_table_col(table: type[Table], raw: object, *, param: str) -> ColBase:
    if isinstance(raw, str):
        raise TypeError(
            f"update_many({param}=...) requires typed Col descriptors "
            f"(e.g. {table.__name__}.{raw}), not raw strings"
        )
    if not isinstance(raw, ColBase):
        raise TypeError(
            f"update_many({param}=...) expects Col descriptors, got {type(raw).__name__}"
        )
    if raw.table_alias is not None:
        raise QueryBuildError(
            f"update_many({param}=...) does not accept aliased columns "
            f"({raw.table_alias}.{raw.name})"
        )
    if (
        raw.name not in table.__pg_columns__
        or not isinstance(raw.owner, type)
        or not issubclass(table, raw.owner)
    ):
        raise QueryBuildError(
            f"Column {raw.owner.__name__}.{raw.name} does not belong to {table.__name__}"
        )
    col = table.__pg_columns__[raw.name]
    if col.pg_type.endswith("[]"):
        raise QueryBuildError(
            f"update_many() cannot bind array column {table.__name__}.{col.name} ({col.pg_type}) "
            "via UNNEST because PostgreSQL UNNEST flattens nested arrays; "
            "use tx.stage(...) + pg.merge(...) or pg.update(...) instead"
        )
    return col


def _resolve_key_cols(
    table: type[Table], key: ColBase | Sequence[ColBase] | None
) -> tuple[ColBase, ...]:
    if key is None:
        if not table.__pg_pk_order__:
            raise QueryBuildError(
                f"update_many() requires key=... because {table.__name__} has no primary key"
            )
        return tuple(
            _resolve_table_col(table, table.__pg_columns__[n], param="key")
            for n in table.__pg_pk_order__
        )
    raw_items: Sequence[object] = (key,) if isinstance(key, ColBase) else key
    if isinstance(raw_items, (str, bytes, bytearray)) or not isinstance(raw_items, Sequence):
        raise TypeError(
            f"update_many(key=...) expects a Col or sequence of Cols, got {type(key).__name__}"
        )
    if not raw_items:
        raise QueryBuildError("update_many(key=...) requires at least one key column")
    resolved: list[ColBase] = []
    seen: set[str] = set()
    for item in raw_items:
        col = _resolve_table_col(table, item, param="key")
        if col.name in seen:
            raise QueryBuildError(f"Duplicate column {col.name!r} in update_many(key=...)")
        seen.add(col.name)
        resolved.append(col)
    key_names = tuple(c.name for c in resolved)
    is_pk = key_names == table.__pg_pk_order__
    is_unique = (len(resolved) == 1 and resolved[0].unique) or any(
        uq.columns == key_names for uq in table.__pg_resolved_uniques__
    )
    if not (is_pk or is_unique):
        raise JoinLintError(
            f"update_many() key {key_names} on {table.__name__} is not a primary key or "
            "UNIQUE constraint"
        )
    return tuple(resolved)


def _resolve_field_cols(
    table: type[Table], fields: Sequence[ColBase], *, key_names: frozenset[str]
) -> tuple[ColBase, ...]:
    if isinstance(fields, (str, bytes, bytearray)) or not isinstance(fields, Sequence):
        raise TypeError(
            f"update_many(fields=...) expects a sequence of Col descriptors, "
            f"got {type(fields).__name__}"
        )
    if not fields:
        raise QueryBuildError("update_many(fields=...) requires at least one column to update")
    resolved: list[ColBase] = []
    seen: set[str] = set()
    for item in fields:
        col = _resolve_table_col(table, item, param="fields")
        if col.name in key_names:
            raise QueryBuildError(
                f"update_many() cannot update join key column {table.__name__}.{col.name}"
            )
        if col.name not in seen:
            seen.add(col.name)
            resolved.append(col)
    return tuple(resolved)


def _extract_row_value(
    table: type[Table],
    row: object,
    col: ColBase,
    *,
    by_name: bool,
    is_key: bool,
) -> PgValue:
    if by_name and isinstance(row, Mapping):
        if col.name not in row:
            raise QueryBuildError(
                f"update_many(by_name=True) row is missing required key/field {col.name!r}"
            )
        raw_val = row[col.name]
    else:
        try:
            raw_val = getattr(row, col.name)
        except AttributeError as exc:
            raise QueryBuildError(
                f"update_many() row is missing attribute {col.name!r} for {table.__name__}"
            ) from exc
    if raw_val is None and (is_key or not col.nullable):
        role = "key" if is_key else "non-nullable"
        raise QueryBuildError(
            f"update_many() received None for {role} column {table.__name__}.{col.name}"
        )
    return col._bind_value(raw_val)


def _validate_rows[T: Table](
    table: type[T], rows: Sequence[object], *, by_name: bool
) -> tuple[object, ...]:
    if isinstance(rows, (str, bytes, bytearray)) or not isinstance(rows, Sequence):
        raise TypeError(f"update_many() expects a sequence of rows, got {type(rows).__name__}")
    materialized = tuple(rows)
    if not materialized:
        raise QueryBuildError("update_many() requires at least one row to update")
    if not by_name:
        for row in materialized:
            if not isinstance(row, table):
                raise TypeError(
                    f"update_many({table.__name__}, ...) expects {table.__name__} instances "
                    f"(or pass by_name=True), got {type(row).__name__}"
                )
            ensure_not_bare_sti_root(row)
    return materialized


def _build_update_many[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None,
    by_name: bool,
) -> Update[T]:
    ensure_writable(table, "UPDATE")
    row_tuple = _validate_rows(table, rows, by_name=by_name)
    key_cols = _resolve_key_cols(table, key)
    key_names = frozenset(c.name for c in key_cols)
    field_cols = _resolve_field_cols(table, fields, key_names=key_names)
    all_cols = (*key_cols, *field_cols)
    col_arrays = tuple(
        tuple(
            _extract_row_value(table, row, col, by_name=by_name, is_key=col.name in key_names)
            for row in row_tuple
        )
        for col in all_cols
    )
    src = UnnestSource(
        alias=_UNNEST_ALIAS,
        columns=tuple(c.name for c in all_cols),
        column_types=tuple(c.rust_pg_type for c in all_cols),
        column_arrays=col_arrays,
    )
    eq_preds = [
        Expr[bool](RustExpr.binary(k_col._rust_col(), "=", src._named_col(k_col.name)._rust))
        for k_col in key_cols
    ]
    pred = and_(eq_preds[0], *eq_preds[1:])
    set_map = {f_col.name: src._named_col(f_col.name) for f_col in field_cols}
    return Update(_table=table).from_(src).where(pred).set(**set_map)


@overload
def update_many[T: Table](
    table: type[T],
    rows: Sequence[T],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: Literal[False] = False,
) -> Update[T]: ...


@overload
def update_many[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: Literal[True],
) -> Update[T]: ...


def update_many[T: Table](
    table: type[T],
    rows: Sequence[object],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: bool = False,
) -> Update[T]:
    """Build a constant-shape `UPDATE ... FROM UNNEST(...)` statement for bulk per-row updates.

    Automatically enforces `Table.__default_filter__`, re-stamps `pg.updated_at()` columns
    (honoring `ignore=`), and supports `.returning(...)`. Note that PostgreSQL `UPDATE ...
    RETURNING` yields rows in unspecified physical order.
    """
    return _build_update_many(table, rows, fields=fields, key=key, by_name=by_name)
