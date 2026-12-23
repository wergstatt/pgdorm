"""Table constraint, FK, RLS policy, and inheritance descriptor declarations."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from pgdorm._pgdorm import RustExpr
from pgdorm.enums import (
    DeferMode,
    OnDelete,
    PolicyCmd,
    UniqueNulls,
    _require_enum,
    _require_opt_enum,
)
from pgdorm.model._expr import (
    BoolPredicate,
    DiscriminatorSpec,
    ExprBase,
    PgValue,
    Role,
    SchemaLintError,
    TableRef,
    ValueExpr,
    coerce_bool_predicate,
    validate_fk_options,
    validate_identifier,
    validate_role_name,
)
from pgdorm.model._fields._columns import Col, ColBase
from pgdorm.model._fields._indexes import (
    ColRefArg,
    Exclude,
    ExternalPartition,
    Index,
    _set_attrs,
)
from pgdorm.model._fields._ir_specs import (
    PartitionBy,
    PolicySubqueryCheck,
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
    defer: DeferMode = DeferMode.NOT_DEFERRABLE
    enforced: bool = True

    def __init__(
        self,
        local_refs: tuple[ColRefArg, ...],
        ref_cols: tuple[ColRefArg, ...],
        *,
        on_delete: OnDelete | SetNull,
        auto_index: bool = True,
        defer: DeferMode = DeferMode.NOT_DEFERRABLE,
        enforced: bool = True,
    ) -> None:
        if not isinstance(on_delete, SetNull):
            _require_enum(on_delete, OnDelete, param="on_delete")
        validate_fk_options(None, defer=defer)
        _set_attrs(
            self,
            local_refs=local_refs,
            ref_cols=ref_cols,
            on_delete=on_delete,
            auto_index=auto_index,
            defer=defer,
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
        defer: DeferMode = DeferMode.NOT_DEFERRABLE,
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
            defer=defer,
            enforced=enforced,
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


def _validate_policy_clauses(cmd: PolicyCmd, *, has_using: bool, has_with_check: bool) -> None:
    if cmd is PolicyCmd.INSERT and has_using:
        raise SchemaLintError(
            "pg.Policy with cmd=PolicyCmd.INSERT forbids `using`; "
            "PostgreSQL FOR INSERT policies only accept `with_check`."
        )
    if cmd in (PolicyCmd.SELECT, PolicyCmd.DELETE) and has_with_check:
        raise SchemaLintError(
            f"pg.Policy with cmd=PolicyCmd.{cmd.name} forbids `with_check`; "
            f"PostgreSQL FOR {cmd.value} policies only accept `using`."
        )
    if not has_using and not has_with_check:
        raise SchemaLintError("pg.Policy requires at least one of `using` or `with_check`.")


@dataclass(frozen=True, kw_only=True, slots=True)
class PolicyOf:
    """Deferred RLS policy delegation resolved against a parent `pg.Table`'s policies."""

    parent: TableRef
    cmd: PolicyCmd = PolicyCmd.SELECT
    via: ColBase | None = None


def policy_of(
    parent: TableRef,
    *,
    cmd: PolicyCmd = PolicyCmd.SELECT,
    via: ColBase | None = None,
) -> PolicyOf:
    """Delegate a child table's RLS policy clause to `parent`'s policies for `cmd`.

    Expands to an indexed correlated `EXISTS (SELECT 1 FROM parent WHERE parent.pk = child.fk
    AND (<parent_policy_expr>))` combining matching permissive (`OR`) and restrictive (`AND`)
    policies for the child policy's roles.
    """
    if (
        not isinstance(parent, type)
        or not hasattr(parent, "__pg_table__")
        or not hasattr(parent, "__pg_resolved_policies__")
        or getattr(parent, "__pg_abstract__", False)
        or getattr(parent, "__pg_is_type_table__", False)
    ):
        raise TypeError(f"pg.policy_of() requires a concrete pg.Table subclass, got {parent!r}")
    _require_enum(cmd, PolicyCmd, param="cmd")
    if via is not None:
        if not isinstance(via, ColBase):
            raise TypeError(
                f"pg.policy_of(..., via=...) expects a Col descriptor, got {type(via).__name__}"
            )
        if via.table_alias is not None:
            raise SchemaLintError(
                f"pg.policy_of(..., via=...) does not accept aliased column "
                f"{via.table_alias}.{via.name}"
            )
    return PolicyOf(parent=parent, cmd=cmd, via=via)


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
    using_delegate: PolicyOf | None = None
    with_check_delegate: PolicyOf | None = None

    def __init__(
        self,
        name: str,
        *,
        cmd: PolicyCmd = PolicyCmd.ALL,
        permissive: bool = True,
        roles: Sequence[Role | str] = (),
        using: BoolPredicate | PolicyOf | None = None,
        with_check: BoolPredicate | PolicyOf | None = None,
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
        _validate_policy_clauses(
            cmd, has_using=using is not None, has_with_check=with_check is not None
        )
        using_del = using if isinstance(using, PolicyOf) else None
        check_del = with_check if isinstance(with_check, PolicyOf) else None
        using_sql, using_expr, using_subs = (
            (None, None, ())
            if isinstance(using, PolicyOf)
            else _compile_policy_predicate(using, label="using")
        )
        with_check_sql, with_check_expr, check_subs = (
            (None, None, ())
            if isinstance(with_check, PolicyOf)
            else _compile_policy_predicate(with_check, label="with_check")
        )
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
            using_delegate=using_del,
            with_check_delegate=check_del,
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
