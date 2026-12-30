"""Live Row-Level Security `USING` policy branch coverage verification (`assert_rls_coverage`)."""

import hashlib
import operator
from collections.abc import Sequence
from functools import reduce
from pathlib import Path
from typing import Protocol, runtime_checkable

from pgdorm.testing._root import pgd
from pgdorm.typing import (
    LocalSettings,
    ReadPool,
    ResolvedPolicy,
    Role,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    Table,
)


def _table_key(table: type[Table]) -> str:
    meta = table.__pg_meta__
    return f"{meta.schema}.{meta.table}" if meta.schema else meta.table


def _table_callsite(table: type[Table]) -> tuple[SqlCallsite, ...]:
    loc: object = table.__pg_meta__.source_location
    if not isinstance(loc, tuple) or len(loc) not in (2, 3):
        return ()
    file_path = loc[0]
    lineno = loc[1]
    fn = loc[2] if len(loc) == 3 else table.__name__
    if isinstance(file_path, str) and isinstance(lineno, int) and isinstance(fn, str):
        return (SqlCallsite(file=Path(file_path), line=lineno, function=fn, is_definition=True),)
    return ()


def _policy_applies_to_role(pol: ResolvedPolicy, role_name: str) -> bool:
    if not pol.roles:
        return True
    return role_name in pol.roles or "PUBLIC" in pol.roles


def _policy_matches_delegate_roles(
    parent_roles: tuple[str, ...], child_roles: tuple[str, ...]
) -> bool:
    if not parent_roles or "PUBLIC" in parent_roles:
        return True
    if not child_roles or "PUBLIC" in child_roles:
        return False
    return set(child_roles) <= set(parent_roles)


def _policy_matches_cmd(parent_cmd: object, target_cmd: object) -> bool:
    all_cmd = pgd.enums.PolicyCmd.ALL
    return parent_cmd is all_cmd or target_cmd is all_cmd or parent_cmd is target_cmd


def _has_using_clause(pol: ResolvedPolicy) -> bool:
    return pol.using_expr is not None or pol.using_delegate is not None or pol.using_sql is not None


def _matching_using_policies(
    table: type[Table],
    role: Role,
    policies: Sequence[str] | None,
) -> list[ResolvedPolicy]:
    wanted = set(policies) if policies is not None else None
    matched: list[ResolvedPolicy] = []
    for pol in table.__pg_meta__.resolved_policies:
        if not _has_using_clause(pol):
            continue
        if wanted is not None and pol.name not in wanted:
            continue
        if _policy_applies_to_role(pol, role.name):
            matched.append(pol)
    return matched


def _find_delegate_fk(
    table: type[Table], parent: type[Table], via_col_name: str | None
) -> tuple[str, str] | None:
    parent_meta = parent.__pg_meta__
    matching = [
        fk
        for fk in table.__pg_meta__.resolved_fks
        if len(fk.columns) == 1
        and fk.ref_table == parent_meta.table
        and fk.ref_schema == parent_meta.schema
    ]
    if via_col_name is not None:
        exact = [fk for fk in matching if fk.columns == (via_col_name,)]
        return (exact[0].columns[0], exact[0].ref_columns[0]) if exact else None
    if len(matching) != 1:
        return None
    return matching[0].columns[0], matching[0].ref_columns[0]


def _wrap_expr(raw: object) -> pgd.Expr[bool]:
    return raw if isinstance(raw, pgd.Expr) else pgd.Expr(raw)


def _resolve_parent_clause_expr(
    parent: type[Table],
    p_pol: ResolvedPolicy,
    target_cmd: object,
    visited: frozenset[type[Table]],
) -> pgd.Expr[bool] | None:
    prefer_wc = target_cmd in (pgd.enums.PolicyCmd.INSERT, pgd.enums.PolicyCmd.UPDATE)
    if prefer_wc:
        if p_pol.with_check_expr is not None:
            return _wrap_expr(p_pol.with_check_expr)
        if p_pol.with_check_delegate is not None:
            return _resolve_delegate_expr(parent, p_pol, p_pol.with_check_delegate, visited)
    return _resolve_policy_using_expr(parent, p_pol, visited)


@runtime_checkable
class _ViaColProto(Protocol):
    @property
    def name(self) -> str: ...


@runtime_checkable
class _PolicyOfProto(Protocol):
    @property
    def target(self) -> object: ...
    @property
    def via(self) -> _ViaColProto | None: ...
    @property
    def cmd(self) -> object: ...


def _parent_has_applicable_clause(p_pol: ResolvedPolicy, target_cmd: object) -> bool:
    if target_cmd in (pgd.enums.PolicyCmd.INSERT, pgd.enums.PolicyCmd.UPDATE):
        return (
            p_pol.with_check_expr is not None
            or p_pol.with_check_delegate is not None
            or p_pol.with_check_sql is not None
            or _has_using_clause(p_pol)
        )
    return _has_using_clause(p_pol)


def _combine_parent_policy_exprs(
    target: type[Table],
    child_roles: tuple[str, ...],
    target_cmd: object,
    visited: frozenset[type[Table]],
) -> pgd.Expr[bool] | None:
    permissive: list[pgd.Expr[bool]] = []
    restrictive: list[pgd.Expr[bool]] = []
    for p_pol in target.__pg_meta__.resolved_policies:
        if not _policy_matches_cmd(p_pol.cmd, target_cmd):
            continue
        if not _policy_matches_delegate_roles(p_pol.roles, child_roles):
            continue
        if not _parent_has_applicable_clause(p_pol, target_cmd):
            continue
        p_expr = _resolve_parent_clause_expr(target, p_pol, target_cmd, visited)
        if p_expr is None:
            return None
        (permissive if p_pol.permissive else restrictive).append(p_expr)
    if not permissive:
        return None
    combined = reduce(operator.or_, permissive)
    for r_expr in restrictive:
        combined = combined & r_expr
    return combined


