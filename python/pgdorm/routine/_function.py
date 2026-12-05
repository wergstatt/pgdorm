import inspect
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import get_args, get_origin

from pgdorm._pgdorm import RustCompiledDdl, RustExpr
from pgdorm.enums import Parallel, Volatility, _require_enum
from pgdorm.model import (
    Col,
    Expr,
    ExprArg,
    ExprBase,
    SchemaLintError,
    make_func_expr,
    resolve_pg_type,
)
from pgdorm.query import ScalarExpr, Select
from pgdorm.query import compile as compile_query

_NON_IMMUTABLE_SQL_MARKERS: tuple[str, ...] = (
    "unaccent(",
    "now(",
    "clock_timestamp(",
    "statement_timestamp(",
    "transaction_timestamp(",
    "random(",
    "gen_random_uuid(",
)

_ACTIVE_CALL_TRACKERS: list[list[tuple[str, Volatility]]] = []


class Arg[T](Expr[T]):
    """Typed parameter handle for `@pg.function` definitions."""

    __slots__ = ("arg_name",)
    arg_name: str

    def __init__(self, rust: RustExpr, *, arg_name: str, pg_type: str) -> None:
        super().__init__(rust, pg_type=pg_type)
        self.arg_name = arg_name


@dataclass(frozen=True, kw_only=True, slots=True)
class _CreateFunctionDdlSpec:
    schema: str
    name: str
    args: tuple[tuple[str, str], ...]
    returns: str
    volatility: str
    parallel: str
    strict: bool
    body_kind: str
    body_sql: str
    or_replace: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class FunctionVariant:
    """Compiled metadata for a single `@pg.function` signature (or `.overload`)."""

    schema: str
    name: str
    args: tuple[tuple[str, str], ...]
    returns_pg_type: str
    volatility: Volatility
    parallel: Parallel
    strict: bool
    body_kind: str
    body_sql: str
    comment: str | None = None

    @property
    def arg_types(self) -> tuple[str, ...]:
        return tuple(pg_type for _, pg_type in self.args)

    def to_ddl(self, *, or_replace: bool = True) -> tuple[RustCompiledDdl, ...]:
        spec = _CreateFunctionDdlSpec(
            schema=self.schema,
            name=self.name,
            args=self.args,
            returns=self.returns_pg_type,
            volatility=self.volatility.value,
            parallel=self.parallel.value,
            strict=self.strict,
            body_kind=self.body_kind,
            body_sql=self.body_sql,
            or_replace=or_replace,
        )
        stmts = [RustCompiledDdl.create_function(spec)]
        if self.comment is not None:
            stmts.append(
                RustCompiledDdl.set_function_comment(
                    self.schema, self.name, list(self.arg_types), self.comment
                )
            )
        return tuple(stmts)

    def to_drop_ddl(self, *, if_exists: bool = True, cascade: bool = False) -> RustCompiledDdl:
        return RustCompiledDdl.drop_function(
            self.schema, self.name, list(self.arg_types), if_exists, cascade
        )


def _resolve_arg_annotation(param_name: str, ann: object) -> str:
    if get_origin(ann) is not Arg:
        raise SchemaLintError(
            f"@pg.function parameter {param_name!r} must be annotated with pg.Arg[T]"
        )
    type_args = get_args(ann)
    return resolve_pg_type(type_args[0], col_origin=Col).pg_type


def _resolve_effective_comment(comment: str | None, volatility_override: str | None) -> str | None:
    if volatility_override is None:
        return comment
    reason = volatility_override.strip()
    if not reason:
        raise SchemaLintError("volatility_override must be a non-empty reason string")
    if comment is None:
        return reason
    return f"{comment} (volatility override: {reason})"


