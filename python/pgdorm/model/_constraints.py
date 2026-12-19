import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from pgdorm._pgdorm import RustExpr
from pgdorm._pgdorm import validate_storage_param as _rust_validate_storage_param
from pgdorm.enums import (
    IndexMethod,
    IndexOrder,
    OnDelete,
    PolicyCmd,
    UniqueNulls,
    _require_enum,
    _require_opt_enum,
)
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._defaults import (
    DiscriminatorSpec,
    validate_fk_deferrable,
)
from pgdorm.model._expr import BoolPredicate, ExprBase, coerce_bool_predicate
from pgdorm.model._expr_ops import ValueExpr
from pgdorm.model._ir_specs import (
    PartitionBy,
    PolicySubqueryCheck,
)
from pgdorm.model._rbac import Role, validate_identifier, validate_role_name
from pgdorm.model._types import (
    Extension,
    IndexAccessMethod,
    InfixOpBase,
    PgValue,
    SchemaLintError,
    validate_pg_operator,
    validate_qual_ident,
)

type ColRefArg = ColBase
type StorageParamValue = bool | int | float | str


def _format_storage_val(key: str, val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if not math.isfinite(val):
            raise ValueError(
                f"Index storage parameter {key!r} requires a finite float, got {val!r}"
            )
        return repr(val)
    if isinstance(val, str):
        return val
    raise TypeError(
        f"Index storage parameter {key!r} value must be bool | int | float | str, "
        f"got {type(val).__name__}"
    )


def _normalize_storage_params(
    with_: Mapping[str, StorageParamValue] | None,
) -> tuple[tuple[str, str], ...]:
    if with_ is None:
        return ()
    if not isinstance(with_, Mapping):
        raise TypeError(f"pg.Index(..., with_=...) expects a Mapping, got {type(with_).__name__}")
    out: list[tuple[str, str]] = []
    for key, val in with_.items():
        if not isinstance(key, str):
            raise TypeError(f"Index storage parameter key must be str, got {type(key).__name__}")
        raw_val = _format_storage_val(key, val)
        try:
            formatted = _rust_validate_storage_param(key, raw_val)
        except ValueError as exc:
            raise SchemaLintError(
                f"Invalid index storage parameter key/value ({key!r}={val!r}): {exc}"
            ) from exc
        out.append((key, formatted))
    return tuple(out)


def _validate_index_using(
    using: IndexMethod | IndexAccessMethod,
) -> IndexMethod | IndexAccessMethod:
    if isinstance(using, IndexAccessMethod):
        return using
    return _require_enum(using, IndexMethod, param="using")


def _set_attrs(obj: object, **attrs: object) -> None:
    for k, v in attrs.items():
        object.__setattr__(obj, k, v)


def _make_index_order(
    col: ColRefArg | ExprBase,
    *,
    desc: bool,
    nulls_first: bool,
    nulls_last: bool,
    opclass: str | None,
) -> _IndexOrder:
    if not isinstance(col, (ColBase, ExprBase)):
        raise TypeError(
            f"pg.Index column item expects a Col descriptor or Expr, got {type(col).__name__}"
        )
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    return _IndexOrder(
        col_ref=col,
        desc=desc,
        nulls_first=nulls_first,
        nulls_last=nulls_last,
        opclass=validate_qual_ident("opclass", opclass) if opclass is not None else None,
    )


def _normalize_include_refs(include: Sequence[ColRefArg]) -> tuple[ColRefArg, ...]:
    if isinstance(include, (ColBase, str, bytes)) or not isinstance(include, Sequence):
        raise TypeError(
            "pg.Index(..., include=...) expects a sequence of Col descriptors, "
            f"got {type(include).__name__}"
        )
    out: list[ColRefArg] = []
    for item in include:
        if not isinstance(item, ColBase):
            raise TypeError(
                "pg.Index(..., include=...) entries must be Col descriptors (not expressions), "
                f"got {type(item).__name__}"
            )
        out.append(item)
    return tuple(out)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg | ExprBase
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False
    opclass: str | None = None


type IndexColArg = ColRefArg | _IndexOrder | ExprBase


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level index (B-tree/GIN/GiST/BRIN/Hash/custom AM, `include`, `with_`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None
    where_cols: tuple[str, ...] = ()
    using: IndexMethod | IndexAccessMethod = IndexMethod.BTREE
    include_refs: tuple[ColRefArg, ...] = ()
    storage_params: tuple[tuple[str, str], ...] = ()

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        nulls: UniqueNulls | None = None,
        where: BoolPredicate | None = None,
        using: IndexMethod | IndexAccessMethod = IndexMethod.BTREE,
        include: Sequence[ColRefArg] = (),
        with_: Mapping[str, StorageParamValue] | None = None,
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        validated_using = _validate_index_using(using)
        include_refs = _normalize_include_refs(include)
        coerced_where = (
            coerce_bool_predicate(where, context="pg.Index(..., where=...)")
            if where is not None
            else None
        )
        _set_attrs(
            self,
            col_refs=(first, *rest),
            unique=unique,
            nulls=nulls,
            where_sql=coerced_where._rust.to_ddl_sql() if coerced_where is not None else None,
            where_cols=(
                tuple(coerced_where._rust.referenced_columns()) if coerced_where is not None else ()
            ),
            using=validated_using,
            include_refs=include_refs,
            storage_params=_normalize_storage_params(with_),
        )

    @staticmethod
    def col(
        col: ColRefArg | ExprBase,
        *,
        desc: bool = False,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=desc, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )

    @staticmethod
    def asc(
        col: ColRefArg | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )

    @staticmethod
    def desc(
        col: ColRefArg | ExprBase,
        *,
        nulls_first: bool = False,
        nulls_last: bool = False,
        opclass: str | None = None,
    ) -> _IndexOrder:
        return _make_index_order(
            col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last, opclass=opclass
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str
    enforced: bool = True
    expr: RustExpr | None = None

    def __init__(self, predicate: BoolPredicate, *, enforced: bool = True) -> None:
        expr = coerce_bool_predicate(predicate, context="pg.Check(...)")
        object.__setattr__(self, "expr_sql", expr._rust.to_ddl_sql())
        object.__setattr__(self, "enforced", enforced)
        object.__setattr__(self, "expr", expr._rust)


@dataclass(frozen=True, kw_only=True, slots=True)
class Generated:
    """Typed expression binding for a `pg.generated()` column inside `__generated__(cls)`."""

    col: ColBase
    expr_sql: str
    expr: RustExpr | None = None

    def __init__[T: PgValue](self, col: Col[T], expr: ValueExpr[T]) -> None:
        if not isinstance(col, ColBase):
            raise TypeError(
                f"pg.Generated(col, expr) expects a Col descriptor, got {type(col).__name__}"
            )
        match expr:
            case ColBase():
                rust_expr = expr._rust_col()
            case ExprBase():
                rust_expr = expr._rust
            case _:
                raise TypeError(
                    f"pg.Generated(col, expr) expects a typed pg.Expr or Col, got "
                    f"{type(expr).__name__}"
                )
        object.__setattr__(self, "col", col)
        object.__setattr__(self, "expr_sql", rust_expr.to_ddl_sql())
        object.__setattr__(self, "expr", rust_expr)


@dataclass(frozen=True, kw_only=True, slots=True)
class SetNull:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, *cols: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", cols)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKey:
    local_refs: tuple[ColRefArg, ...]
    ref_cols: tuple[ColRefArg, ...]
    on_delete: OnDelete | SetNull
    auto_index: bool = True
    deferrable: bool = False
    initially_deferred: bool = False
    enforced: bool = True

    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull,
        auto_index: bool = True,
        deferrable: bool = False,
        initially_deferred: bool = False,
        enforced: bool = True,
    ) -> None:
        if not isinstance(on_delete, SetNull):
            _require_enum(on_delete, OnDelete, param="on_delete")
        validate_fk_deferrable(None, deferrable=deferrable, initially_deferred=initially_deferred)
        _set_attrs(
            self,
            local_refs=local_refs,
            ref_cols=ref_cols,
            on_delete=on_delete,
            auto_index=auto_index,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
            enforced=enforced,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalForeignKey(ForeignKey):
    """PostgreSQL 18 `FOREIGN KEY (k..., PERIOD range_col) REFERENCES ... (k..., PERIOD r)`."""

    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull,
        auto_index: bool = True,
        deferrable: bool = False,
        initially_deferred: bool = False,
        enforced: bool = True,
    ) -> None:
        if on_delete is OnDelete.RESTRICT:
            raise SchemaLintError(
                "TemporalForeignKey does not support OnDelete.RESTRICT: PostgreSQL 18+ rejects "
                "ON DELETE RESTRICT on PERIOD foreign keys (0A000). Use OnDelete.NO_ACTION, "
                "OnDelete.CASCADE, OnDelete.SET_NULL, OnDelete.SET_DEFAULT, or pg.SetNull(...)."
            )
        if len(local_refs) < 2 or len(ref_cols) < 2:
            raise SchemaLintError(
                "TemporalForeignKey requires at least two columns on both local and referenced "
                "sides (one or more key columns plus a trailing range column for PERIOD)."
            )
        super().__init__(
            local_refs,
            ref_cols,
            on_delete=on_delete,
            auto_index=auto_index,
            deferrable=deferrable,
            initially_deferred=initially_deferred,
            enforced=enforced,
        )


def _normalize_exclude_element(
    item: tuple[ColRefArg, str | InfixOpBase],
) -> tuple[ColRefArg, str, Extension | None]:
    if not isinstance(item, tuple) or len(item) != 2:
        raise TypeError(
            f"pg.Exclude(...) elements must be (Col, operator) 2-tuples, got {type(item).__name__}"
        )
    col_ref, raw_op = item
    if isinstance(raw_op, InfixOpBase):
        return col_ref, raw_op.symbol, raw_op.extension
    if isinstance(raw_op, str):
        return col_ref, validate_pg_operator(raw_op), None
    raise TypeError(
        f"pg.Exclude(...) operator must be str or pg.InfixOp, got {type(raw_op).__name__}"
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalPartition:
    """Declarative extension-managed partitioning (e.g. TimescaleDB hypertables)."""

    extension: Extension
    columns: tuple[str, ...]

    def __init__(self, extension: Extension, *cols: str | ColBase) -> None:
        if not isinstance(extension, Extension):
            raise TypeError(
                f"pg.ExternalPartition(extension, ...) expects a pg.Extension, "
                f"got {type(extension).__name__}"
            )
        if not cols:
            raise SchemaLintError("pg.ExternalPartition(...) requires at least one column.")
        names: list[str] = []
        for item in cols:
            if isinstance(item, ColBase):
                names.append(item.name)
            elif isinstance(item, str) and item.strip():
                names.append(item)
            else:
                raise TypeError(
                    "pg.ExternalPartition(...) columns must be Col descriptors or non-empty str, "
                    f"got {type(item).__name__}"
                )
        object.__setattr__(self, "extension", extension)
        object.__setattr__(self, "columns", tuple(names))


@dataclass(frozen=True, kw_only=True, slots=True)
class Exclude:
    """Declarative PostgreSQL `EXCLUDE USING <method> (col WITH op, ...) [WHERE (...)]`."""

    elements: tuple[tuple[ColRefArg, str], ...]
    using: IndexMethod | IndexAccessMethod = IndexMethod.GIST
    where_sql: str | None = None
    where_cols: tuple[str, ...] = ()
    where_expr: RustExpr | None = None
    op_extensions: tuple[Extension, ...] = ()

    def __init__(
        self,
        *elements: tuple[ColRefArg, str | InfixOpBase],
        using: IndexMethod | IndexAccessMethod = IndexMethod.GIST,
        where: BoolPredicate | None = None,
    ) -> None:
        if not elements:
            raise SchemaLintError(
                "pg.Exclude(...) requires at least one (column, operator) element."
            )
        validated_using = _validate_index_using(using)
        parsed: list[tuple[ColRefArg, str]] = []
        op_exts: list[Extension] = []
        for elem in elements:
            col_ref, op_sym, ext = _normalize_exclude_element(elem)
            parsed.append((col_ref, op_sym))
            if ext is not None and ext not in op_exts:
                op_exts.append(ext)
        coerced_where = (
            coerce_bool_predicate(where, context="pg.Exclude(..., where=...)")
            if where is not None
            else None
        )
        _set_attrs(
            self,
            elements=tuple(parsed),
            using=validated_using,
            where_sql=coerced_where._rust.to_ddl_sql() if coerced_where is not None else None,
            where_cols=(
                tuple(coerced_where._rust.referenced_columns()) if coerced_where is not None else ()
            ),
            where_expr=coerced_where._rust if coerced_where is not None else None,
            op_extensions=tuple(op_exts),
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class _ColRefsConstraint:
    col_refs: tuple[ColRefArg, ...]

    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        object.__setattr__(self, "col_refs", (first, *rest))


@dataclass(frozen=True, kw_only=True, slots=True)
class Unique(_ColRefsConstraint):
    nulls: UniqueNulls | None = None

    def __init__(
        self, first: ColRefArg, *rest: ColRefArg, nulls: UniqueNulls | None = None
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        super().__init__(first, *rest)
        object.__setattr__(self, "nulls", nulls)


@dataclass(frozen=True, kw_only=True, slots=True)
class TemporalUnique(_ColRefsConstraint):
    def __init__(self, first: ColRefArg, *rest: ColRefArg) -> None:
        if not rest:
            raise SchemaLintError(
                "TemporalUnique requires at least two columns "
                "(one or more key columns plus a trailing range column for WITHOUT OVERLAPS)."
            )
        super().__init__(first, *rest)


def _normalize_policy_roles(roles: Sequence[Role | str]) -> tuple[str, ...]:
    if isinstance(roles, (str, bytes, Role)):
        raise TypeError(
            "pg.Policy(..., roles=...) expects a sequence of Role or str (e.g. roles=(APP_ROLE,))."
        )
    out: list[str] = []
    for entry in roles:
        match entry:
            case Role(name=rname):
                resolved = rname
            case str():
                resolved = (
                    "PUBLIC" if entry.strip().upper() == "PUBLIC" else validate_role_name(entry)
                )
            case _:
                raise TypeError(
                    f"pg.Policy(..., roles=...) entries must be Role or str, "
                    f"got {type(entry).__name__}."
                )
        if resolved not in out:
            out.append(resolved)
    return tuple(out)


def _record_subquery_allow_reason(
    sub: object, reason: str, out: dict[tuple[str | None, str], str]
) -> None:
    targets = (
        getattr(sub, "_source", None),
        *(getattr(j, "target", None) for j in getattr(sub, "_joins", ())),
    )
    for target in targets:
        if (tbl := getattr(target, "table", None)) is not None:
            out[(tbl.__pg_schema__, tbl.__pg_table__)] = reason


def _collect_seq_scan_reasons(expr: object) -> dict[tuple[str | None, str], str]:
    reasons: dict[tuple[str | None, str], str] = {}
    stack = list(getattr(expr, "_subqueries", ()))
    while stack:
        sub = stack.pop()
        if (reason := getattr(sub, "_allow_seq_scan_reason", None)) is not None:
            _record_subquery_allow_reason(sub, reason, reasons)
        for clause in (getattr(sub, "_filter", None), getattr(sub, "_having", None)):
            if clause is not None:
                stack.extend(getattr(clause, "_subqueries", ()))
    return reasons


def _extract_policy_subqueries(expr: ExprBase) -> tuple[PolicySubqueryCheck, ...]:
    raw_subs = expr._rust.policy_subqueries()
    if not raw_subs:
        return ()
    reasons = _collect_seq_scan_reasons(expr)
    return tuple(
        PolicySubqueryCheck(
            schema=sch,
            table=tbl,
            filtered_cols=tuple(cols),
            is_correlated=is_corr,
            allow_seq_scan_reason=reasons.get((sch, tbl)) or reasons.get((None, tbl)),
        )
        for sch, tbl, cols, is_corr in raw_subs
    )


def _compile_policy_predicate(
    expr: BoolPredicate | None, *, label: str
) -> tuple[str | None, RustExpr | None, tuple[PolicySubqueryCheck, ...]]:
    if expr is None:
        return None, None, ()
    coerced = coerce_bool_predicate(expr, context=f"pg.Policy(..., {label}=...)")
    try:
        sql = coerced._rust.to_policy_sql()
    except ValueError as exc:
        raise SchemaLintError(str(exc)) from exc
    return sql, coerced._rust, _extract_policy_subqueries(coerced)


def _validate_policy_clauses(
    cmd: PolicyCmd, using_sql: str | None, with_check_sql: str | None
) -> None:
    if cmd is PolicyCmd.INSERT and using_sql is not None:
        raise SchemaLintError(
            "pg.Policy with cmd=PolicyCmd.INSERT forbids `using`; "
            "PostgreSQL FOR INSERT policies only accept `with_check`."
        )
    if cmd in (PolicyCmd.SELECT, PolicyCmd.DELETE) and with_check_sql is not None:
        raise SchemaLintError(
            f"pg.Policy with cmd=PolicyCmd.{cmd.name} forbids `with_check`; "
            f"PostgreSQL FOR {cmd.value} policies only accept `using`."
        )
    if using_sql is None and with_check_sql is None:
        raise SchemaLintError("pg.Policy requires at least one of `using` or `with_check`.")


@dataclass(frozen=True, kw_only=True, slots=True)
class Policy:
    """Declarative Row-Level Security policy declared inside `Table.__policies__(cls)`."""

    name: str
    cmd: PolicyCmd = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = None
    with_check_sql: str | None = None
    using_expr: RustExpr | None = None
    with_check_expr: RustExpr | None = None
    subquery_checks: tuple[PolicySubqueryCheck, ...] = ()

    def __init__(
        self,
        name: str,
        *,
        cmd: PolicyCmd = PolicyCmd.ALL,
        permissive: bool = True,
        roles: Sequence[Role | str] = (),
        using: BoolPredicate | None = None,
        with_check: BoolPredicate | None = None,
    ) -> None:
        if not isinstance(name, str):
            raise TypeError(f"pg.Policy name must be a str, got {type(name).__name__}.")
        validate_identifier("Policy", name, name)
        _require_enum(cmd, PolicyCmd, param="cmd")
        if not isinstance(permissive, bool):
            raise TypeError(
                f"pg.Policy(..., permissive=...) must be a bool, got {type(permissive).__name__}."
            )
        norm_roles = _normalize_policy_roles(roles)
        using_sql, using_expr, using_subs = _compile_policy_predicate(using, label="using")
        with_check_sql, with_check_expr, check_subs = _compile_policy_predicate(
            with_check, label="with_check"
        )
        _validate_policy_clauses(cmd, using_sql, with_check_sql)
        _set_attrs(
            self,
            name=name,
            cmd=cmd,
            permissive=permissive,
            roles=norm_roles,
            using_sql=using_sql,
            with_check_sql=with_check_sql,
            using_expr=using_expr,
            with_check_expr=with_check_expr,
            subquery_checks=(*using_subs, *check_subs),
        )


type TableConstraint = (
    Unique
    | Index
    | Check
    | ForeignKey
    | TemporalForeignKey
    | TemporalUnique
    | Exclude
    | PartitionBy
    | ExternalPartition
)


@dataclass(frozen=True, kw_only=True, slots=True)
class PlainInheritance:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscriminatedRootInfo:
    discriminator_col: str
    discriminator_spec: DiscriminatorSpec


@dataclass(frozen=True, kw_only=True, slots=True)
class StiVariantInfo[TableClsT]:
    root: TableClsT
    variant: Enum
    discriminator_col: str


type InheritanceInfo[TableClsT] = (
    PlainInheritance | DiscriminatedRootInfo | StiVariantInfo[TableClsT]
)


PLAIN_INHERITANCE = PlainInheritance()


def fixed_variant[TableT](info: InheritanceInfo[TableT]) -> tuple[str, Enum] | None:
    """Return `(discriminator_col, variant)` if this table fixes a single variant."""
    if isinstance(info, StiVariantInfo):
        return (info.discriminator_col, info.variant)
    return None
