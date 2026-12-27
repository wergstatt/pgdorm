"""QueryLog usage telemetry recording, aggregation, and report formatting."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pgdorm.codegraph._schema import QueryLog
from pgdorm.query import insert, select
from pgdorm.runtime import Pool, PostgresError


@dataclass(frozen=True, kw_only=True, slots=True)
class QueryLogEntry:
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
    repo_key: str
    days: int
    total_calls: int
    mcp_calls: int
    cli_calls: int
    empty_calls: int
    error_calls: int
    tools: tuple[ToolUsageRow, ...]
    top_missed_queries: tuple[tuple[str, str, int], ...]
    unused_tools: tuple[str, ...]


def _percentile(values: Sequence[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = int(pct * (len(ordered) - 1))
    return ordered[max(0, min(len(ordered) - 1, idx))]


def format_usage_stats(report: UsageStatsReport) -> str:
    lines: list[str] = [
        f"# CodeGraph Usage Stats ({report.repo_key}, last {report.days}d)",
        (
            f"total={report.total_calls} mcp={report.mcp_calls} cli={report.cli_calls} "
            f"empty={report.empty_calls} errors={report.error_calls}"
        ),
    ]
    if report.tools:
        lines.append("")
        lines.append("## Per-Tool Breakdown")
        for row in report.tools:
            lines.append(
                f"- {row.tool_name}: calls={row.calls} (mcp={row.mcp_calls}, cli={row.cli_calls}) "
                f"empty={row.empty_calls} err={row.error_calls} "
                f"p50_sync={row.p50_sync_ms}ms p50_q={row.p50_query_ms}ms "
                f"p95_q={row.p95_query_ms}ms"
            )
    if report.top_missed_queries:
        lines.append("")
        lines.append("## Top Zero-Hit Queries")
        for tool_name, qtext, cnt in report.top_missed_queries:
            lines.append(f"- {tool_name}: {qtext!r} ({cnt}x)")
    if report.unused_tools:
        lines.append("")
        lines.append(f"## Unused Tools ({len(report.unused_tools)})")
        lines.append(", ".join(report.unused_tools))
    return "\n".join(lines)


async def record_query_log(pool: Pool, entry: QueryLogEntry) -> bool:
    try:
        await pool.execute(
            insert(QueryLog).values(
                QueryLog(
                    repo_key=entry.repo_key,
                    workspace=entry.workspace,
                    surface=entry.surface,
                    tool_name=entry.tool_name,
                    query_text=entry.query_text,
                    sync_ms=max(0, entry.sync_ms),
                    query_ms=max(0, entry.query_ms),
                    files_synced=max(0, entry.files_synced),
                    result_count=max(0, entry.result_count),
                    is_empty=entry.is_empty,
                    is_error=entry.is_error,
                )
            )
        )
    except PostgresError:
        return False
    return True


async def fetch_usage_stats(
    pool: Pool,
    *,
    repo_key: str,
    days: int = 30,
    known_tools: Sequence[str] = (),
) -> UsageStatsReport:
    cutoff = datetime.now(tz=UTC) - timedelta(days=days)
    rows = await pool.all(
        select(QueryLog)
        .columns(
            QueryLog.surface,
            QueryLog.tool_name,
            QueryLog.query_text,
            QueryLog.sync_ms,
            QueryLog.query_ms,
            QueryLog.is_empty,
            QueryLog.is_error,
        )
        .where((QueryLog.repo_key == repo_key) & (QueryLog.created_at >= cutoff))
    )
    by_tool: dict[str, list[tuple[str, int, int, bool, bool]]] = {}
    missed: dict[tuple[str, str], int] = {}
    mcp_calls = 0
    cli_calls = 0
    empty_calls = 0
    error_calls = 0
    for surface, tname, qtext, sync_ms, query_ms, is_empty, is_error in rows:
        s_str, t_str, q_str = str(surface), str(tname), str(qtext)
        s_ms, q_ms = int(sync_ms), int(query_ms)
        e_flag, err_flag = bool(is_empty), bool(is_error)
        if s_str == "mcp":
            mcp_calls += 1
        else:
            cli_calls += 1
        if e_flag:
            empty_calls += 1
            if q_str:
                missed[(t_str, q_str)] = missed.get((t_str, q_str), 0) + 1
        if err_flag:
            error_calls += 1
        by_tool.setdefault(t_str, []).append((s_str, s_ms, q_ms, e_flag, err_flag))

    tool_rows = tuple(
        ToolUsageRow(
            tool_name=tname,
            calls=len(entries),
            mcp_calls=sum(1 for e in entries if e[0] == "mcp"),
            cli_calls=sum(1 for e in entries if e[0] != "mcp"),
            empty_calls=sum(1 for e in entries if e[3]),
            error_calls=sum(1 for e in entries if e[4]),
            p50_sync_ms=_percentile([e[1] for e in entries], 0.5),
            p50_query_ms=_percentile([e[2] for e in entries], 0.5),
            p95_query_ms=_percentile([e[2] for e in entries], 0.95),
        )
        for tname, entries in sorted(by_tool.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    )
    top_missed = tuple(
        (t, q, c) for (t, q), c in sorted(missed.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
    )
    unused = tuple(t for t in known_tools if t not in by_tool)
    return UsageStatsReport(
        repo_key=repo_key,
        days=days,
        total_calls=len(rows),
        mcp_calls=mcp_calls,
        cli_calls=cli_calls,
        empty_calls=empty_calls,
        error_calls=error_calls,
        tools=tool_rows,
        top_missed_queries=top_missed,
        unused_tools=unused,
    )
