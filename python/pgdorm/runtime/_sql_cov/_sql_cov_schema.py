"""Schema-side SQL coverage rollups for `Check`, `Exclude`, `Policy`, and `Generated`."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol, runtime_checkable

from pgdorm.enums import PolicyCmd, SqlBranchKind
from pgdorm.model import ColBase, Expr, ExprNode, Table, TableInfo
from pgdorm.query import count, select
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._sql_cov._report_model import SqlBranch

type _RollupCallback = Callable[[type[object], str, tuple[SqlBranch, ...], list[bool]], None]


class _SilentSchemaEngine(Protocol):
    def execute_compiled_silent(
        self, compiled: object
    ) -> Awaitable[tuple[Sequence[object], int | None]]: ...


@runtime_checkable
class _HasConstraintName(Protocol):
    constraint_name: str | None


@runtime_checkable
class _HasSqlstate(Protocol):
    sqlstate: str | None


def cols_for_tables[T: type[object]](
    tables: Sequence[T],
    getter: Callable[[T], tuple[str, ...]],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out: dict[str, tuple[str, ...]] = {}
    for tbl in tables:
        cols = getter(tbl)
        meta = TableInfo.try_of(tbl)
        if meta is None or not meta.table:
            continue
        out[meta.table] = cols
        if meta.schema:
            out[f"{meta.schema}.{meta.table}"] = cols
    return tuple(sorted(out.items()))


async def _exec_silent_rows(engine: _SilentSchemaEngine, compiled: object) -> list[object] | None:
    try:
        rows, _ = await engine.execute_compiled_silent(compiled)
    except Exception:  # noqa: BLE001 — shadow schema probes must never fail user DML
        return None
    return list(rows)


def _record_check_outcomes(
    tbl: type[object],
    tbl_key: str,
    *,
    wrote_rows: bool,
    exc: object,
    record_rollup: _RollupCallback,
) -> None:
    meta = TableInfo.of(tbl)
    violated_name = exc.constraint_name if isinstance(exc, _HasConstraintName) else None
    for chk in meta.resolved_checks:
        if not chk.enforced or chk.expr is None:
            continue
        rkey = f"schema_check:{tbl_key}:{chk.name}"
        frag = str(chk.expr_sql or chk.name)
        branches = (
            SqlBranch(
                branch_id=f"ck:{chk.name}:passed",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="passed",
                sql_fragment=frag,
                description=f"CHECK `{chk.name}` passed",
                decision_id=0,
            ),
            SqlBranch(
                branch_id=f"ck:{chk.name}:violated",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="violated",
                sql_fragment=frag,
                description=f"CHECK `{chk.name}` violated",
                decision_id=0,
            ),
        )
        if violated_name == chk.name:
            record_rollup(tbl, rkey, branches, [False, True])
        elif exc is None and wrote_rows:
            record_rollup(tbl, rkey, branches, [True, False])


def _record_exclude_violation(
    tbl: type[object],
    tbl_key: str,
    exc: object,
    record_rollup: _RollupCallback,
) -> None:
    violated_name = exc.constraint_name if isinstance(exc, _HasConstraintName) else None
    meta = TableInfo.try_of(tbl)
    if not violated_name or meta is None:
        return
    for ex in meta.resolved_excludes:
        if ex.name != violated_name or ex.where_expr is None:
            continue
        rkey = f"schema_exclude:{tbl_key}:{ex.name}"
        frag = str(ex.where_sql or ex.name)
        branches = _exclude_branches(ex.name, frag)
        record_rollup(tbl, rkey, branches, [False, False, True])


def _exclude_branches(name: str, frag: str) -> tuple[SqlBranch, ...]:
    return (
        SqlBranch(
            branch_id=f"ex:{name}:checked",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="checked",
            sql_fragment=frag,
            description=f"EXCLUDE `{name}` predicate matched",
            decision_id=0,
        ),
        SqlBranch(
            branch_id=f"ex:{name}:exempt",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="exempt",
            sql_fragment=frag,
            description=f"EXCLUDE `{name}` predicate exempt",
            decision_id=0,
        ),
        SqlBranch(
            branch_id=f"ex:{name}:violated",
            kind=SqlBranchKind.WHERE_PREDICATE,
            outcome="violated",
            sql_fragment=frag,
            description=f"EXCLUDE `{name}` violated (23P01)",
            decision_id=0,
        ),
    )


async def _probe_exclude_predicates(
    engine: _SilentSchemaEngine,
    tbl: type[Table],
    *,
    search_path: str | None,
    record_rollup: _RollupCallback,
) -> None:
    meta = tbl.__pg_meta__
    tbl_key = f"{meta.schema}.{meta.table}" if meta.schema else meta.table
    for ex in meta.resolved_excludes:
        pred = ex.where_expr
        if pred is None:
            continue
        pred_expr = Expr(pred) if isinstance(pred, ExprNode) else pred
        q = select(tbl).columns(count().filter(pred_expr), count().filter(~pred_expr))
        compiled = compile_statement(q, search_path=search_path)
        rows = await _exec_silent_rows(engine, compiled)
        if not rows or not isinstance(rows[0], (tuple, list)) or len(rows[0]) < 2:
            continue
        checked_hit = bool(rows[0][0])
        exempt_hit = bool(rows[0][1])
        rkey = f"schema_exclude:{tbl_key}:{ex.name}"
        frag = str(ex.where_sql or ex.name)
        record_rollup(tbl, rkey, _exclude_branches(ex.name, frag), [checked_hit, exempt_hit, False])


def _policy_matches_verb(cmd: object, dml_verb: str) -> bool:
    if cmd is PolicyCmd.ALL or str(cmd) == "ALL":
        return True
    return str(cmd).upper() == dml_verb.upper()


def _record_policy_with_check(
    tbl: type[object],
    tbl_key: str,
    *,
    dml_verb: str,
    active_role: str | None,
    wrote_rows: bool,
    exc: object,
    record_rollup: _RollupCallback,
) -> None:
    meta = TableInfo.try_of(tbl)
    if active_role is None or meta is None:
        return
    is_rls_violation = isinstance(exc, _HasSqlstate) and exc.sqlstate == "42501"
    for pol in meta.resolved_policies:
        if pol.with_check_expr is None or not _policy_matches_verb(pol.cmd, dml_verb):
            continue
        roles = pol.roles
        if roles and active_role not in roles and "PUBLIC" not in roles:
            continue
        rkey = f"schema_policy_with_check:{tbl_key}:{pol.name}"
        frag = str(pol.with_check_sql or pol.name)
        branches = (
            SqlBranch(
                branch_id=f"pwc:{pol.name}:passed",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="passed",
                sql_fragment=frag,
                description=f"RLS WITH CHECK `{pol.name}` passed",
                decision_id=0,
            ),
            SqlBranch(
                branch_id=f"pwc:{pol.name}:denied",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="denied",
                sql_fragment=frag,
                description=f"RLS WITH CHECK `{pol.name}` denied (42501)",
                decision_id=0,
            ),
        )
        if is_rls_violation:
            record_rollup(tbl, rkey, branches, [False, True])
        elif exc is None and wrote_rows:
            record_rollup(tbl, rkey, branches, [True, False])


def _bool_generated_cols(tbl: type[object]) -> list[tuple[ColBase, str]]:
    meta = TableInfo.of(tbl)
    out: list[tuple[ColBase, str]] = []
    for gen in meta.generated:
        col = gen.col
        if isinstance(col, ColBase) and col.pg_type.lower() in ("bool", "boolean"):
            out.append((col, str(gen.expr_sql or col.name)))
    return out


async def _probe_generated_columns(
    engine: _SilentSchemaEngine,
    tbl: type[Table],
    *,
    search_path: str | None,
    record_rollup: _RollupCallback,
) -> None:
    meta = tbl.__pg_meta__
    tbl_key = f"{meta.schema}.{meta.table}" if meta.schema else meta.table
    for col, frag in _bool_generated_cols(tbl):
        col_name = str(col.name)
        q = select(tbl).columns(count().filter(col.is_true()), count().filter(col.is_false()))
        compiled = compile_statement(q, search_path=search_path)
        rows = await _exec_silent_rows(engine, compiled)
        if not rows or not isinstance(rows[0], (tuple, list)) or len(rows[0]) < 2:
            continue
        rkey = f"schema_generated:{tbl_key}:{col_name}"
        branches = (
            SqlBranch(
                branch_id=f"gen:{col_name}:true",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="true",
                sql_fragment=frag,
                description=f"GENERATED `{col_name}` is TRUE",
                decision_id=0,
            ),
            SqlBranch(
                branch_id=f"gen:{col_name}:false",
                kind=SqlBranchKind.WHERE_PREDICATE,
                outcome="false",
                sql_fragment=frag,
                description=f"GENERATED `{col_name}` is FALSE",
                decision_id=0,
            ),
        )
        record_rollup(tbl, rkey, branches, [bool(rows[0][0]), bool(rows[0][1])])


__all__ = [
    "_exec_silent_rows",
    "_probe_exclude_predicates",
    "_probe_generated_columns",
    "_record_check_outcomes",
    "_record_exclude_violation",
    "_record_policy_with_check",
    "cols_for_tables",
]
