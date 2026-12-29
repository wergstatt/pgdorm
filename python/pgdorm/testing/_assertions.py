"""Compile assertions, SQL coverage diagnostics, doc SQL normalization, and Syrupy extension."""

import difflib
import importlib
import math
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from enum import Enum
from functools import singledispatch
from typing import Protocol, runtime_checkable
from uuid import UUID

from pgdorm.testing._root import pgd
from pgdorm.typing import (
    CompiledQuery,
    Executable,
    ExplainPlan,
    PlanNode,
    SqlCoverageReport,
    SqlQueryCoverage,
    Table,
    Trace,
)


@runtime_checkable
class _RangeProto(Protocol):
    empty: bool
    lower_inc: bool
    upper_inc: bool
    lower: object
    upper: object


type _SnapshotAtom = object
type SnapshotValue = _SnapshotAtom | Sequence[SnapshotValue]

_DEFAULT_EPHEMERAL_SCHEMA = r"t_[0-9a-f]{8,}"
_MISSING_SYRUPY_MSG = (
    "syrupy is required for make_syrupy_extension(); "
    'install it with: uv add --dev "pgdorm[testing]"'
)
_PG_PARAM_SUFFIX_RE = re.compile(r"\[pg\d+\]$")


def _format_sql_mismatch(expected_sql: str, actual_sql: str) -> str:
    base = f"Compiled SQL mismatch:\n--- expected ---\n{expected_sql}\n--- actual ---\n{actual_sql}"
    if "\n" not in expected_sql and "\n" not in actual_sql:
        return base
    diff = "\n".join(
        difflib.unified_diff(
            expected_sql.splitlines(),
            actual_sql.splitlines(),
            fromfile="expected.sql",
            tofile="actual.sql",
            lineterm="",
        )
    )
    if not diff:
        return f"{base}\n--- diff ---\n(differs only in line endings or trailing newline)"
    return f"{base}\n--- diff ---\n{diff}"


def assert_compiles(
    stmt: Executable[object],
    expected_sql: str,
    *,
    param_types: Sequence[str] | None = None,
    search_path: str | None = None,
    cacheable: bool | None = None,
    requires_pg19: bool | None = None,
) -> CompiledQuery:
    compiled = pgd.compile(stmt, search_path=search_path)
    if compiled.sql != expected_sql:
        raise AssertionError(_format_sql_mismatch(expected_sql, compiled.sql))
    if param_types is not None and tuple(compiled.param_types) != tuple(param_types):
        raise AssertionError(
            f"param_types mismatch: expected {tuple(param_types)!r}, got {compiled.param_types!r}"
        )
    if cacheable is not None and compiled.cacheable != cacheable:
        raise AssertionError(
            f"cacheable mismatch: expected {cacheable!r}, got {compiled.cacheable!r}"
        )
    if requires_pg19 is not None and compiled.requires_pg19 != requires_pg19:
        raise AssertionError(
            f"requires_pg19 mismatch: expected {requires_pg19!r}, got {compiled.requires_pg19!r}"
        )
    return compiled


