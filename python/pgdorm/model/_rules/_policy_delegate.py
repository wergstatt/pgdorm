"""Compile `pg.policy_of(Parent, cmd=...)` into correlated PostgreSQL `EXISTS` RLS predicates."""

from dataclasses import dataclass
from typing import Literal

from pgdorm._pgdorm import RustCompiledQuery, RustExpr
from pgdorm.enums import PolicyCmd
from pgdorm.model._expr import SchemaLintError
from pgdorm.model._fields import ColBase, PolicyOf, PolicySubqueryCheck, ResolvedPolicy
from pgdorm.model._rules._rules_columns import SchemaTableCls


@dataclass(frozen=True, kw_only=True, slots=True)
class _PolicyExistsSelectSpec:
    """Minimal `_SelectCompileSpecProto` for `SELECT 1 FROM parent WHERE ...` inside `EXISTS`."""

    schema: str | None
    table: str
    columns: list[tuple[str | None, str]]
    joins: None = None
    filter: RustExpr | None = None
    order_by: None = None
    limit: None = None
    offset: None = None
    tag: None = None
    table_alias: None = None
    select_exprs: list[tuple[RustExpr, str | None]] | None = None
    group_by: None = None
    having: None = None
    for_lock: None = None
    is_cte_ref: bool = False
    unnest_from: None = None
    distinct: None = None
    from_func: None = None


def _matches_fk_target(child: SchemaTableCls, parent: SchemaTableCls, col: ColBase) -> bool:
    if col.fk is None:
        return False
    fk_schema = col.fk.ref_schema or child.__pg_schema__
    parent_schema = parent.__pg_schema__ or child.__pg_schema__
    return col.fk.ref_table == parent.__pg_table__ and fk_schema == parent_schema


def _resolve_fk_to_parent(
    cls: SchemaTableCls, parent: SchemaTableCls, via: ColBase | None
) -> tuple[str, str]:
    if parent is cls:
        raise SchemaLintError(
            f"{cls.__name__}: cyclic pg.policy_of({parent.__name__}) cannot delegate to itself"
        )
    if parent.__pg_table__ == cls.__pg_table__:
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({parent.__name__}) cannot correlate tables sharing "
            f"unqualified name {cls.__pg_table__!r}; write an explicit aliased EXISTS policy"
        )
    if via is not None:
        own_col = cls.__pg_columns__.get(via.name)
        if own_col is None or own_col.owner is not via.owner:
            raise SchemaLintError(
                f"{cls.__name__}: pg.policy_of({parent.__name__}, via=...) column "
                f"{via.owner.__name__}.{via.name} does not belong to {cls.__name__}"
            )
        if not _matches_fk_target(cls, parent, own_col):
            raise SchemaLintError(
                f"{cls.__name__}: pg.policy_of({parent.__name__}, "
                f"via={cls.__name__}.{own_col.name}) "
                f"is not a foreign key referencing {parent.__name__}"
            )
        assert own_col.fk is not None
        return own_col.name, own_col.fk.ref_column
    matches = [c for c in cls.__pg_columns__.values() if _matches_fk_target(cls, parent, c)]
    if not matches:
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({parent.__name__}) found no foreign key from "
            f"{cls.__name__} to {parent.__name__}"
        )
    if len(matches) > 1:
        names = ", ".join(f"{cls.__name__}.{c.name}" for c in matches)
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({parent.__name__}) is ambiguous ({len(matches)} FKs: "
            f"{names}); pass via={cls.__name__}.<column>"
        )
    assert matches[0].fk is not None
    return matches[0].name, matches[0].fk.ref_column


def _roles_covered(child_roles: tuple[str, ...], parent_roles: tuple[str, ...]) -> bool:
    if not parent_roles or "PUBLIC" in parent_roles:
        return True
    if not child_roles or "PUBLIC" in child_roles:
        return False
    return set(child_roles) <= set(parent_roles)


