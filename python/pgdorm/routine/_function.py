import inspect
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal, get_args, get_origin

from pgdorm._pgdorm import RustCompiledDdl, RustExpr, lookup_builtin_func
from pgdorm.enums import Parallel, Volatility, _require_enum
from pgdorm.model import (
    Col,
    ColBase,
    Expr,
    ExprArg,
    ExprBase,
    SchemaLintError,
    compile_static_select_sql,
    make_func_expr,
    resolve_pg_type,
    validate_reserved_schema,
)
from pgdorm.query import ScalarExpr, Select
from pgdorm.query import compile as compile_query

_SINGLE_QUOTED_RE = re.compile(r"'(?:[^']|'')*'")
_CALL_IDENT_RE = re.compile(r"\b([a-z_][a-z0-9_$]*(?:\.[a-z_][a-z0-9_$]*)?)\s*\(", re.IGNORECASE)
_NON_FUNC_CALL_TOKENS = frozenset(
    {
        "all",
        "and",
        "any",
        "array",
        "as",
        "bit",
        "by",
        "case",
        "cast",
        "char",
        "character",
        "decimal",
        "distinct",
        "double",
        "else",
        "except",
        "exists",
        "filter",
        "float",
        "from",
        "having",
        "in",
        "intersect",
        "interval",
        "into",
        "join",
        "not",
        "numeric",
        "on",
        "or",
        "over",
        "partition",
        "qualify",
        "returning",
        "row",
        "select",
        "set",
        "some",
        "then",
        "time",
        "timestamp",
        "timestamptz",
        "union",
        "using",
        "values",
        "varbit",
        "varchar",
        "varying",
        "when",
        "where",
        "with",
    }
)
_BARE_STABLE_SQL_VALUE_FUNCS = (
    "current_catalog",
    "current_date",
    "current_role",
    "current_schema",
    "current_time",
    "current_timestamp",
    "current_user",
    "localtime",
    "localtimestamp",
    "session_user",
)
_BARE_SQL_VALUE_FUNC_RE = re.compile(
    r"\b(" + "|".join(_BARE_STABLE_SQL_VALUE_FUNCS) + r")\b",
    re.IGNORECASE,
)


def resolve_effective_comment(comment: str | None, volatility_override: str | None) -> str | None:
    if volatility_override is None:
        return comment
    if not (reason := volatility_override.strip()):
        raise SchemaLintError("volatility_override must be a non-empty reason string")
    return reason if comment is None else f"{comment} (volatility override: {reason})"


def iter_sql_callee_names(sql: str) -> tuple[str, ...]:
    stripped_lower = _SINGLE_QUOTED_RE.sub("''", sql).lower()
    return tuple(
        name
        for match in _CALL_IDENT_RE.finditer(stripped_lower)
        if (name := match.group(1)) not in _NON_FUNC_CALL_TOKENS
    )


def _iter_untracked_sql_calls(stripped_lower: str, tracked: frozenset[str]) -> tuple[str, ...]:
    out: list[str] = []
    for match in _CALL_IDENT_RE.finditer(stripped_lower):
        name = match.group(1)
        if name not in _NON_FUNC_CALL_TOKENS and name not in tracked:
            out.append(name)
    return tuple(out)


def _check_immutable_guardrail(
    *,
    qualified_name: str,
    reads_table: bool,
    stripped_lower: str,
    called_fns: list[tuple[str, Volatility]],
) -> None:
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
    tracked = frozenset(c.lower() for c, _ in called_fns)
    for fn_name in _iter_untracked_sql_calls(stripped_lower, tracked):
        meta = lookup_builtin_func(fn_name)
        if meta is None or meta.volatility == "stable":
            raise SchemaLintError(
                f"IMMUTABLE function {qualified_name!r} invokes non-immutable SQL function "
                f"{fn_name!r}; pass volatility_override='<reason>'"
            )
    if (m := _BARE_SQL_VALUE_FUNC_RE.search(stripped_lower)) is not None:
        raise SchemaLintError(
            f"IMMUTABLE function {qualified_name!r} invokes non-immutable SQL function "
            f"{m.group(1)!r}; pass volatility_override='<reason>'"
        )


