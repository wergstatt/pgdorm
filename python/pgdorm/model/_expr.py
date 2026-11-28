import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface
from typing import Literal, Protocol, Self, cast, disjoint_base, overload, runtime_checkable
from uuid import UUID

from pgdorm._pgdorm import RustExpr
from pgdorm.model._types import UNSET, JsonValue, PgValue, QueryBuildError, UnsetType, is_plain_int

_FUNC_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(?:\.[A-Za-z_][A-Za-z0-9_$]*)?$")

# Pooled connections skip per-checkout RESET ALL / DISCARD ALL by design, so pg.func()
# forbids session-mutating functions that would leak state to the next borrower.
_SESSION_MUTATING_FUNCS = frozenset(
    {
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_try_advisory_lock",
        "pg_try_advisory_lock_shared",
        "pg_advisory_unlock",
        "pg_advisory_unlock_shared",
        "pg_advisory_unlock_all",
        "dblink_connect",
        "dblink_connect_u",
        "dblink_disconnect",
    }
)


def _check_session_safe_func(name: str, args: Sequence[ExprArg]) -> None:
    fn = name.rsplit(".", 1)[-1].lower()
    if fn in _SESSION_MUTATING_FUNCS or fn.startswith("lo_"):
        raise QueryBuildError(
            f"pg.func({name!r}, ...) is forbidden because it mutates session state across pooled "
            "connections; use transaction-scoped alternatives (e.g. tx.advisory_xact_lock())."
        )
    if fn == "set_config" and (len(args) < 3 or args[2] is not True):
        raise QueryBuildError(
            "pg.func('set_config', ...) requires literal True for is_local so settings stay "
            "transaction-scoped; use pool.transaction(local_settings=...) or Connection.set_config "
            "inside an after_connect hook."
        )


FrameUnits = Literal["rows", "range", "groups"]
FrameBoundKind = Literal["unbounded_preceding", "current_row", "unbounded_following"]
FrameOffsetDir = Literal["preceding", "following"]
FrameBound = FrameBoundKind | tuple[int, FrameOffsetDir]
FrameExclude = Literal["current_row", "group", "ties", "no_others"]


class ValueExpr[T]:
    """Covariant marker base for typed SQL expressions, columns, and parameters yielding `T`."""

    __slots__ = ()

    def _pg_value_type(self) -> T:
        raise NotImplementedError  # pragma: no cover

    def _to_rust_value(self) -> RustExpr:
        raise NotImplementedError  # pragma: no cover


@runtime_checkable
class _ToRustValue(Protocol):
    def _to_rust_value(self) -> RustExpr: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRefBase:
    """Non-generic base for named parameter slots in compile-once prepared queries (E7)."""

    name: str
    pg_type: str | None = None

    def _to_rust_value(self) -> RustExpr:
        if self.pg_type is None:
            raise TypeError(
                f"pg.param({self.name!r}) requires an explicit Python or PG type in this position"
            )
        return RustExpr.param_slot(self.name, self.pg_type)


@dataclass(frozen=True, kw_only=True, slots=True)
class UntypedParamRef(ParamRefBase):
    """Parameter placeholder whose PG type is inferred from the column it is compared against."""


@dataclass(frozen=True, kw_only=True, slots=True)
class ParamRef[T = PgValue](ParamRefBase, ValueExpr[T]):
    """Typed named parameter placeholder (`pg.param('id', int) -> ParamRef[int]`)."""


type TypedOperand[T] = T | ValueExpr[T] | UntypedParamRef
type ExprArg = ExprBase | _ToRustValue | ParamRefBase | PgValue


def _encode_frame_bound(bound: FrameBound) -> tuple[str, int | None]:
    if isinstance(bound, tuple):
        offset, direction = bound
        if not is_plain_int(offset) or offset < 0:
            raise ValueError(f"Window frame offset must be a non-negative integer, got {offset!r}")
        if direction not in ("preceding", "following"):
            raise ValueError(
                f"Window frame offset direction must be 'preceding' or 'following', "
                f"got {direction!r}"
            )
        return (direction, offset)
    if bound not in ("unbounded_preceding", "current_row", "unbounded_following"):
        raise ValueError(f"Unknown window frame bound: {bound!r}")
    return (bound, None)


@dataclass(frozen=True, kw_only=True, slots=True)
class WindowFrame:
    """Typed PostgreSQL window frame specification (forbids raw SQL frame strings)."""

    units: FrameUnits = "rows"
    start: FrameBound = "unbounded_preceding"
    end: FrameBound | None = "current_row"
    exclude: FrameExclude | None = None

    def _to_rust_spec(
        self,
    ) -> tuple[str, tuple[str, int | None], tuple[str, int | None] | None, str | None]:
        return (
            self.units,
            _encode_frame_bound(self.start),
            _encode_frame_bound(self.end) if self.end is not None else None,
            self.exclude,
        )


