from collections.abc import Sequence
from typing import assert_never
from weakref import WeakKeyDictionary

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.enums import JsonMode, _require_enum
from pgdorm.model import (
    ColBase,
    Expr,
    MultipleResultsError,
    NoResultError,
    QueryBuildError,
    Table,
)
from pgdorm.query import compile_statement
from pgdorm.query import select as build_select

_GET_TEMPLATE_CACHE: WeakKeyDictionary[
    type[Table], tuple[ColBase, dict[str | None, RustCompiledQuery]]
] = WeakKeyDictionary()


def get_pk_template[T: Table](
    table: type[T], search_path: str | None
) -> tuple[ColBase, RustCompiledQuery]:
    entry = _GET_TEMPLATE_CACHE.get(table)
    if entry is None:
        pk_cols = [c for c in table.__pg_columns__.values() if c.primary_key]
        if len(pk_cols) != 1:
            raise QueryBuildError(
                f"{table.__name__} has {len(pk_cols)} primary key columns; "
                "get() requires a single-column primary key"
            )
        entry = (pk_cols[0], {})
        _GET_TEMPLATE_CACHE[table] = entry
    pk_col, by_schema = entry
    tmpl = by_schema.get(search_path)
    if tmpl is None:
        pred: Expr[bool] = Expr(
            RustExpr.binary(pk_col._rust_col(), "=", RustExpr.param_slot("pk", pk_col.rust_pg_type))
        )
        tmpl = compile_statement(build_select(table).where(pred), search_path=search_path)
        by_schema[search_path] = tmpl
    return pk_col, tmpl


def pick_one[R](rows: Sequence[R]) -> R:
    if not rows:
        raise NoResultError("Expected exactly 1 row, got 0")
    if len(rows) > 1:
        raise MultipleResultsError(f"Expected exactly 1 row, got {len(rows)}")
    return rows[0]


def prepare_json_query(
    compiled: RustCompiledQuery, *, single_object: bool, mode: JsonMode
) -> tuple[RustCompiledQuery, bool]:
    _require_enum(mode, JsonMode, param="mode")
    match mode:
        case JsonMode.CLIENT:
            return compiled, False
        case JsonMode.SERVER:
            try:
                return compiled.wrap_server_json(single_object), True
            except ValueError as exc:
                raise QueryBuildError(str(exc)) from exc
        case _:
            assert_never(mode)


def translate_json_lookup_error(exc: LookupError) -> NoResultError | MultipleResultsError:
    msg = str(exc)
    if "got 0" in msg:
        return NoResultError(msg)
    return MultipleResultsError(msg)


def validate_retry_args(max_attempts: int, base_delay: float, max_delay: float) -> None:
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    if base_delay < 0 or max_delay < 0:
        raise ValueError("base_delay and max_delay must be >= 0")