def _check_stable_guardrail(
    *,
    qualified_name: str,
    stripped_lower: str,
    called_fns: list[tuple[str, Volatility]],
) -> None:
    for callee, callee_vol in called_fns:
        if callee_vol is Volatility.VOLATILE:
            raise SchemaLintError(
                f"STABLE function {qualified_name!r} calls volatile function "
                f"{callee!r}; pass volatility_override='<reason>'"
            )
    tracked = frozenset(c.lower() for c, _ in called_fns)
    for fn_name in _iter_untracked_sql_calls(stripped_lower, tracked):
        if lookup_builtin_func(fn_name) is None:
            raise SchemaLintError(
                f"STABLE function {qualified_name!r} invokes volatile SQL function "
                f"{fn_name!r}; pass volatility_override='<reason>'"
            )


def check_volatility_guardrail(
    *,
    qualified_name: str,
    volatility: Volatility,
    volatility_override: str | None,
    reads_table: bool,
    body_sql: str,
    called_fns: list[tuple[str, Volatility]],
) -> None:
    if volatility is Volatility.VOLATILE or volatility_override is not None:
        return
    stripped_lower = _SINGLE_QUOTED_RE.sub("''", body_sql).lower()
    if volatility is Volatility.IMMUTABLE:
        _check_immutable_guardrail(
            qualified_name=qualified_name,
            reads_table=reads_table,
            stripped_lower=stripped_lower,
            called_fns=called_fns,
        )
    else:
        _check_stable_guardrail(
            qualified_name=qualified_name,
            stripped_lower=stripped_lower,
            called_fns=called_fns,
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
    volatility: Volatility
    parallel: Parallel
    strict: bool
    body_kind: Literal["return", "atomic"]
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
    body_kind: Literal["return", "atomic"]
    body_sql: str
    returns_nullable: bool = False
    comment: str | None = None
    extensions: tuple[str, ...] = ()

    @property
    def arg_types(self) -> tuple[str, ...]:
        return tuple(pg_type for _, pg_type in self.args)

    def to_ddl(self, *, or_replace: bool = True) -> tuple[RustCompiledDdl, ...]:
        spec = _CreateFunctionDdlSpec(
            schema=self.schema,
            name=self.name,
            args=self.args,
            returns=self.returns_pg_type,
            volatility=self.volatility,
            parallel=self.parallel,
            strict=self.strict,
            body_kind=self.body_kind,
            body_sql=self.body_sql,
            or_replace=or_replace,
        )
        fn_ddl = RustCompiledDdl.create_function(spec)
        if self.comment is None:
            return (fn_ddl,)
        return (
            fn_ddl,
            RustCompiledDdl.set_function_comment(
                self.schema, self.name, list(self.arg_types), self.comment
            ),
        )

    def to_drop_ddl(self, *, if_exists: bool = True, cascade: bool = False) -> RustCompiledDdl:
        return RustCompiledDdl.drop_function(
            self.schema, self.name, list(self.arg_types), if_exists, cascade
        )


def _ddl_pg_type(ann: object) -> str:
    # typing-boundary: inspect.get_annotations returns runtime annotation objects
    return resolve_pg_type(ann, col_origin=Col).pg_type.removeprefix("custom:")  # ty: ignore[invalid-type-form]


def _resolve_arg_annotation(param_name: str, ann: object) -> str:
    if get_origin(ann) is not Arg:
        raise SchemaLintError(
            f"@pg.function parameter {param_name!r} must be annotated with pg.Arg[T]"
        )
    return _ddl_pg_type(get_args(ann)[0])


def _compile_body(
    body_result: object, *, qualified_name: str
) -> tuple[Literal["return", "atomic"], str, bool]:
    match body_result:
        case ScalarExpr(_select=sel):
            return "atomic", compile_static_select_sql(sel, compile_query), True
        case Select():
            return "atomic", compile_static_select_sql(body_result, compile_query), True
        case ExprBase():
            return "return", body_result._rust.to_ddl_sql(), False
        case _:
            raise SchemaLintError(
                f"@pg.function {qualified_name!r} body must return a pg.Expr, pg.scalar(...), "
                "or pg.Select"
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class _VariantSpec:
    schema: str
    name: str
    volatility: Volatility
    parallel: Parallel
    strict: bool
    comment: str | None = None
    volatility_override: str | None = None
    extensions: Sequence[str] = ()


def _build_variant(fn: Callable[..., object], spec: _VariantSpec) -> FunctionVariant:
    _require_enum(spec.volatility, Volatility, param="volatility")
    _require_enum(spec.parallel, Parallel, param="parallel")
    effective_comment = resolve_effective_comment(spec.comment, spec.volatility_override)
    annotations = inspect.get_annotations(fn, eval_str=True)
    if "return" not in annotations:
        raise SchemaLintError(f"@pg.function {spec.name!r} must declare a return type annotation")
    resolved_ret = resolve_pg_type(annotations["return"], col_origin=Col)
    returns_pg_type = resolved_ret.pg_type.removeprefix("custom:")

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

    qualified_name = f"{spec.schema}.{spec.name}"
    body_kind, body_sql, reads_table = _compile_body(body_result, qualified_name=qualified_name)
    check_volatility_guardrail(
        qualified_name=qualified_name,
        volatility=spec.volatility,
        volatility_override=spec.volatility_override,
        reads_table=reads_table,
        body_sql=body_sql,
        called_fns=called,
    )
    return FunctionVariant(
        schema=spec.schema,
        name=spec.name,
        args=tuple(arg_specs),
        returns_pg_type=returns_pg_type,
        volatility=spec.volatility,
        parallel=spec.parallel,
        strict=spec.strict,
        body_kind=body_kind,
        body_sql=body_sql,
        returns_nullable=resolved_ret.nullable or body_kind == "atomic",
        comment=effective_comment,
        extensions=tuple(dict.fromkeys(spec.extensions)),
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

    @property
    def extensions(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(ext for var in self._variants for ext in var.extensions))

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
                _VariantSpec(
                    schema=self.schema,
                    name=self.name,
                    volatility=vol,
                    parallel=par,
                    strict=is_strict,
                    comment=comment,
                    volatility_override=volatility_override,
                ),
            )
            if any(existing.arg_types == variant.arg_types for existing in self._variants):
                raise SchemaLintError(
                    f"Duplicate overload signature {variant.arg_types} for {self.qualified_name!r}"
                )
            self._variants.append(variant)
            return self

        return decorator

    def _match_variant(self, args: tuple[ExprArg, ...]) -> FunctionVariant:
        candidates = [v for v in self._variants if len(v.args) == len(args)]
        if not candidates:
            expected = sorted({len(v.args) for v in self._variants})
            raise TypeError(
                f"{self.qualified_name}() expects {expected} arguments, got {len(args)}"
            )
        if len(candidates) > 1:
            arg_tys = tuple(
                a._pg_type
                if isinstance(a, ExprBase)
                else (a.pg_type if isinstance(a, ColBase) else None)
                for a in args
            )
            for variant in candidates:
                if variant.arg_types == arg_tys:
                    return variant
        return candidates[0]

    def __call__(self, *args: ExprArg) -> Expr[R]:
        variant = self._match_variant(args)
        if _ACTIVE_CALL_TRACKERS:
            _ACTIVE_CALL_TRACKERS[-1].append((self.qualified_name, variant.volatility))
        return make_func_expr(self.qualified_name, args, pg_type=variant.returns_pg_type)

    def to_ddl(self, *, or_replace: bool = True) -> tuple[RustCompiledDdl, ...]:
        return tuple(d for v in self._variants for d in v.to_ddl(or_replace=or_replace))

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
    extensions: Sequence[str] = (),
) -> Callable[[Callable[..., object]], SqlFunction[object]]:
    """Declare a typed PostgreSQL 18+ SQL-standard function (`RETURN` / `BEGIN ATOMIC`)."""
    if not schema.strip():
        raise SchemaLintError("@pg.function requires a non-empty schema name")
    validate_reserved_schema("@pg.function", schema)

    def decorator(fn: Callable[..., object]) -> SqlFunction[object]:
        variant = _build_variant(
            fn,
            _VariantSpec(
                schema=schema,
                name=getattr(fn, "__name__", "<lambda>"),
                volatility=volatility,
                parallel=parallel,
                strict=strict,
                comment=comment,
                volatility_override=volatility_override,
                extensions=extensions,
            ),
        )
        return SqlFunction(variant)

    return decorator
