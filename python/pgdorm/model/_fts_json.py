import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from typing import overload
from uuid import UUID

from pgdorm._pgdorm import RustExpr
from pgdorm.model._expr import Expr, ExprArg, ExprBase
from pgdorm.model._expr_ops import (
    _FUNC_NAME_RE,
    OrderSpec,
    TypedOperand,
    _check_session_safe_func,
    _FuncCallSpec,
    _infer_scalar_pg_type,
    _to_rust_arg,
)
from pgdorm.model._table import Table
from pgdorm.model._table_alias import TableAlias
from pgdorm.model._types import (
    UNSET,
    JsonObject,
    JsonValue,
    PgValue,
    TableRef,
    UnsetType,
    _ModelDumpable,
)

_MAX_JSON_OBJECT_FIELDS = 50


def make_func_expr[R = PgValue](
    name: str,
    args: Sequence[ExprArg],
    *,
    pg_type: str | None = None,
    distinct: bool = False,
    filter_expr: Expr[bool] | None = None,
    agg_order_by: Sequence[OrderSpec] = (),
    within_group: Sequence[OrderSpec] = (),
) -> Expr[R]:
    if not _FUNC_NAME_RE.match(name):
        raise ValueError(
            f"Invalid SQL function name {name!r}: must be a simple or schema-qualified identifier"
        )
    _check_session_safe_func(name, args)
    spec = _FuncCallSpec(
        name=name,
        args=tuple(_to_rust_arg(a) for a in args),
        distinct=distinct,
        filter_expr=filter_expr._rust if filter_expr is not None else None,
        agg_order_by=tuple(agg_order_by) if agg_order_by else None,
        within_group=tuple(within_group) if within_group else None,
    )
    return Expr(spec.to_rust(), pg_type=pg_type, func=spec)


def make_lit_expr[T: PgValue](value: T, *, pg_type: str | None = None) -> Expr[T]:
    ty = pg_type or _infer_scalar_pg_type(value)
    return Expr(RustExpr.param(value, ty), pg_type=ty)


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: TypedOperand[R], pg_type: str | None = None
) -> Expr[R]: ...


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]], else_: UnsetType = UNSET, pg_type: str | None = None
) -> Expr[R | None]: ...


def case(
    *whens: tuple[Expr[bool], ExprArg],
    else_: ExprArg | UnsetType = UNSET,
    pg_type: str | None = None,
) -> ExprBase:
    """Build a typed PostgreSQL `CASE WHEN cond THEN val ... [ELSE ...] END` expression (E2)."""
    if not whens:
        raise ValueError("pg.case(...) requires at least one (condition, result) tuple")
    rust_whens = [(cond._rust, _to_rust_arg(val)) for cond, val in whens]
    rust_else = None if isinstance(else_, UnsetType) else _to_rust_arg(else_)
    return Expr(RustExpr.case(rust_whens, rust_else), pg_type=pg_type)


# typing-boundary: json.dumps default hook accepts arbitrary Pydantic/dataclass/scalar values
def _json_default(obj: object) -> JsonValue:
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, (UUID, Decimal, IPv4Address, IPv6Address, IPv4Interface, IPv6Interface)):
        return str(obj)
    if isinstance(obj, Enum):
        val: object = obj.value
        if val is None or isinstance(val, (bool, int, float, str)):
            return val
        return _json_default(val)
    if isinstance(obj, _ModelDumpable):
        return obj.model_dump(mode="json")
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


# typing-boundary: accepts arbitrary Pydantic models, dataclasses, or JSON-serializable values
def dump_json(obj: object) -> str:
    """Serialize Python values to strict RFC 8259 JSON (rejecting NaN/Infinity, O8)."""
    if isinstance(obj, _ModelDumpable):
        obj = obj.model_dump(mode="json")
    elif is_dataclass(obj) and not isinstance(obj, type):
        obj = asdict(obj)
    return json.dumps(obj, default=_json_default, allow_nan=False)


def json_object(**fields: ExprArg) -> Expr[JsonObject]:
    """Build a PostgreSQL `json_build_object(...)` expression, auto-chunking >50 fields."""
    items = list(fields.items())
    if len(items) <= _MAX_JSON_OBJECT_FIELDS:
        args: list[RustExpr] = []
        for k, v in items:
            args.append(RustExpr.param(k, "text"))
            args.append(_to_rust_arg(v))
        return Expr(RustExpr.func("json_build_object", args), pg_type="json")
    chunks: list[RustExpr] = []
    for i in range(0, len(items), _MAX_JSON_OBJECT_FIELDS):
        chunk_args: list[RustExpr] = []
        for k, v in items[i : i + _MAX_JSON_OBJECT_FIELDS]:
            chunk_args.append(RustExpr.param(k, "text"))
            chunk_args.append(_to_rust_arg(v))
        chunks.append(RustExpr.func("jsonb_build_object", chunk_args))
    acc = chunks[0]
    for nxt in chunks[1:]:
        acc = RustExpr.binary(acc, "||", nxt)
    return Expr(RustExpr.cast(acc, "json"), pg_type="json")


