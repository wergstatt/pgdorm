from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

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
from pgdorm.model._expr import Expr, ExprBase
from pgdorm.model._expr_ops import OrderSpec, ValueExpr
from pgdorm.model._ir_specs import (
    PartitionBy,
    PolicySubqueryCheck,
)
from pgdorm.model._rbac import Role, validate_identifier, validate_role_name
from pgdorm.model._types import PgValue, SchemaLintError, validate_qual_ident

type ColRefArg = ColBase


def _set_attrs(obj: object, **attrs: object) -> None:
    for k, v in attrs.items():
        object.__setattr__(obj, k, v)


@dataclass(frozen=True, kw_only=True, slots=True)
class _IndexOrder:
    col_ref: ColRefArg
    desc: bool = False
    nulls_first: bool = False
    nulls_last: bool = False


type IndexColArg = ColRefArg | _IndexOrder | OrderSpec | ExprBase


def canonical_index_order(*, desc: bool, nulls_first: bool, nulls_last: bool) -> IndexOrder:
    if nulls_first and nulls_last:
        raise ValueError("Index column cannot specify both nulls_first=True and nulls_last=True.")
    if desc:
        return IndexOrder.DESC_NULLS_LAST if nulls_last else IndexOrder.DESC
    return IndexOrder.ASC_NULLS_FIRST if nulls_first else IndexOrder.ASC


@dataclass(frozen=True, kw_only=True, slots=True)
class Index:
    """Declarative table-level index (B-tree/GIN/GiST/BRIN/Hash, expressions, opclass, `where=`)."""

    col_refs: tuple[IndexColArg, ...]
    unique: bool = False
    nulls: UniqueNulls | None = None
    where_sql: str | None = None
    using: IndexMethod = IndexMethod.BTREE
    opclass: str | None = None

    def __init__(
        self,
        first: IndexColArg,
        *rest: IndexColArg,
        unique: bool = False,
        nulls: UniqueNulls | None = None,
        where: Expr[bool] | None = None,
        using: IndexMethod = IndexMethod.BTREE,
        opclass: str | None = None,
    ) -> None:
        _require_opt_enum(nulls, UniqueNulls, param="nulls")
        _require_enum(using, IndexMethod, param="using")
        match where:
            case None:
                where_sql: str | None = None
            case ExprBase():
                where_sql = where._rust.to_ddl_sql()
            case _:
                raise TypeError(
                    "pg.Index(..., where=...) expects a typed pg.Expr[bool], "
                    f"got {type(where).__name__}."
                )
        _set_attrs(
            self,
            col_refs=(first, *rest),
            unique=unique,
            nulls=nulls,
            where_sql=where_sql,
            using=using,
            opclass=validate_qual_ident("opclass", opclass) if opclass is not None else None,
        )

    @staticmethod
    def asc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=False, nulls_first=nulls_first, nulls_last=nulls_last)

    @staticmethod
    def desc(col: ColRefArg, *, nulls_first: bool = False, nulls_last: bool = False) -> _IndexOrder:
        return _IndexOrder(col_ref=col, desc=True, nulls_first=nulls_first, nulls_last=nulls_last)


@dataclass(frozen=True, kw_only=True, slots=True)
class Check:
    expr_sql: str
    enforced: bool = True

    def __init__(self, predicate: Expr[bool], *, enforced: bool = True) -> None:
        if not isinstance(predicate, ExprBase):
            raise TypeError(
                f"pg.Check(...) expects a typed pg.Expr[bool] predicate, got "
                f"{type(predicate).__name__}. Use `@classmethod def __constraints__(cls)` with "
                "column expressions such as `pg.Check(cls.retries >= 0)`."
            )
        object.__setattr__(self, "expr_sql", predicate._rust.to_ddl_sql())
        object.__setattr__(self, "enforced", enforced)


@dataclass(frozen=True, kw_only=True, slots=True)
class Generated:
    """Typed expression binding for a `pg.generated()` column inside `__generated__(cls)`."""

    col: ColBase
    expr_sql: str

    def __init__[T: PgValue](self, col: Col[T], expr: ValueExpr[T]) -> None:
        if not isinstance(col, ColBase):
            raise TypeError(
                f"pg.Generated(col, expr) expects a Col descriptor, got {type(col).__name__}"
            )
        match expr:
            case ColBase():
                sql = expr._rust_col().to_ddl_sql()
            case ExprBase():
                sql = expr._rust.to_ddl_sql()
            case _:
                raise TypeError(
                    f"pg.Generated(col, expr) expects a typed pg.Expr or Col, got "
                    f"{type(expr).__name__}"
                )
        object.__setattr__(self, "col", col)
        object.__setattr__(self, "expr_sql", sql)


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
    expr: Expr[bool] | Col[bool] | None, *, label: str
) -> tuple[str | None, tuple[PolicySubqueryCheck, ...]]:
    match expr:
        case None:
            return None, ()
        case ColBase():
            if expr.pg_type != "bool":
                raise TypeError(
                    f"pg.Policy(..., {label}=...) expects a boolean Col[bool] or Expr[bool], "
                    f"got Col with PG type {expr.pg_type!r}."
                )
            return expr._rust_col().to_policy_sql(), ()
        case ExprBase():
            try:
                sql = expr._rust.to_policy_sql()
            except ValueError as exc:
                raise SchemaLintError(str(exc)) from exc
            return sql, _extract_policy_subqueries(expr)
        case _:
            raise TypeError(
                f"pg.Policy(..., {label}=...) expects a typed pg.Expr[bool] or pg.Col[bool], "
                f"got {type(expr).__name__}."
            )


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
    """Declarative Row-Level Security policy declared inside `Table.__constraints__(cls)`."""

    name: str
    cmd: PolicyCmd = PolicyCmd.ALL
    permissive: bool = True
    roles: tuple[str, ...] = ()
    using_sql: str | None = None
    with_check_sql: str | None = None
    subquery_checks: tuple[PolicySubqueryCheck, ...] = ()

    def __init__(
        self,
        name: str,
        *,
        cmd: PolicyCmd = PolicyCmd.ALL,
        permissive: bool = True,
        roles: Sequence[Role | str] = (),
        using: Expr[bool] | Col[bool] | None = None,
        with_check: Expr[bool] | Col[bool] | None = None,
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
        using_sql, using_subs = _compile_policy_predicate(using, label="using")
        with_check_sql, check_subs = _compile_policy_predicate(with_check, label="with_check")
        _validate_policy_clauses(cmd, using_sql, with_check_sql)
        _set_attrs(
            self,
            name=name,
            cmd=cmd,
            permissive=permissive,
            roles=norm_roles,
            using_sql=using_sql,
            with_check_sql=with_check_sql,
            subquery_checks=(*using_subs, *check_subs),
        )


type TableConstraint = Unique | Index | Check | ForeignKey | TemporalUnique | PartitionBy | Policy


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