def _resolve_delegate_expr(
    table: type[Table],
    child_pol: ResolvedPolicy,
    delegate: object,
    visited: frozenset[type[Table]],
) -> pgd.Expr[bool] | None:
    if not isinstance(delegate, _PolicyOfProto):
        return None
    target = delegate.target
    if not (isinstance(target, type) and issubclass(target, Table)) or target in visited:
        return None
    via_name = delegate.via.name if delegate.via is not None else None
    fk_cols = _find_delegate_fk(table, target, via_name)
    if fk_cols is None:
        return None
    combined = _combine_parent_policy_exprs(
        target, child_pol.roles, delegate.cmd, visited | {table}
    )
    if combined is None:
        return None
    child_col = table.__pg_meta__.columns[fk_cols[0]]
    parent_col = target.__pg_meta__.columns[fk_cols[1]]
    subq = (
        pgd.select(target)
        .unfiltered(reason="RLS policy_of delegation evaluates parent policy directly")
        .where((parent_col == child_col) & combined)
    )
    return pgd.exists(subq)


def _resolve_policy_using_expr(
    table: type[Table],
    pol: ResolvedPolicy,
    visited: frozenset[type[Table]] = frozenset(),
) -> pgd.Expr[bool] | None:
    if pol.using_expr is not None:
        return _wrap_expr(pol.using_expr)
    if pol.using_delegate is not None:
        return _resolve_delegate_expr(table, pol, pol.using_delegate, visited)
    return None


def _build_policy_coverage(
    pol: ResolvedPolicy,
    tbl_key: str,
    callsites: tuple[SqlCallsite, ...],
    allowed_cnt: int,
    filtered_cnt: int,
) -> tuple[SqlQueryCoverage, list[str]]:
    pol_name = pol.name
    sql_frag = pol.using_sql or pol_name
    tag = f"schema_policy_using:{tbl_key}:{pol_name}"
    shape_hash = hashlib.sha256(tag.encode("utf-8")).hexdigest()[:16]
    branches = (
        SqlBranch(
            branch_id=f"rls:{pol_name}:allowed",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="allowed",
            sql_fragment=sql_frag,
            description=f"RLS policy `{pol_name}` allows row",
            decision_id=0,
        ),
        SqlBranch(
            branch_id=f"rls:{pol_name}:filtered_out",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="filtered_out",
            sql_fragment=sql_frag,
            description=f"RLS policy `{pol_name}` filters out row",
            decision_id=0,
        ),
    )
    a_hit = 1 if allowed_cnt > 0 else 0
    f_hit = 1 if filtered_cnt > 0 else 0
    query = SqlQueryCoverage(
        shape_hash=shape_hash,
        sql=f"-- {tag}",
        op_tag=tag,
        callsites=callsites,
        branches=branches,
        hit_mask=a_hit | (f_hit << 1),
        hit_counts=(a_hit, f_hit),
        executions=1,
    )
    missing: list[str] = []
    if allowed_cnt == 0:
        missing.append(f"{tbl_key}.{pol.name}: missing `allowed` row")
    if filtered_cnt == 0:
        missing.append(f"{tbl_key}.{pol.name}: missing `filtered_out` row")
    return query, missing


async def assert_rls_coverage(
    admin_pool: ReadPool,
    table: type[Table],
    *,
    role: Role,
    local_settings: LocalSettings | None = None,
    policies: Sequence[str] | None = None,
    fail_on_missing: bool = True,
) -> SqlCoverageReport:
    if not isinstance(role, pgd.Role):
        raise TypeError(f"role must be a pg.Role instance, got {type(role).__name__}")
    matched = _matching_using_policies(table, role, policies)
    if not matched:
        suffix = f" and policies={tuple(policies)!r}" if policies is not None else ""
        raise ValueError(
            f"No RLS USING policies on {_table_key(table)!r} match role {role.name!r}{suffix}"
        )

    tbl_key = _table_key(table)
    resolved_pairs: list[tuple[ResolvedPolicy, pgd.Expr[bool]]] = []
    for pol in matched:
        using_e = _resolve_policy_using_expr(table, pol)
        if using_e is None:
            raise ValueError(
                f"RLS USING policy {pol.name!r} on {tbl_key!r} cannot be checked: "
                "it has no typed Python expression or resolvable pg.policy_of(...) chain"
            )
        resolved_pairs.append((pol, using_e))

    callsites = _table_callsite(table)
    tx_opts = (
        pgd.TxOptions(local_settings=dict(local_settings.items()))
        if local_settings is not None
        else None
    )

    with SqlCoverageRecorder.pause():
        async with admin_pool.read_transaction(tx_opts) as rtx, rtx.pipeline() as pipe:
            handles = [
                (
                    pol,
                    pipe.add(
                        pgd.select(table).columns(
                            pgd.fn.count().filter(using_e),
                            pgd.fn.count().filter(~using_e),
                        )
                    ),
                )
                for pol, using_e in resolved_pairs
            ]

    queries: list[SqlQueryCoverage] = []
    missing_msgs: list[str] = []
    for pol, handle in handles:
        row = handle.one()
        q, missed = _build_policy_coverage(
            pol, tbl_key, callsites, int(row[0] or 0), int(row[1] or 0)
        )
        queries.append(q)
        missing_msgs.extend(missed)

    report = SqlCoverageReport(queries=tuple(queries))
    if fail_on_missing and missing_msgs:
        raise AssertionError("RLS policy coverage incomplete:\n  " + "\n  ".join(missing_msgs))
    return report
