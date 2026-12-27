"""Constant-shape bulk `UpdateMany[T]` AST builder."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from pgdorm.model import ColBase, QueryBuildError, Table
from pgdorm.query._ast._dml import Returning, _check_assign_column, _check_writable_table
from pgdorm.query._ast._sources import Executable
from pgdorm.query._clauses import JoinLintError, validate_reason, validate_timeout_ms


@dataclass(frozen=True, kw_only=True, slots=True)
class UpdateMany[T](Executable[T]):
    """Constant-shape bulk `UPDATE ... FROM unnest(...) AS _u(...) WHERE ...` AST."""

    table: type[Table]
    key_cols: tuple[str, ...]
    field_cols: tuple[str, ...]
    col_arrays: tuple[tuple[str, tuple[object, ...]], ...]
    unfiltered_reason: str | None = None
    op_tag: str | None = None
    timeout_ms: int | None = None
    unprobeable_ack_reason: str | None = None

    def unfiltered(self, *, reason: str) -> UpdateMany[T]:
        return replace(self, unfiltered_reason=validate_reason(reason, exc_type=QueryBuildError))

    def returning(self, *items: object) -> Returning[Any]:  # typing-boundary: dynamic projection
        if not items:
            raise QueryBuildError("returning() requires at least one column, table, or expression")
        return Returning(
            stmt=self,
            returning_items=tuple(items),
            op_tag=self.op_tag,
            timeout_ms=self.timeout_ms,
            unprobeable_ack_reason=self.unprobeable_ack_reason,
        )

    def tag(self, op_tag: str) -> UpdateMany[T]:
        if not isinstance(op_tag, str) or not op_tag.strip():
            raise QueryBuildError("tag() requires a non-empty operation name")
        return replace(self, op_tag=op_tag.strip())

    def timeout(self, duration: float | timedelta) -> UpdateMany[T]:
        return replace(self, timeout_ms=validate_timeout_ms(duration))

    def allow_unprobeable(self, *, reason: str) -> UpdateMany[T]:
        return replace(
            self, unprobeable_ack_reason=validate_reason(reason, exc_type=QueryBuildError)
        )


def update_many[T](
    table: type[T],
    rows: Sequence[object],
    *,
    fields: Sequence[ColBase],
    key: ColBase | Sequence[ColBase] | None = None,
    by_name: bool = False,
) -> UpdateMany[T]:
    """Build a constant-shape bulk `UPDATE ... FROM unnest(...)` statement."""
    tbl = _check_writable_table(table, op="UPDATE")
    if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
        raise TypeError("update_many() expects a sequence of rows")
    if not rows:
        raise QueryBuildError("update_many() requires at least one row")
    if not by_name:
        for r in rows:
            if not isinstance(r, tbl):
                raise TypeError(
                    f"update_many() expects {tbl.__name__} instances (or pass by_name=True)"
                )
    key_cols = _resolve_update_many_keys(tbl, key)
    field_cols = _resolve_update_many_fields(tbl, fields, key_cols)
    col_arrays = _extract_update_many_arrays(tbl, rows, key_cols, field_cols, by_name=by_name)
    return UpdateMany(
        table=tbl,
        key_cols=key_cols,
        field_cols=field_cols,
        col_arrays=col_arrays,
    )


def _validate_owned_col(tbl: type[Table], col: object, *, label: str) -> ColBase:
    if isinstance(col, str):
        raise TypeError(f"{label} expects Col descriptors, not raw strings")
    if not isinstance(col, ColBase):
        raise TypeError(f"{label} expects Col descriptors, got {type(col).__name__}")
    if getattr(col, "table_alias", None) is not None:
        raise QueryBuildError("update_many() does not accept aliased columns")
    if getattr(col, "owner", None) is not tbl:
        raise QueryBuildError(f"Column '{col.name}' does not belong to {tbl.__name__}")
    return col


def _normalize_key_seq(key: ColBase | Sequence[ColBase]) -> Sequence[object]:
    if isinstance(key, ColBase):
        return (key,)
    if isinstance(key, Sequence) and not isinstance(key, (str, bytes)):
        if not key:
            raise QueryBuildError("update_many(key=...) requires at least one key column")
        return key
    raise TypeError("update_many(key=...) expects a Col or sequence of Cols")


def _resolve_update_many_keys(
    tbl: type[Table], key: ColBase | Sequence[ColBase] | None
) -> tuple[str, ...]:
    if key is None:
        pk = tuple(getattr(tbl, "__pg_pk_order__", ()))
        if not pk:
            raise QueryBuildError(
                f"Table '{tbl.__name__}' has no primary key; pass key=... explicitly"
            )
        return pk
    names: list[str] = []
    seen: set[str] = set()
    for item in _normalize_key_seq(key):
        col = _validate_owned_col(tbl, item, label="update_many(key=...)")
        if col.name in seen:
            raise QueryBuildError(f"Duplicate column '{col.name}' in update_many(key=...)")
        seen.add(col.name)
        names.append(col.name)
    key_tuple = tuple(names)
    if not _is_unique_key(tbl, key_tuple):
        raise JoinLintError(
            f"update_many(key={key_tuple}) on {tbl.__name__} is not a primary key or UNIQUE "
            "constraint"
        )
    return key_tuple


def _is_unique_key(tbl: type[Table], cols: tuple[str, ...]) -> bool:
    if tuple(getattr(tbl, "__pg_pk_order__", ())) == cols:
        return True
    if len(cols) == 1:
        c_obj = getattr(tbl, "__pg_columns__", {}).get(cols[0])
        if c_obj is not None and getattr(c_obj, "unique", False):
            return True
    return any(
        tuple(getattr(uq, "columns", ())) == cols
        for uq in getattr(tbl, "__pg_resolved_uniques__", ())
    )


def _resolve_update_many_fields(
    tbl: type[Table], fields: Sequence[object], key_cols: tuple[str, ...]
) -> tuple[str, ...]:
    if isinstance(fields, (str, bytes)) or not isinstance(fields, Sequence):
        raise TypeError("update_many(fields=...) expects a sequence of Col descriptors")
    if not fields:
        raise QueryBuildError("update_many(fields=...) requires at least one column")
    key_set = set(key_cols)
    out: list[str] = []
    seen: set[str] = set()
    for item in fields:
        col = _validate_owned_col(tbl, item, label="update_many(fields=...)")
        if col.name in key_set:
            raise QueryBuildError(f"update_many() cannot update join key column '{col.name}'")
        _check_assign_column(tbl, col.name, context="update_many")
        if col.pg_type.endswith("[]"):
            raise QueryBuildError(
                f"update_many() cannot bind array column '{col.name}' via UNNEST "
                "(PG flattens 2D arrays)"
            )
        if col.name not in seen:
            seen.add(col.name)
            out.append(col.name)
    return tuple(out)


def _read_update_many_cell(row: object, cname: str) -> object:
    if isinstance(row, Mapping):
        if cname not in row:
            raise QueryBuildError(f"update_many() row missing required key/field '{cname}'")
        return row[cname]
    if not hasattr(row, cname):
        raise QueryBuildError(f"update_many() row missing attribute '{cname}'")
    return getattr(row, cname)


def _check_update_many_null(
    cname: str, val: object, key_set: set[str], t_cols: Mapping[str, ColBase]
) -> None:
    if val is not None:
        return
    if cname in key_set:
        raise QueryBuildError(f"update_many() received None for key column '{cname}'")
    if not getattr(t_cols[cname], "nullable", True):
        raise QueryBuildError(f"update_many() received None for non-nullable column '{cname}'")


def _extract_update_many_arrays(
    tbl: type[Table],
    rows: Sequence[object],
    key_cols: tuple[str, ...],
    field_cols: tuple[str, ...],
    *,
    by_name: bool,
) -> tuple[tuple[str, tuple[object, ...]], ...]:
    t_cols: Mapping[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    all_cols = (*key_cols, *field_cols)
    key_set = set(key_cols)
    buckets: dict[str, list[object]] = {c: [] for c in all_cols}
    for row in rows:
        for cname in all_cols:
            val = _read_update_many_cell(row, cname)
            _check_update_many_null(cname, val, key_set, t_cols)
            buckets[cname].append(val)
    _ = by_name
    return tuple((c, tuple(buckets[c])) for c in all_cols)
