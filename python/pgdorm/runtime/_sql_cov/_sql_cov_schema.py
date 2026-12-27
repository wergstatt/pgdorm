"""Schema-side SQL coverage rollups for `Check`, `Exclude`, `Policy`, and `Generated`."""

from collections.abc import Awaitable, Callable, Sequence
from typing import Protocol

from pgdorm.enums import PolicyCmd, SqlBranchKind
from pgdorm.model import ColBase, Expr, ExprNode, Table
from pgdorm.query import count, select
from pgdorm.query._internal import compile_statement
from pgdorm.runtime._sql_cov._report_model import SqlBranch

type _RollupCallback = Callable[[type[object], str, tuple[SqlBranch, ...], list[bool]], None]


class _SilentSchemaEngine(Protocol):
    def execute_compiled_silent(
        self, compiled: object
    ) -> Awaitable[tuple[Sequence[object], int | None]]: ...


def cols_for_tables[T: type[object]](
    tables: Sequence[T],
    getter: Callable[[T], tuple[str, ...]],
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out: dict[str, tuple[str, ...]] = {}
    for tbl in tables:
        cols = getter(tbl)
        name = str(getattr(tbl, "__pg_table__", ""))
        schema = getattr(tbl, "__pg_schema__", None)
        if name:
            out[name] = cols
            if schema:
                out[f"{schema}.{name}"] = cols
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
    violated_name = getattr(exc, "constraint_name", None) if exc is not None else None
    for chk in getattr(tbl, "__pg_resolved_checks__", ()):
        if not getattr(chk, "enforced", True) or getattr(chk, "expr", None) is None:
            continue
        rkey = f"schema_check:{tbl_key}:{chk.name}"
        frag = str(getattr(chk, "expr_sql", chk.name))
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
    violated_name = getattr(exc, "constraint_name", None)
    if not violated_name:
        return
    for ex in getattr(tbl, "__pg_resolved_excludes__", ()):
        if getattr(ex, "name", None) != violated_name:
            continue
        if getattr(ex, "where_expr", None) is None:
            continue
        rkey = f"schema_exclude:{tbl_key}:{ex.name}"
        frag = str(getattr(ex, "where_sql", None) or ex.name)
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
    schema = getattr(tbl, "__pg_schema__", None)
    tbl_key = f"{schema}.{tbl.__pg_table__}" if schema else str(tbl.__pg_table__)
    for ex in getattr(tbl, "__pg_resolved_excludes__", ()):
        pred = getattr(ex, "where_expr", None)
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
        frag = str(getattr(ex, "where_sql", None) or ex.name)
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
    if active_role is None:
        return
    is_rls_violation = getattr(exc, "sqlstate", None) == "42501"
    for pol in getattr(tbl, "__pg_resolved_policies__", ()):
        if getattr(pol, "with_check_expr", None) is None:
            continue
        if not _policy_matches_verb(pol.cmd, dml_verb):
            continue
        roles = getattr(pol, "roles", ())
        if roles and active_role not in roles and "PUBLIC" not in roles:
            continue
        rkey = f"schema_policy_with_check:{tbl_key}:{pol.name}"
        frag = str(getattr(pol, "with_check_sql", None) or pol.name)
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
    out: list[tuple[ColBase, str]] = []
    seen: set[str] = set()
    for gen in getattr(tbl, "__pg_generated__", ()):
        col = getattr(gen, "col", None)
        if isinstance(col, ColBase) and str(getattr(col, "pg_type", "")).lower() in (
            "bool",
            "boolean",
        ):
            seen.add(str(col.name))
            out.append((col, str(getattr(gen, "expr_sql", col.name))))
    for col in getattr(tbl, "__pg_columns__", {}).values():
        gen = getattr(col, "generated", None)
        if (
            isinstance(col, ColBase)
            and gen is not None
            and str(col.name) not in seen
            and str(getattr(col, "pg_type", "")).lower() in ("bool", "boolean")
        ):
            expr_sql = getattr(gen, "expr_sql", None) or (
                gen.expr.to_ddl_sql()
                if hasattr(getattr(gen, "expr", None), "to_ddl_sql")
                else col.name
            )
            out.append((col, str(expr_sql)))
    return out


async def _probe_generated_columns(
    engine: _SilentSchemaEngine,
    tbl: type[Table],
    *,
    search_path: str | None,
    record_rollup: _RollupCallback,
) -> None:
    schema = getattr(tbl, "__pg_schema__", None)
    tbl_key = f"{schema}.{tbl.__pg_table__}" if schema else str(tbl.__pg_table__)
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