def _check_volatility_guardrail(
    *,
    qualified_name: str,
    volatility: Volatility,
    volatility_override: str | None,
    reads_table: bool,
    body_sql: str,
    called_fns: list[tuple[str, Volatility]],
) -> None:
    if volatility is not Volatility.IMMUTABLE or volatility_override is not None:
        return
    if reads_table:
        raise SchemaLintError(
            f"IMMUTABLE function {qualified_name!r} reads a table; "
            "use Volatility.STABLE or pass volatility_override='<reason>'"
        )
    for callee, callee_vol in called_fns:
        if callee_vol is not Volatility.IMMUTABLE:
            raise SchemaLintError(
                f"IMMUTABLE function {qualified_name!r} calls non-immutable function "
                f"{callee!r} ({callee_vol.value}); pass volatility_override='<reason>'"
            )
    lowered = body_sql.lower()
    for marker in _NON_IMMUTABLE_SQL_MARKERS:
        if marker in lowered:
            raise SchemaLintError(
                f"IMMUTABLE function {qualified_name!r} invokes non-immutable SQL function "
                f"{marker[:-1]!r}; pass volatility_override='<reason>'"
            )


def _compile_atomic_select(select_stmt: Select[object]) -> str:
    limit = select_stmt._limit
    sql = (
        compile_query(replace(select_stmt, _limit=None)).sql
        if limit is not None
        else compile_query(select_stmt).sql
    )
    return f"{sql}\nLIMIT {limit}" if limit is not None else sql


def _compile_body(body_result: object, *, qualified_name: str) -> tuple[str, str, bool]:
    if isinstance(body_result, ScalarExpr):
        return "atomic", _compile_atomic_select(body_result._select), True
    if isinstance(body_result, Select):
        return "atomic", _compile_atomic_select(body_result), True
    if isinstance(body_result, ExprBase):
        return "return", body_result._rust.to_ddl_sql(), False
    raise SchemaLintError(
        f"@pg.function {qualified_name!r} body must return a pg.Expr, pg.scalar(...), or pg.Select"
    )


def _build_variant(
    fn: Callable[..., object],
    *,
    schema: str,
    name: str,
    volatility: Volatility,
    parallel: Parallel,
    strict: bool,
    comment: str | None,
    volatility_override: str | None,
) -> FunctionVariant:
    _require_enum(volatility, Volatility, param="volatility")
    _require_enum(parallel, Parallel, param="parallel")
    effective_comment = _resolve_effective_comment(comment, volatility_override)
    annotations = inspect.get_annotations(fn, eval_str=True)
    if "return" not in annotations:
        raise SchemaLintError(f"@pg.function {name!r} must declare a return type annotation")
    returns_pg_type = resolve_pg_type(annotations["return"], col_origin=Col).pg_type

    sig = inspect.signature(fn)
    arg_specs: list[tuple[str, str]] = []
    arg_exprs: list[Arg[object]] = []
    for param_name in sig.parameters:
        if param_name not in annotations:
            raise SchemaLintError(
                f"@pg.function parameter {param_name!r} must be annotated with pg.Arg[T]"
            )
        pg_type = _resolve_arg_annotation(param_name, annotations[param_name])
        arg_specs.append((param_name, pg_type))
        arg_exprs.append(
            Arg(RustExpr.column(param_name, None), arg_name=param_name, pg_type=pg_type)
        )

    called: list[tuple[str, Volatility]] = []
    _ACTIVE_CALL_TRACKERS.append(called)
    try:
        body_result = fn(*arg_exprs)
    finally:
        _ACTIVE_CALL_TRACKERS.pop()

    qualified_name = f"{schema}.{name}"
    body_kind, body_sql, reads_table = _compile_body(body_result, qualified_name=qualified_name)
    _check_volatility_guardrail(
        qualified_name=qualified_name,
        volatility=volatility,
        volatility_override=volatility_override,
        reads_table=reads_table,
        body_sql=body_sql,
        called_fns=called,
    )
    return FunctionVariant(
        schema=schema,
        name=name,
        args=tuple(arg_specs),
        returns_pg_type=returns_pg_type,
        volatility=volatility,
        parallel=parallel,
        strict=strict,
        body_kind=body_kind,
        body_sql=body_sql,
        comment=effective_comment,
    )


