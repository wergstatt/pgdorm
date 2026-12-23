"""Usage, latency, and miss-rate telemetry persisted in `cg.query_log`."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pgdorm._pgdorm import PostgresError
from pgdorm.codegraph._schema import QueryLog
from pgdorm.query import insert, select
from pgdorm.runtime import Pool

_MAX_QUERY_TEXT = 240
_TOP_MISSES = 10


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryLogEntry:
    """Single query invocation metric persisted into `cg.query_log`."""

    repo_key: str
    workspace: str
    surface: str
    tool_name: str
    query_text: str = ""
    sync_ms: int = 0
    query_ms: int = 0
    files_synced: int = 0
    result_count: int = 0
    is_empty: bool = False
    is_error: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class ToolUsageRow:
    """Aggregated call count, latency percentiles, and miss rate for one tool."""

    tool_name: str
    calls: int
    mcp_calls: int
    cli_calls: int
    empty_calls: int
    error_calls: int
    p50_sync_ms: int
    p50_query_ms: int
    p95_query_ms: int


@dataclass(frozen=True, kw_only=True, slots=True)
class UsageStatsReport:
    """Windowed adoption, latency, miss-rate, and unused-tool report for a repository."""

    repo_key: str
    days: int
    total_calls: int
    mcp_calls: int
    cli_calls: int
    empty_calls: int
    error_calls: int
    tools: tuple[ToolUsageRow, ...]
    top_missed_queries: tuple[tuple[str, str, int], ...]
    unused_tools: tuple[str, ...] = ()


def _percentile(values: Sequence[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * pct)))
    return ordered[idx]


async def record_query_log(pool: Pool, entry: QueryLogEntry) -> bool:
    """Insert one telemetry row into `cg.query_log`; never fail caller queries on PG errors."""
    row = QueryLog(
        repo_key=entry.repo_key,
        workspace=entry.workspace,
        surface=entry.surface,
        tool_name=entry.tool_name,
        query_text=entry.query_text[:_MAX_QUERY_TEXT],
        sync_ms=max(0, entry.sync_ms),
        query_ms=max(0, entry.query_ms),
        files_synced=max(0, entry.files_synced),
        result_count=max(0, entry.result_count),
        is_empty=entry.is_empty,
        is_error=entry.is_error,
    )
    try:
        await pool.execute(insert(QueryLog).values(row))
    except PostgresError:
        return False
    return True


def _aggregate_tool_rows(rows: Sequence[QueryLog]) -> tuple[ToolUsageRow, ...]:
    grouped: dict[str, list[QueryLog]] = defaultdict(list)
    for row in rows:
        grouped[row.tool_name].append(row)
    result: list[ToolUsageRow] = []
    for name, items in sorted(grouped.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        sync_vals = [r.sync_ms for r in items]
        query_vals = [r.query_ms for r in items]
        result.append(
            ToolUsageRow(
                tool_name=name,
                calls=len(items),
                mcp_calls=sum(1 for r in items if r.surface == "mcp"),
                cli_calls=sum(1 for r in items if r.surface == "cli"),
                empty_calls=sum(1 for r in items if r.is_empty),
                error_calls=sum(1 for r in items if r.is_error),
                p50_sync_ms=_percentile(sync_vals, 0.5),
                p50_query_ms=_percentile(query_vals, 0.5),
                p95_query_ms=_percentile(query_vals, 0.95),
            )
        )
    return tuple(result)


async def fetch_usage_stats(
    pool: Pool,
    *,
    repo_key: str,
    days: int = 30,
    known_tools: Sequence[str] = (),
) -> UsageStatsReport:
    """Fetch and aggregate `cg.query_log` rows for `repo_key` over the last `days`."""
    window_days = max(1, days)
    cutoff = datetime.now(tz=UTC) - timedelta(days=window_days)
    rows = await pool.all(
        select(QueryLog)
        .where((QueryLog.repo_key == repo_key) & (QueryLog.created_at >= cutoff))
        .order_by(QueryLog.created_at.desc())
    )
    tool_rows = _aggregate_tool_rows(rows)
    seen_tools = {t.tool_name for t in tool_rows}
    missed_counts: Counter[tuple[str, str]] = Counter(
        (r.tool_name, r.query_text) for r in rows if r.is_empty and r.query_text
    )
    top_missed = tuple(
        (tool, qtext, cnt)
        for (tool, qtext), cnt in sorted(
            missed_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1])
        )[:_TOP_MISSES]
    )
    unused = tuple(sorted(name for name in known_tools if name not in seen_tools))
    return UsageStatsReport(
        repo_key=repo_key,
        days=window_days,
        total_calls=len(rows),
        mcp_calls=sum(1 for r in rows if r.surface == "mcp"),
        cli_calls=sum(1 for r in rows if r.surface == "cli"),
        empty_calls=sum(1 for r in rows if r.is_empty),
        error_calls=sum(1 for r in rows if r.is_error),
        tools=tool_rows,
        top_missed_queries=top_missed,
        unused_tools=unused,
    )


def format_usage_stats(report: UsageStatsReport) -> str:
    """Format `UsageStatsReport` as a concise terminal/Markdown telemetry summary."""
    miss_pct = (100.0 * report.empty_calls / report.total_calls) if report.total_calls else 0.0
    lines = [
        f"# CodeGraph Usage Stats: {report.repo_key} (last {report.days}d)",
        (
            f"summary: total={report.total_calls} mcp={report.mcp_calls} cli={report.cli_calls} "
            f"empty={report.empty_calls} ({miss_pct:.1f}%) errors={report.error_calls}"
        ),
    ]
    if report.tools:
        lines.append("")
        lines.append("## Per-Tool Breakdown")
        for row in report.tools:
            lines.append(
                f"- {row.tool_name}: calls={row.calls} (mcp={row.mcp_calls}, cli={row.cli_calls}) "
                f"empty={row.empty_calls} err={row.error_calls} "
                f"sync_p50={row.p50_sync_ms}ms query_p50={row.p50_query_ms}ms "
                f"query_p95={row.p95_query_ms}ms"
            )
    if report.top_missed_queries:
        lines.append("")
        lines.append("## Top Zero-Hit Queries")
        for tool, qtext, cnt in report.top_missed_queries:
            lines.append(f"- {tool}({qtext!r}) x{cnt}")
    if report.unused_tools:
        lines.append("")
        lines.append(f"## Unused Tools ({len(report.unused_tools)} — prune candidates)")
        lines.append("- " + ", ".join(report.unused_tools))
    return "\n".join(lines)