def rows_between(
    start: FrameBound,
    end: FrameBound | None = None,
    *,
    exclude: FrameExclude | None = None,
) -> WindowFrame:
    return WindowFrame(units="rows", start=start, end=end, exclude=exclude)


def range_between(
    start: FrameBound,
    end: FrameBound | None = None,
    *,
    exclude: FrameExclude | None = None,
) -> WindowFrame:
    return WindowFrame(units="range", start=start, end=end, exclude=exclude)


def groups_between(
    start: FrameBound,
    end: FrameBound | None = None,
    *,
    exclude: FrameExclude | None = None,
) -> WindowFrame:
    return WindowFrame(units="groups", start=start, end=end, exclude=exclude)


def _infer_scalar_pg_type(value: PgValue) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, Enum):
        return _infer_scalar_pg_type(value.value)
    if isinstance(value, int):
        return "int8"
    if isinstance(value, float):
        return "float8"
    if isinstance(value, Decimal):
        return "numeric"
    if isinstance(value, UUID):
        return "uuid"
    if isinstance(value, datetime):
        return "timestamptz"
    if isinstance(value, date):
        return "date"
    if isinstance(value, time):
        return "time"
    if isinstance(value, timedelta):
        return "interval"
    if isinstance(value, (IPv4Address, IPv6Address, IPv4Interface, IPv6Interface)):
        return "inet"
    if isinstance(value, (dict, list)):
        return "jsonb"
    if isinstance(value, (bytes, bytearray)):
        return "bytea"
    return "text"


@dataclass(frozen=True, kw_only=True, slots=True)
class OrderSpec:
    column: str
    descending: bool = False
    nulls_last: bool = False
    table: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _FuncCallSpec:
    name: str
    args: tuple[RustExpr, ...]
    distinct: bool = False
    filter_expr: RustExpr | None = None
    null_treatment: str | None = None
    partition_by: tuple[RustExpr, ...] | None = None
    order_by: tuple[OrderSpec, ...] | None = None
    frame: WindowFrame | None = None

    def to_rust(self) -> RustExpr:
        order_tuples = (
            [(o.table, o.column, o.descending, o.nulls_last) for o in self.order_by]
            if self.order_by is not None
            else None
        )
        part_list = list(self.partition_by) if self.partition_by is not None else None
        return RustExpr.func(
            self.name,
            list(self.args),
            distinct=self.distinct,
            filter=self.filter_expr,
            null_treatment=self.null_treatment,
            partition_by=part_list,
            order_by=order_tuples,
            frame=self.frame._to_rust_spec() if self.frame is not None else None,
        )


def make_func_expr[R = PgValue](
    name: str,
    args: Sequence[ExprArg],
    *,
    pg_type: str | None = None,
    distinct: bool = False,
    null_treatment: str | None = None,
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
        null_treatment=null_treatment,
    )
    return Expr(spec.to_rust(), pg_type=pg_type, func=spec)


def _to_rust_arg(item: ExprArg) -> RustExpr:
    if isinstance(item, _ToRustValue):
        return item._to_rust_value()
    return RustExpr.param(item, _infer_scalar_pg_type(item))


def make_lit_expr[T: PgValue](value: T, *, pg_type: str | None = None) -> Expr[T]:
    ty = pg_type or _infer_scalar_pg_type(value)
    return Expr(RustExpr.param(value, ty), pg_type=ty)


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]],
    else_: TypedOperand[R],
    pg_type: str | None = None,
) -> Expr[R]: ...