_REGISTERED_FUNCTIONS: dict[str, SqlFunction[object]] = {}


def registered_functions() -> dict[str, SqlFunction[object]]:
    return _REGISTERED_FUNCTIONS


class SqlFunction[R]:
    """Typed PostgreSQL SQL-standard function handle created by `@pg.function`."""

    __slots__ = ("_variants", "name", "schema")
    schema: str
    name: str
    _variants: list[FunctionVariant]

    def __init__(self, primary: FunctionVariant) -> None:
        self.schema = primary.schema
        self.name = primary.name
        self._variants = [primary]
        _REGISTERED_FUNCTIONS[self.qualified_name] = self  # ty: ignore[invalid-assignment]

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}"

    @property
    def variants(self) -> tuple[FunctionVariant, ...]:
        return tuple(self._variants)

    @property
    def volatility(self) -> Volatility:
        return self._variants[0].volatility

    def overload(
        self,
        *,
        volatility: Volatility | None = None,
        parallel: Parallel | None = None,
        strict: bool | None = None,
        comment: str | None = None,
        volatility_override: str | None = None,
    ) -> Callable[[Callable[..., object]], SqlFunction[R]]:
        base = self._variants[0]
        vol = base.volatility if volatility is None else volatility
        par = base.parallel if parallel is None else parallel
        is_strict = base.strict if strict is None else strict

        def decorator(fn: Callable[..., object]) -> SqlFunction[R]:
            variant = _build_variant(
                fn,
                schema=self.schema,
                name=self.name,
                volatility=vol,
                parallel=par,
                strict=is_strict,
                comment=comment,
                volatility_override=volatility_override,
            )
            if any(existing.arg_types == variant.arg_types for existing in self._variants):
                raise SchemaLintError(
                    f"Duplicate overload signature {variant.arg_types} for {self.qualified_name!r}"
                )
            self._variants.append(variant)
            return self

        return decorator

    def _match_variant(self, arg_count: int) -> FunctionVariant:
        for variant in self._variants:
            if len(variant.args) == arg_count:
                return variant
        expected = sorted({len(v.args) for v in self._variants})
        raise TypeError(f"{self.qualified_name}() expects {expected} arguments, got {arg_count}")

    def __call__(self, *args: ExprArg) -> Expr[R]:
        variant = self._match_variant(len(args))
        if _ACTIVE_CALL_TRACKERS:
            _ACTIVE_CALL_TRACKERS[-1].append((self.qualified_name, variant.volatility))
        return make_func_expr(self.qualified_name, args, pg_type=variant.returns_pg_type)

    def to_ddl(self, *, or_replace: bool = True) -> tuple[RustCompiledDdl, ...]:
        stmts: list[RustCompiledDdl] = []
        for variant in self._variants:
            stmts.extend(variant.to_ddl(or_replace=or_replace))
        return tuple(stmts)

    def to_drop_ddl(
        self, *, if_exists: bool = True, cascade: bool = False
    ) -> tuple[RustCompiledDdl, ...]:
        return tuple(
            variant.to_drop_ddl(if_exists=if_exists, cascade=cascade) for variant in self._variants
        )


def function(
    *,
    schema: str = "public",
    volatility: Volatility = Volatility.VOLATILE,
    parallel: Parallel = Parallel.SAFE,
    strict: bool = False,
    comment: str | None = None,
    volatility_override: str | None = None,
) -> Callable[[Callable[..., object]], SqlFunction[object]]:
    """Declare a typed PostgreSQL 18+ SQL-standard function (`RETURN` / `BEGIN ATOMIC`)."""
    if not schema.strip():
        raise SchemaLintError("@pg.function requires a non-empty schema name")

    def decorator(fn: Callable[..., object]) -> SqlFunction[object]:
        variant = _build_variant(
            fn,
            schema=schema,
            name=getattr(fn, "__name__", "<lambda>"),
            volatility=volatility,
            parallel=parallel,
            strict=strict,
            comment=comment,
            volatility_override=volatility_override,
        )
        return SqlFunction(variant)

    return decorator