def _one_line_sql(sql: str, limit: int = 120) -> str:
    collapsed = " ".join(sql.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def _query_diag_label(q: SqlQueryCoverage) -> str:
    if q.callsites:
        cs = q.callsites[0]
        base = f"{cs.file}:{cs.line} ({cs.function})"
        return f"{base} [{q.op_tag}]" if q.op_tag else base
    if q.op_tag:
        return f"[{q.op_tag}] ({q.shape_hash[:8]})"
    return q.shape_hash[:12]


def _format_missed_section(report: SqlCoverageReport, fail_under: float) -> list[str]:
    lines = [
        f"SQL branch coverage {report.coverage_pct:.1f}% "
        f"({report.covered_branches}/{report.total_branches}) "
        f"is below fail_under={fail_under:.1f}%:"
    ]
    for q in report.queries:
        missed = q.missed_branches
        if not missed:
            continue
        lines.append(f"  {_query_diag_label(q)} ({q.covered_count}/{q.total_count}):")
        lines.append(f"    SQL: {_one_line_sql(q.sql)}")
        for b in missed:
            lines.append(
                f"    MISS {b.kind.value}:{b.outcome} [{b.branch_id}] — "
                f"{b.sql_fragment} ({b.description})"
            )
    return lines


def assert_sql_cov(
    report: SqlCoverageReport,
    *,
    fail_under: float = 100.0,
    allow_unprobeable: bool = False,
    allow_probe_errors: bool = False,
) -> None:
    if (
        isinstance(fail_under, bool)
        or not math.isfinite(fail_under)
        or not (0.0 <= fail_under <= 100.0)
    ):
        raise ValueError(f"fail_under must be between 0.0 and 100.0, got {fail_under}")

    failures: list[str] = []
    if not allow_probe_errors and report.probe_error_queries:
        lines = [f"SQL coverage probe errors ({len(report.probe_error_queries)}):"]
        for q in report.probe_error_queries:
            lines.append(f"  {_query_diag_label(q)} — {'; '.join(q.probe_errors)}")
        failures.append("\n".join(lines))

    if not allow_unprobeable and report.unacknowledged_unprobeable_queries:
        unack = report.unacknowledged_unprobeable_queries
        lines = [f"Unacknowledged unprobeable SQL queries ({len(unack)}):"]
        for q in unack:
            lines.append(f"  {_query_diag_label(q)} — {q.unprobeable_reason}")
            lines.append(f"    SQL: {_one_line_sql(q.sql)}")
        lines.append(
            "  Refactor to the coverage-verifiable arm or call .allow_unprobeable(reason=...)."
        )
        failures.append("\n".join(lines))

    if fail_under > 0.0 and report.total_branches == 0:
        failures.append(
            f"Required SQL branch coverage >= {fail_under:.1f}%, "
            "but 0 coverable branches were observed."
        )
    elif report.total_branches > 0 and report.coverage_pct < fail_under:
        failures.append("\n".join(_format_missed_section(report, fail_under)))

    if failures:
        raise AssertionError("\n\n".join(failures))


def normalize_sql_for_docs(
    sql: str,
    *,
    extra_schema_patterns: Sequence[str] = (),
) -> str:
    patterns = (_DEFAULT_EPHEMERAL_SCHEMA, *extra_schema_patterns)
    out = sql
    for pat in patterns:
        out = re.sub(rf'(?:"{pat}"|\b{pat})\.', "", out)
        out = re.sub(rf"\b{pat}\b", "<schema>", out)
    return out


def _format_datetime(val: datetime) -> str:
    if val.tzinfo is None:
        return "<datetime(naive)>"
    offset = val.utcoffset()
    if offset == timedelta(0):
        return "<datetime(UTC)>"
    return f"<datetime({val.tzname()})>"


def _format_range(val: _RangeProto) -> str:
    if val.empty:
        return "Range(empty)"
    lb = "[" if val.lower_inc else "("
    ub = "]" if val.upper_inc else ")"
    return f"Range({lb}{val.lower!r}, {val.upper!r}{ub})"


def _format_list_field(name: str, items: list[object], indent: str) -> str:
    if not items:
        return f"{name}: list = []"
    elem_types = {type(x).__name__ for x in items}
    type_hint = f"list[{next(iter(elem_types))}]" if len(elem_types) == 1 else "list"
    rendered = ", ".join(_serialize_value(x, indent) for x in items)
    return f"{name}: {type_hint} = [{rendered}]"


def _serialize_table(row: Table, indent: str = "") -> str:
    cls = type(row)
    cols = cls.__pg_meta__.columns
    inner = indent + "  "
    lines = [f"{cls.__name__}("]
    for name in cols:
        val = getattr(row, name, None)
        if isinstance(val, list):
            lines.append(f"{inner}{_format_list_field(name, val, inner)},")
        else:
            lines.append(f"{inner}{name}: {type(val).__name__} = {_serialize_value(val, inner)},")
    lines.append(f"{indent})")
    return "\n".join(lines)


def _serialize_trace(trace: Trace, indent: str = "") -> str:
    if not trace.flushes:
        return f"Trace(rtts={trace.rtts}, statements={trace.statement_count}, flushes=[])"
    lines = [f"Trace(rtts={trace.rtts}, statements={trace.statement_count}, flushes=["]
    for flush in trace.flushes:
        lines.append(f"{indent}  Wave(sync={flush.sync_count}, sql=[")
        for st in flush.statements:
            lines.append(f"{indent}    ---")
            for sql_line in normalize_sql_for_docs(st.sql).splitlines():
                lines.append(f"{indent}      {sql_line}")
        lines.append(f"{indent}  ]),")
    lines.append(f"{indent}])")
    return "\n".join(lines)


def _serialize_list(items: list[object], indent: str) -> str:
    if not items:
        return "[]"
    inner = indent + "  "
    rendered = [_serialize_value(x, inner) for x in items]
    if any("\n" in r for r in rendered):
        body = "\n".join(f"{inner}{r}," for r in rendered)
        return f"[\n{body}\n{indent}]"
    return "[" + ", ".join(rendered) + "]"


def _format_plan_header(node: PlanNode) -> str:
    parts = [node.node_type]
    if op := node.operation:
        parts.append(f"({op})")
    if jt := node.join_type:
        parts.append(f"({jt})")
    if idx := node.index_name:
        parts.append(f"using {idx}")
    if rel := node.relation_name:
        parts.append(f"on {rel}")
    if (sd := node.scan_direction) and sd != "Forward":
        parts.append(f"[{sd}]")
    return " ".join(parts)


def _append_plan_node(node: PlanNode, depth: int, base: str, lines: list[str]) -> None:
    prefix = f"{base}{'  ' * depth}"
    rel = node.parent_relationship
    if depth == 0:
        lines.append(f"{prefix}{_format_plan_header(node)}")
        attr_indent = f"{prefix}  "
    else:
        tag = f"[{rel}] " if rel else ""
        lines.append(f"{prefix}-> {tag}{_format_plan_header(node)}")
        attr_indent = f"{prefix}     "
    if sort_key := node.sort_key:
        lines.append(f"{attr_indent}sort_key: [{', '.join(sort_key)}]")
    for attr, val in (
        ("index_cond", node.index_cond),
        ("recheck_cond", node.recheck_cond),
        ("hash_cond", node.hash_cond),
        ("merge_cond", node.merge_cond),
        ("join_filter", node.join_filter),
        ("filter", node.filter),
    ):
        if val:
            lines.append(f"{attr_indent}{attr}: {normalize_sql_for_docs(str(val))}")
    for child in node.plans:
        _append_plan_node(child, depth + 1, base, lines)


def _serialize_explain(plan: ExplainPlan, indent: str = "") -> str:
    sql_norm = normalize_sql_for_docs(plan.sql)
    lines = ["ExplainPlan(", f"{indent}  sql:"]
    lines.extend(f"{indent}    {ln}" for ln in sql_norm.splitlines() if ln.strip())
    lines.append(f"{indent}  plan:")
    _append_plan_node(plan.root, 0, f"{indent}    ", lines)
    lines.append(f"{indent})")
    return "\n".join(lines)


@singledispatch
def _serialize_value(data: object, _indent: str = "") -> str:
    if isinstance(data, pgd.types.Range):
        return _format_range(data)
    return repr(data)


@_serialize_value.register(datetime)
def _serialize_datetime(data: datetime, _indent: str = "") -> str:
    return _format_datetime(data)


@_serialize_value.register(UUID)
def _serialize_uuid(data: UUID, _indent: str = "") -> str:
    return f"<UUID(v{data.version})>"


@_serialize_value.register(Enum)
def _serialize_enum(data: Enum, _indent: str = "") -> str:
    return f"{type(data).__name__}.{data.name}"


@_serialize_value.register(ExplainPlan)
def _serialize_explain_val(data: ExplainPlan, indent: str = "") -> str:
    return _serialize_explain(data, indent)


@_serialize_value.register(Trace)
def _serialize_trace_val(data: Trace, indent: str = "") -> str:
    return _serialize_trace(data, indent)


@_serialize_value.register(Table)
def _serialize_table_val(data: Table, indent: str = "") -> str:
    return _serialize_table(data, indent)


@_serialize_value.register(tuple)
def _serialize_tuple_val(data: tuple[object, ...], indent: str = "") -> str:
    return "(" + ", ".join(_serialize_value(x, indent) for x in data) + ")"


@_serialize_value.register(list)
def _serialize_list_val(data: list[object], indent: str = "") -> str:
    return _serialize_list(data, indent)


class _SyrupyExtensionProto(Protocol):
    @classmethod
    def get_snapshot_name(
        cls,
        *,
        test_location: object,
        index: str | int = "",
    ) -> str: ...
    def serialize(
        self,
        data: object,
        *,
        exclude: object = None,
        include: object = None,
        matcher: object = None,
    ) -> str: ...


def make_syrupy_extension() -> type[_SyrupyExtensionProto]:
    try:
        amber_mod = importlib.import_module("syrupy.extensions.amber")
    except ImportError as exc:
        raise ImportError(_MISSING_SYRUPY_MSG) from exc
    base_cls = getattr(amber_mod, "AmberSnapshotExtension", None)
    if base_cls is None:
        raise ImportError(_MISSING_SYRUPY_MSG)

    class PgdormSnapshotExtension(base_cls):
        @classmethod
        def get_snapshot_name(
            cls,
            *,
            test_location: object,
            index: str | int = "",
        ) -> str:
            base = _PG_PARAM_SUFFIX_RE.sub("", str(getattr(test_location, "snapshot_name", "")))
            if isinstance(index, str) and index:
                return f"{base}[{index}]"
            if isinstance(index, int) and index > 0:
                return f"{base}.{index}"
            return base

        def serialize(
            self,
            data: object,
            *,
            exclude: object = None,
            include: object = None,
            matcher: object = None,
        ) -> str:
            del exclude, include, matcher
            return _serialize_value(data)

    return PgdormSnapshotExtension


__all__ = [
    "SnapshotValue",
    "assert_compiles",
    "assert_sql_cov",
    "make_syrupy_extension",
    "normalize_sql_for_docs",
]
