"""Safe admin-pool verification of PostgreSQL Row-Level Security `USING` policy branches."""

import hashlib
import inspect
from collections.abc import Callable, Sequence

from pgdorm.typing import (
    Expr,
    LocalSettings,
    PipeHandle,
    ReadPool,
    ResolvedPolicy,
    Role,
    Select,
    SqlBranch,
    SqlBranchKind,
    SqlCallsite,
    SqlCoverageRecorder,
    SqlCoverageReport,
    SqlQueryCoverage,
    Table,
    TxOptions,
)


def _table_key(table: type[Table]) -> str:
    if table.__pg_schema__:
        return f"{table.__pg_schema__}.{table.__pg_table__}"
    return table.__pg_table__


def _table_callsite(table: type[Table]) -> tuple[SqlCallsite, ...]:
    try:
        src = inspect.getsourcefile(table)
        _, line = inspect.getsourcelines(table)
    except OSError, TypeError:
        return ()
    assert src is not None
    return (SqlCallsite(file=src, line=line, function=table.__name__, is_definition=True),)


def _matching_using_policies(
    table: type[Table],
    *,
    role_name: str,
    policies: Sequence[str] | None,
) -> list[ResolvedPolicy]:
    allowed_names = frozenset(policies) if policies is not None else None
    matched: list[ResolvedPolicy] = []
    for pol in table.__pg_resolved_policies__:
        if pol.using_expr is None:
            continue
        if allowed_names is not None and pol.name not in allowed_names:
            continue
        if pol.roles and "PUBLIC" not in pol.roles and role_name not in pol.roles:
            continue
        matched.append(pol)
    return matched


def _build_policy_coverage(
    table: type[Table],
    *,
    tkey: str,
    role_name: str,
    callsites: tuple[SqlCallsite, ...],
    pol: ResolvedPolicy,
    row: tuple[bool | None, bool | None],
) -> tuple[SqlQueryCoverage, str | None]:
    allowed = bool(row[0])
    filtered_out = bool(row[1])
    rkey = f"schema_policy_using:{tkey}:{pol.name}"
    frag = pol.using_sql or pol.name
    branches = (
        SqlBranch(
            branch_id="r0:where_predicate:allowed",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="allowed",
            sql_fragment=frag,
            description=f"POLICY {pol.name} USING allowed row",
            decision_id=0,
        ),
        SqlBranch(
            branch_id="r1:where_predicate:filtered_out",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="filtered_out",
            sql_fragment=frag,
            description=f"POLICY {pol.name} USING filtered out row",
            decision_id=0,
        ),
    )
    hit_mask = (1 if allowed else 0) | (2 if filtered_out else 0)
    qcov = SqlQueryCoverage(
        shape_hash=hashlib.sha256(f"rollup:{rkey}".encode()).hexdigest(),
        sql=f"-- {rkey}",
        op_tag=rkey,
        callsites=callsites,
        branches=branches,
        hit_mask=hit_mask,
        hit_counts=(1 if allowed else 0, 1 if filtered_out else 0),
        executions=1,
    )
    missed = [
        name for name, hit in (("allowed", allowed), ("filtered_out", filtered_out)) if not hit
    ]
    msg = (
        f"  POLICY {pol.name!r} on {table.__name__} (role={role_name!r}) missed: "
        f"{', '.join(missed)} ({frag})"
        if missed
        else None
    )
    return qcov, msg


async def run_rls_coverage(
    admin_pool: ReadPool,
    table: type[Table],
    *,
    role: Role,
    local_settings: LocalSettings | None,
    policies: Sequence[str] | None,
    fail_on_missing: bool,
    select_fn: Callable[[type[Table]], Select[Table]],
    bool_or_fn: Callable[[Expr[bool]], Expr[bool | None]],
) -> SqlCoverageReport:
    """Verify `Policy.using_expr` (`allowed` vs `filtered_out`) via `admin_pool`."""
    if not isinstance(role, Role):
        raise TypeError(
            f"role must be a pg.Role instance, got {type(role).__name__} ({role!r}); "
            "declare roles via pg.Role(...)"
        )
    role_name = role.name
    matched = _matching_using_policies(table, role_name=role_name, policies=policies)
    if not matched:
        suffix = f" and policies={tuple(policies)!r}" if policies is not None else ""
        raise ValueError(
            f"No RLS USING policies on {table.__name__} match role {role_name!r}{suffix}"
        )

    handles: list[tuple[ResolvedPolicy, PipeHandle[tuple[bool | None, bool | None]]]] = []
    with SqlCoverageRecorder.pause():
        async with (
            admin_pool.read_transaction(TxOptions(local_settings=local_settings)) as tx,
            tx.pipeline() as pipe,
        ):
            for pol in matched:
                assert pol.using_expr is not None
                expr: Expr[bool] = Expr(pol.using_expr)
                stmt = select_fn(table).columns(
                    bool_or_fn(expr.is_true()),
                    bool_or_fn(expr.is_not_true()),
                )
                handles.append((pol, pipe.add(stmt)))

    tkey = _table_key(table)
    callsites = _table_callsite(table)
    queries: list[SqlQueryCoverage] = []
    missing_msgs: list[str] = []
    for pol, handle in handles:
        qcov, msg = _build_policy_coverage(
            table,
            tkey=tkey,
            role_name=role_name,
            callsites=callsites,
            pol=pol,
            row=handle.one(),
        )
        queries.append(qcov)
        if msg is not None:
            missing_msgs.append(msg)

    report = SqlCoverageReport(queries=tuple(queries))
    if fail_on_missing and missing_msgs:
        raise AssertionError("Incomplete RLS USING branch coverage:\n" + "\n".join(missing_msgs))
    return report