@overload
def case[R: PgValue](
    *whens: tuple[Expr[bool], TypedOperand[R]],
    else_: UnsetType = UNSET,
    pg_type: str | None = None,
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


class _ExprOpsMixin[T]:
    """Shared strictly-typed PostgreSQL expression algebra for both `Col[T]` and `Expr[T]`."""

    __slots__ = ()

    def _lhs_rust(self) -> RustExpr:
        raise NotImplementedError  # pragma: no cover

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        raise NotImplementedError  # pragma: no cover

    def _expr_pg_type(self) -> str | None:
        raise NotImplementedError  # pragma: no cover

    def _null_cmp_error(self, op: str) -> TypeError:
        raise NotImplementedError  # pragma: no cover

    def __eq__(self, other: TypedOperand[T]) -> Expr[bool]:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("==")
        return Expr(RustExpr.binary(self._lhs_rust(), "=", self._rhs_rust(other)))

    def __ne__(self, other: TypedOperand[T]) -> Expr[bool]:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        if other is None:
            raise self._null_cmp_error("!=")
        return Expr(RustExpr.binary(self._lhs_rust(), "<>", self._rhs_rust(other)))

    def __lt__(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "<", self._rhs_rust(other)))

    def __le__(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "<=", self._rhs_rust(other)))

    def __gt__(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), ">", self._rhs_rust(other)))

    def __ge__(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), ">=", self._rhs_rust(other)))

    def is_null(self) -> Expr[bool]:
        return Expr(RustExpr.is_null(self._lhs_rust()))

    def is_not_null(self) -> Expr[bool]:
        return Expr(RustExpr.is_not_null(self._lhs_rust()))

    def is_distinct_from(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "IS DISTINCT FROM", self._rhs_rust(other)))

    def is_not_distinct_from(self, other: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "IS NOT DISTINCT FROM", self._rhs_rust(other))
        )

    def like(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "LIKE", RustExpr.param(pattern, "text")))

    def not_like(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "NOT LIKE", RustExpr.param(pattern, "text")))

    def ilike(self, pattern: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "ILIKE", RustExpr.param(pattern, "text")))

    def __add__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "+", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def __sub__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "-", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def __mul__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "*", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def __truediv__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "/", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def __mod__(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "%", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def concat(self, other: TypedOperand[T]) -> Expr[T]:
        return Expr(
            RustExpr.binary(self._lhs_rust(), "||", self._rhs_rust(other)),
            pg_type=self._expr_pg_type(),
        )

    def between(self, low: TypedOperand[T], high: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.between(
                self._lhs_rust(),
                self._rhs_rust(low),
                self._rhs_rust(high),
                False,
            )
        )

    def not_between(self, low: TypedOperand[T], high: TypedOperand[T]) -> Expr[bool]:
        return Expr(
            RustExpr.between(
                self._lhs_rust(),
                self._rhs_rust(low),
                self._rhs_rust(high),
                True,
            )
        )

    def is_true(self) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), True, False))

    def is_false(self) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), False, False))

    def is_not_true(self) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), True, True))

    def is_not_false(self) -> Expr[bool]:
        return Expr(RustExpr.is_bool(self._lhs_rust(), False, True))

    def json_get(self, key: str | int) -> Expr[JsonValue]:
        rhs = RustExpr.param(key, "int4" if isinstance(key, int) else "text")
        return Expr(RustExpr.binary(self._lhs_rust(), "->", rhs), pg_type="jsonb")

    def json_text(self, key: str | int) -> Expr[str | None]:
        rhs = RustExpr.param(key, "int4" if isinstance(key, int) else "text")
        return Expr(RustExpr.binary(self._lhs_rust(), "->>", rhs), pg_type="text")

    def json_path(self, path: Sequence[str]) -> Expr[JsonValue]:
        rhs = RustExpr.param(list(path), "text[]")
        return Expr(RustExpr.binary(self._lhs_rust(), "#>", rhs), pg_type="jsonb")

    def json_has_key(self, key: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "?", RustExpr.param(key, "text")))

    def json_path_exists(self, jsonpath: str) -> Expr[bool]:
        return Expr(RustExpr.binary(self._lhs_rust(), "@?", RustExpr.param(jsonpath, "text")))

    def collate(self, collation: str) -> Expr[T]:
        return Expr(RustExpr.collate(self._lhs_rust(), collation), pg_type=self._expr_pg_type())

    def at_time_zone(self, tz: str | Expr[str]) -> Expr[datetime]:
        rhs = tz._rust if isinstance(tz, ExprBase) else RustExpr.param(tz, "text")
        return Expr(RustExpr.at_time_zone(self._lhs_rust(), rhs))