def _parent_clause_expr(pol: ResolvedPolicy, cmd: PolicyCmd) -> RustExpr | None:
    if cmd in (PolicyCmd.SELECT, PolicyCmd.DELETE):
        return pol.using_expr
    if cmd is PolicyCmd.INSERT:
        return pol.with_check_expr if pol.with_check_expr is not None else pol.using_expr
    if pol.using_expr is not None and pol.with_check_expr is not None:
        return RustExpr.binary(pol.using_expr, "AND", pol.with_check_expr)
    return pol.using_expr if pol.using_expr is not None else pol.with_check_expr


def _fold_binary(exprs: list[RustExpr], op: Literal["AND", "OR"]) -> RustExpr:
    acc = exprs[0]
    for nxt in exprs[1:]:
        acc = RustExpr.binary(acc, op, nxt)
    return acc


def _record_inherited_reasons(
    pol: ResolvedPolicy, inherited_reasons: dict[tuple[str | None, str], str]
) -> None:
    for sub in pol.subquery_checks:
        if sub.allow_seq_scan_reason is not None:
            inherited_reasons[(sub.schema, sub.table)] = sub.allow_seq_scan_reason


def _combine_parent_policies(
    cls: SchemaTableCls,
    parent: SchemaTableCls,
    cmd: PolicyCmd,
    child_roles: tuple[str, ...],
) -> tuple[RustExpr, dict[tuple[str | None, str], str]]:
    permissive: list[RustExpr] = []
    restrictive: list[RustExpr] = []
    inherited_reasons: dict[tuple[str | None, str], str] = {}
    for pol in parent.__pg_resolved_policies__:
        if pol.cmd not in (PolicyCmd.ALL, cmd) or not _roles_covered(child_roles, pol.roles):
            continue
        expr = _parent_clause_expr(pol, cmd)
        if expr is None:
            continue
        (permissive if pol.permissive else restrictive).append(expr)
        _record_inherited_reasons(pol, inherited_reasons)
    if not permissive:
        roles_desc = ", ".join(child_roles) if child_roles else "PUBLIC"
        raise SchemaLintError(
            f"{cls.__name__}: pg.policy_of({parent.__name__}, cmd=PolicyCmd.{cmd.name}) found no "
            f"matching permissive policy on {parent.__name__} covering role(s) ({roles_desc})"
        )
    combined = _fold_binary(permissive, "OR")
    if restrictive:
        combined = RustExpr.binary(combined, "AND", _fold_binary(restrictive, "AND"))
    return combined, inherited_reasons


def resolve_policy_delegate(
    cls: SchemaTableCls,
    delegate: PolicyOf,
    *,
    child_roles: tuple[str, ...],
) -> tuple[str, RustExpr, tuple[PolicySubqueryCheck, ...]]:
    """Expand a `PolicyOf` delegate into correlated `EXISTS (...)` SQL, AST, and lint checks."""
    # typing-boundary: policy_of() validated delegate.parent is a concrete Table subclass
    parent: SchemaTableCls = delegate.parent  # ty: ignore[invalid-assignment]
    fk_col, parent_pk = _resolve_fk_to_parent(cls, parent, delegate.via)
    parent_expr, inherited_reasons = _combine_parent_policies(
        cls, parent, delegate.cmd, child_roles
    )
    join_eq = RustExpr.binary(
        RustExpr.column(parent_pk, parent.__pg_table__),
        "=",
        RustExpr.column(fk_col, cls.__pg_table__),
    )
    subq = RustCompiledQuery.compile_select(
        _PolicyExistsSelectSpec(
            schema=parent.__pg_schema__,
            table=parent.__pg_table__,
            columns=[],
            select_exprs=[(RustExpr.param(1, "int4"), None)],
            filter=RustExpr.binary(join_eq, "AND", parent_expr),
        )
    )
    exists_rust = RustExpr.exists(subq)
    sql = exists_rust.to_policy_sql()
    raw_subs = exists_rust.policy_subqueries()
    sub_checks = tuple(
        PolicySubqueryCheck(
            schema=sch,
            table=tbl,
            filtered_cols=tuple(cols),
            is_correlated=is_corr,
            allow_seq_scan_reason=(
                inherited_reasons.get((sch, tbl)) or inherited_reasons.get((None, tbl))
            ),
        )
        for sch, tbl, cols, is_corr in raw_subs
    )
    return sql, exists_rust, sub_checks