def _to_jsonpath_arg(path: str | ExprArg) -> RustExpr:
    if isinstance(path, str):
        return RustExpr.param(path, "jsonpath")
    return _to_rust_arg(path)


def _jsonb_path_args(
    target: ExprArg,
    path: str | ExprArg,
    vars: Mapping[str, JsonValue] | ExprBase | None,
    silent: bool | Expr[bool] | None,
) -> list[RustExpr]:
    args: list[RustExpr] = [_to_rust_arg(target), _to_jsonpath_arg(path)]
    if vars is not None or silent is not None:
        if vars is None:
            args.append(RustExpr.param({}, "jsonb"))
        elif isinstance(vars, ExprBase):
            args.append(vars._rust)
        else:
            args.append(RustExpr.param(dict(vars), "jsonb"))
        if silent is not None:
            args.append(_to_rust_arg(silent))
    return args


def jsonb_path_exists(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[bool]:
    args = _jsonb_path_args(target, path, vars, silent)
    return Expr(RustExpr.func("jsonb_path_exists", args), pg_type="bool")


def jsonb_path_match(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[bool]:
    args = _jsonb_path_args(target, path, vars, silent)
    return Expr(RustExpr.func("jsonb_path_match", args), pg_type="bool")


def jsonb_path_query_array(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[list[JsonValue]]:
    args = _jsonb_path_args(target, path, vars, silent)
    return Expr(RustExpr.func("jsonb_path_query_array", args), pg_type="jsonb")


def jsonb_path_query_first(
    target: ExprArg,
    path: str | ExprArg,
    *,
    vars: Mapping[str, JsonValue] | ExprBase | None = None,
    silent: bool | Expr[bool] | None = None,
) -> Expr[JsonValue | None]:
    args = _jsonb_path_args(target, path, vars, silent)
    return Expr(RustExpr.func("jsonb_path_query_first", args), pg_type="jsonb")


def _fts_args(arg: ExprArg, config: str | None) -> list[RustExpr]:
    if config is not None:
        return [RustExpr.cast(RustExpr.param(config, "text"), "regconfig"), _to_rust_arg(arg)]
    return [_to_rust_arg(arg)]


def to_tsvector(document: ExprArg, *, config: str | None = None) -> Expr[str]:
    return Expr(RustExpr.func("to_tsvector", _fts_args(document, config)), pg_type="tsvector")


def to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return Expr(RustExpr.func("to_tsquery", _fts_args(query, config)), pg_type="tsquery")


def plainto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return Expr(RustExpr.func("plainto_tsquery", _fts_args(query, config)), pg_type="tsquery")


def phraseto_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return Expr(RustExpr.func("phraseto_tsquery", _fts_args(query, config)), pg_type="tsquery")


def websearch_to_tsquery(query: ExprArg, *, config: str | None = None) -> Expr[str]:
    return Expr(RustExpr.func("websearch_to_tsquery", _fts_args(query, config)), pg_type="tsquery")


def ts_rank(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return Expr(
        RustExpr.func("ts_rank", [_to_rust_arg(vector), _to_rust_arg(query)]), pg_type="float4"
    )


def ts_rank_cd(vector: ExprArg, query: ExprArg) -> Expr[float]:
    return Expr(
        RustExpr.func("ts_rank_cd", [_to_rust_arg(vector), _to_rust_arg(query)]), pg_type="float4"
    )


def _table_qualifier(target: TableRef) -> str:
    alias: object = getattr(target, "__pg_alias__", None)
    return alias if isinstance(alias, str) else target.__pg_table__


def _whole_row_or_arg(target: type[Table] | TableAlias | ExprArg) -> RustExpr:
    if (isinstance(target, type) and issubclass(target, Table)) or isinstance(target, TableAlias):
        return RustExpr.table_row(_table_qualifier(target))
    return _to_rust_arg(target)


def table_row(target: TableRef) -> Expr[JsonObject]:
    """Emit a PostgreSQL whole-row composite reference (`"table_or_alias"`)."""
    return Expr(RustExpr.table_row(_table_qualifier(target)))


def row_to_json(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonObject]:
    """Emit PostgreSQL `row_to_json("table")` or `row_to_json(expr)`."""
    return Expr(RustExpr.func("row_to_json", [_whole_row_or_arg(target)]), pg_type="json")


def to_jsonb(target: type[Table] | TableAlias | ExprArg) -> Expr[JsonValue]:
    """Emit PostgreSQL `to_jsonb("table")` or `to_jsonb(expr)`."""
    return Expr(RustExpr.func("to_jsonb", [_whole_row_or_arg(target)]), pg_type="jsonb")