@disjoint_base
class ExprBase:
    """Non-generic expression base so heterogeneous expression lists avoid `Expr[Any]`."""

    __slots__ = ("_alias", "_col_ref", "_func", "_pg_type", "_rust", "_tuple_types")

    def __init__(
        self,
        rust_expr: RustExpr,
        *,
        pg_type: str | None = None,
        alias: str | None = None,
        col_ref: tuple[str | None, str] | None = None,
        tuple_types: tuple[str, ...] | None = None,
        func: _FuncCallSpec | None = None,
    ) -> None:
        self._rust = rust_expr
        self._pg_type = pg_type
        self._alias = alias
        self._col_ref = col_ref
        self._tuple_types = tuple_types
        self._func = func

    def _cmp_lhs(self) -> RustExpr:
        # When an aliased expression (e.g. `rn = pg.row_number().over(...).alias("rn")`) is
        # compared inside `.qualify(rn <= 2)`, reference its projected output alias cleanly.
        if self._alias is not None:
            return RustExpr.column(self._alias, None)
        return self._rust

    def _to_rust_value(self) -> RustExpr:
        return self._rust

    def _lhs_rust(self) -> RustExpr:
        return self._cmp_lhs()

    def _expr_pg_type(self) -> str | None:
        return self._pg_type

    def _null_cmp_error(self, op: str) -> TypeError:
        alt = (
            "`.is_null()` or `.is_not_distinct_from(val)`"
            if op == "=="
            else ("`.is_not_null()` or `.is_distinct_from(val)`")
        )
        return TypeError(f"Comparing Expr {op} None is forbidden; use {alt}.")

    def _coerce_rhs(self, other: ExprArg) -> RustExpr:
        if isinstance(other, ParamRefBase):
            pg_ty = other.pg_type or self._pg_type
            if pg_ty is None:
                raise TypeError(
                    f"pg.param({other.name!r}) requires an explicit Python or PG type in this "
                    "position"
                )
            return RustExpr.param_slot(other.name, pg_ty)
        if isinstance(other, ExprBase):
            return other._cmp_lhs()
        if isinstance(other, _ToRustValue):
            return other._to_rust_value()
        if self._tuple_types is not None and isinstance(other, tuple):
            if len(other) != len(self._tuple_types):
                raise ValueError(
                    f"Tuple comparison arity mismatch: expected {len(self._tuple_types)} "
                    f"values, got {len(other)}"
                )
            items = [
                RustExpr.param(val, ty) for val, ty in zip(other, self._tuple_types, strict=True)
            ]
            return RustExpr.tuple_(items)
        pg_ty = self._pg_type or _infer_scalar_pg_type(other)
        return RustExpr.param(other, pg_ty)

    def asc(self, *, nulls_last: bool = False) -> OrderSpec:
        col_name = self._alias or (self._col_ref[1] if self._col_ref is not None else None)
        if col_name is None:
            raise TypeError("Call `.alias('name')` before ordering by a computed expression")
        return OrderSpec(column=col_name, descending=False, nulls_last=nulls_last, table=None)

    def desc(self, *, nulls_last: bool = False) -> OrderSpec:
        col_name = self._alias or (self._col_ref[1] if self._col_ref is not None else None)
        if col_name is None:
            raise TypeError("Call `.alias('name')` before ordering by a computed expression")
        return OrderSpec(column=col_name, descending=True, nulls_last=nulls_last, table=None)

    @overload
    def cast[R: PgValue](self, pg_type: str, *, returns: type[R]) -> Expr[R]: ...

    @overload
    def cast(self, pg_type: str, *, returns: None = None) -> Expr[PgValue]: ...

    def cast[R: PgValue](
        self, pg_type: str, *, returns: type[R] | None = None
    ) -> Expr[R] | Expr[PgValue]:
        _ = returns
        return Expr(RustExpr.cast(self._rust, pg_type), pg_type=pg_type)


class Expr[T = PgValue](ExprBase, _ExprOpsMixin[T], ValueExpr[T]):
    __slots__ = ()

    def _rhs_rust(self, other: TypedOperand[T]) -> RustExpr:
        # typing-boundary: unbounded Expr[T] operand allows TypeDecorator PyT alongside PgValue
        return self._coerce_rhs(cast(ExprArg, other))

    def alias(self, name: str) -> Self:
        return type(self)(
            self._rust,
            pg_type=self._pg_type,
            alias=name,
            col_ref=self._col_ref,
            tuple_types=self._tuple_types,
            func=self._func,
        )

    def filter(self, predicate: Expr[bool]) -> Self:
        if self._func is None:
            raise TypeError("`.filter(...)` can only be applied to aggregate expressions")
        spec = _FuncCallSpec(
            name=self._func.name,
            args=self._func.args,
            distinct=self._func.distinct,
            filter_expr=predicate._rust,
            null_treatment=self._func.null_treatment,
            partition_by=self._func.partition_by,
            order_by=self._func.order_by,
            frame=self._func.frame,
        )
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)

    def over(
        self,
        *,
        partition_by: Sequence[ExprArg] = (),
        order_by: Sequence[OrderSpec] = (),
        frame: WindowFrame | None = None,
    ) -> Self:
        if self._func is None:
            raise TypeError("`.over(...)` can only be applied to aggregate or window functions")
        if frame is not None and not isinstance(frame, WindowFrame):
            raise TypeError(
                "`.over(frame=...)` requires a typed pg.WindowFrame "
                "(raw SQL frame strings are forbidden)"
            )
        spec = _FuncCallSpec(
            name=self._func.name,
            args=self._func.args,
            distinct=self._func.distinct,
            filter_expr=self._func.filter_expr,
            null_treatment=self._func.null_treatment,
            partition_by=tuple(_to_rust_arg(p) for p in partition_by),
            order_by=tuple(order_by),
            frame=frame,
        )
        return type(self)(spec.to_rust(), pg_type=self._pg_type, alias=self._alias, func=spec)

    def __and__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "AND", other._rust))

    def __or__(self: Expr[bool], other: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.binary(self._rust, "OR", other._rust))

    def __invert__(self: Expr[bool]) -> Expr[bool]:
        return Expr(RustExpr.not_(self._rust))
