"""Live Row-Level Security `USING` policy branch coverage verification (`assert_rls_coverage`)."""

import hashlib
from collections.abc import Sequence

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
    schema = getattr(table, "__pg_schema__", None)
    name = str(table.__pg_table__)
    return f"{schema}.{name}" if schema else name


def _table_callsite(table: type[object]) -> tuple[SqlCallsite, ...]:
    loc = getattr(table, "__pg_source_location__", None)
    if not isinstance(loc, tuple) or len(loc) not in (2, 3):
        return ()
    file_path = loc[0]
    lineno = loc[1]
    fn = loc[2] if len(loc) == 3 else table.__name__
    if isinstance(file_path, str) and isinstance(lineno, int) and isinstance(fn, str):
        return (SqlCallsite(file=file_path, line=lineno, function=fn, is_definition=True),)
    return ()


def _policy_applies_to_role(pol: object, role_name: str) -> bool:
    roles: tuple[str, ...] = getattr(pol, "roles", ())
    if not roles:
        return True
    return role_name in roles or "PUBLIC" in roles


def _matching_using_policies(
    table: type[Table],
    role: Role,
    policies: Sequence[str] | None,
) -> list[ResolvedPolicy]:
    resolved: Sequence[ResolvedPolicy] = getattr(table, "__pg_resolved_policies__", ())
    wanted = set(policies) if policies is not None else None
    matched: list[ResolvedPolicy] = []
    for pol in resolved:
        if pol.using_expr is None:
            continue
        if wanted is not None and pol.name not in wanted:
            continue
        if _policy_applies_to_role(pol, role.name):
            matched.append(pol)
    return matched


def _build_policy_coverage(
    pol: ResolvedPolicy,
    tbl_key: str,
    callsites: tuple[SqlCallsite, ...],
    allowed_cnt: int,
    filtered_cnt: int,
) -> tuple[SqlQueryCoverage, list[str]]:
    pol_name = str(getattr(pol, "name", ""))
    sql_frag = str(getattr(pol, "using_sql", None) or pol_name)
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
    callsites = _table_callsite(table)
    tx_opts = (
        pgd.TxOptions(local_settings=dict(local_settings.items()))
        if local_settings is not None
        else None
    )

    with SqlCoverageRecorder.pause():
        async with admin_pool.read_transaction(tx_opts) as rtx, rtx.pipeline() as pipe:
            handles = []
            for pol in matched:
                raw_expr = pol.using_expr
                using_e = pgd.Expr(raw_expr) if not isinstance(raw_expr, pgd.Expr) else raw_expr
                handles.append(
                    (
                        pol,
                        pipe.add(
                            pgd.select(table).columns(
                                pgd.count().filter(using_e),
                                pgd.count().filter(~using_e),
                            )
                        ),
                    )
                )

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


__all__ = [
    "_table_callsite",
    "_table_key",
    "assert_rls_coverage",
]
