import math
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

from pgdorm.typing import SqlCoverageRecorder, SqlCoverageReport, SqlQueryCoverage

_MAX_SQL_SNIPPET_LEN = 160


@contextmanager
def sql_coverage(
    *,
    sources: Sequence[str] = (),
    include_internal: bool = False,
    capture_probe_sql: bool = False,
    root: Path | str | None = None,
    strict: bool = False,
    include_unexecuted_prepared: bool = False,
    exact_counts: bool = False,
    omit: Sequence[str] = (),
) -> Generator[SqlCoverageRecorder]:
    """Collect structural SQL AST branch coverage for queries executed inside this block."""
    recorder = SqlCoverageRecorder(
        sources=sources,
        include_internal=include_internal,
        capture_probe_sql=capture_probe_sql,
        root=root,
        strict=strict,
        include_unexecuted_prepared=include_unexecuted_prepared,
        exact_counts=exact_counts,
        omit=omit,
    )
    with recorder:
        yield recorder


def _format_location(query: SqlQueryCoverage) -> str:
    if query.callsites:
        cs = query.callsites[0]
        loc = f"{cs.file}:{cs.line} ({cs.function})"
        return f"{loc} [{query.op_tag}]" if query.op_tag else loc
    return f"[{query.op_tag}] ({query.shape_hash[:8]})" if query.op_tag else query.shape_hash[:12]


def _format_sql_snippet(sql: str, *, max_len: int = _MAX_SQL_SNIPPET_LEN) -> str:
    collapsed = " ".join(sql.split())
    if len(collapsed) > max_len:
        return f"{collapsed[: max_len - 3]}..."
    return collapsed


def _format_missed_section(report: SqlCoverageReport, fail_under: float) -> str:
    lines = [
        f"SQL branch coverage {report.coverage_pct:.1f}% "
        f"({report.covered_branches}/{report.total_branches}) "
        f"is below fail_under={fail_under:.1f}%:"
    ]
    for query in report.queries:
        if not query.missed_branches:
            continue
        lines.append(
            f"  {_format_location(query)} — {query.covered_count}/{query.total_count} "
            f"({query.coverage_pct:.1f}%)"
        )
        lines.append(f"    SQL: {_format_sql_snippet(query.sql)}")
        for branch in query.missed_branches:
            lines.append(
                f"    MISS {branch.kind.value}:{branch.outcome} [{branch.branch_id}] "
                f"— {branch.sql_fragment} ({branch.description})"
            )
    return "\n".join(lines)


def _format_unprobeable_section(queries: tuple[SqlQueryCoverage, ...]) -> str:
    lines = [f"Unacknowledged unprobeable SQL queries ({len(queries)}):"]
    for query in queries:
        lines.append(f"  {_format_location(query)} — {query.unprobeable_reason}")
        lines.append(f"    SQL: {_format_sql_snippet(query.sql)}")
    lines.append(
        "  Refactor to the coverage-verifiable arm, call .allow_unprobeable(reason=...), "
        "or pass allow_unprobeable=True."
    )
    return "\n".join(lines)


def _format_probe_error_section(queries: tuple[SqlQueryCoverage, ...]) -> str:
    lines = [f"SQL coverage probe errors ({len(queries)}):"]
    for query in queries:
        for err in query.probe_errors:
            lines.append(f"  {_format_location(query)} — {err}")
        lines.append(f"    SQL: {_format_sql_snippet(query.sql)}")
    lines.append("  Fix the failing probe or pass allow_probe_errors=True.")
    return "\n".join(lines)


def assert_sql_cov(
    report: SqlCoverageReport,
    *,
    fail_under: float = 100.0,
    allow_unprobeable: bool = False,
    allow_probe_errors: bool = False,
) -> None:
    """Assert SQL AST branch coverage meets `fail_under` with no probe errors or unack skips."""
    if math.isnan(fail_under) or not (0.0 <= fail_under <= 100.0):
        raise ValueError(f"fail_under must be between 0.0 and 100.0, got {fail_under!r}")

    problems: list[str] = []
    if not allow_probe_errors and (probe_errs := report.probe_error_queries):
        problems.append(_format_probe_error_section(probe_errs))
    if not allow_unprobeable and (unack := report.unacknowledged_unprobeable_queries):
        problems.append(_format_unprobeable_section(unack))

    if fail_under > 0.0 and report.total_branches == 0:
        problems.append(
            f"SQL branch coverage observed 0 coverable branches "
            f"(required fail_under={fail_under:.1f}%)."
        )
    elif report.coverage_pct < fail_under:
        problems.append(_format_missed_section(report, fail_under))

    if problems:
        raise AssertionError("\n\n".join(problems))
