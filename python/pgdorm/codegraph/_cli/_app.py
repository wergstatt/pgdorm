"""Command dispatch and entrypoint for `pgdorm-codegraph` / `python -m pgdorm.codegraph`."""

import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from pgdorm._pgdorm import PostgresError
from pgdorm.codegraph._cli._diff_parse import collect_diff_spans
from pgdorm.codegraph._cli._format import (
    format_affected,
    format_impact,
    format_node_detail,
    format_status,
    format_symbol_list,
    format_sync_stats,
    format_trace,
)
from pgdorm.codegraph._cli._format_audit import (
    format_audit_report,
    format_schema_inspect,
    format_telemetry_stats,
)
from pgdorm.codegraph._cli._mcp import serve_mcp
from pgdorm.codegraph._cli._parse import ParsedCommand, parse_cli_args
from pgdorm.codegraph._query import (
    PageSpec,
    TraceOptions,
    VizOptions,
    audit_codegraph,
    codegraph_status,
    compute_impact,
    explore_area,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    inspect_schema,
    render_codegraph_viz,
    search_symbols,
    sync_workspace,
    trace_path,
)
from pgdorm.codegraph._sync import (
    BASE_WORKSPACE,
    TelemetryStats,
    WorkspaceScope,
    collect_vcs_churn,
    detect_workspace_context,
    drop_workspace,
    ensure_database,
    ingest_churn_hotspots,
    ingest_sql_coverage,
    init_codegraph,
    resolve_dsn,
)
from pgdorm.runtime import Pool

_parse_cli_args = parse_cli_args


def _resolve_scope(cmd: ParsedCommand) -> WorkspaceScope:
    target = Path.cwd() if cmd.name == "drop-workspace" else cmd.root
    detected_repo, detected_ws = detect_workspace_context(target)
    return WorkspaceScope(
        repo_key=cmd.repo_key or detected_repo,
        workspace=cmd.workspace or detected_ws,
    )


async def _run_telemetry_ingest(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope
) -> TelemetryStats:
    sql_shapes = 0
    sql_edges = 0
    if cmd.sql_cov is not None:
        cov_stats = await ingest_sql_coverage(
            pool, cmd.sql_cov, repo_key=scope.repo_key, workspace=scope.workspace
        )
        sql_shapes = cov_stats.sql_shapes_upserted
        sql_edges = cov_stats.sql_edges_written
    churn = await asyncio.to_thread(collect_vcs_churn, cmd.root.resolve())
    hotspots = await ingest_churn_hotspots(
        pool, churn, repo_key=scope.repo_key, workspace=scope.workspace
    )
    return TelemetryStats(
        sql_shapes_upserted=sql_shapes,
        sql_edges_written=sql_edges,
        hotspots_updated=hotspots,
    )


async def _dispatch_nav_cmd(pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope) -> str:
    page = PageSpec(limit=cmd.limit, offset=cmd.offset)
    if cmd.name == "node":
        detail = await get_node(
            pool,
            cmd.symbol,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            include_code=cmd.include_code,
        )
        return format_node_detail(detail, symbol=cmd.symbol, repo_key=scope.repo_key, surface="cli")
    if cmd.name == "callers":
        items, total = await find_callers(
            pool, cmd.symbol, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        return format_symbol_list(
            items, total, header=f"Callers of {cmd.symbol} ({scope.workspace})",
            noun="callers", offset=cmd.offset,
        )  # fmt: skip
    if cmd.name == "callees":
        items, total = await find_callees(
            pool, cmd.symbol, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        return format_symbol_list(
            items, total, header=f"Callees of {cmd.symbol} ({scope.workspace})",
            noun="callees", offset=cmd.offset,
        )  # fmt: skip
    if cmd.name == "impact":
        res = await compute_impact(
            pool,
            cmd.symbol,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            max_depth=cmd.max_depth,
        )
        return format_impact(res, symbol=cmd.symbol, surface="cli")
    if cmd.name == "trace":
        tr = await trace_path(
            pool,
            cmd.symbol,
            cmd.target,
            scope=scope,
            options=TraceOptions(
                direction=cmd.direction, max_depth=cmd.max_depth, include_tests=cmd.include_tests
            ),
        )
        return format_trace(tr, source=cmd.symbol, target=cmd.target, surface="cli")
    specs = (*cmd.files, *collect_diff_spans(cmd.root, rev=cmd.rev)) if cmd.diff else cmd.files
    res_aff = await find_affected(
        pool, specs, repo_key=scope.repo_key, workspace=scope.workspace, max_depth=cmd.max_depth
    )
    return format_affected(res_aff)


async def _dispatch_analysis_cmd(pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope) -> str:
    if cmd.name == "schema":
        schema_res = await inspect_schema(
            pool, cmd.target or None, repo_key=scope.repo_key, workspace=scope.workspace
        )
        return format_schema_inspect(schema_res, target=cmd.target or None, surface="cli")
    if cmd.name == "audit":
        report = await audit_codegraph(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        return format_audit_report(report, surface="cli")
    return await render_codegraph_viz(
        pool,
        scope=scope,
        options=VizOptions(
            mode=cmd.viz_mode,
            target=cmd.target or None,
            fmt=cmd.viz_format,
            max_depth=cmd.max_depth,
        ),
    )


async def _dispatch_query_cmd(pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope) -> str:
    if cmd.name == "status":
        status = await codegraph_status(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        return format_status(status, surface="cli")
    if cmd.name == "query":
        items, total = await search_symbols(
            pool,
            cmd.query,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            page=PageSpec(limit=cmd.limit, offset=cmd.offset),
        )
        return format_symbol_list(
            items, total, header=f"Search {cmd.query!r} ({scope.workspace})", offset=cmd.offset
        )
    if cmd.name == "explore":
        return await explore_area(pool, cmd.query, scope=scope, limit=cmd.limit, surface="cli")
    if cmd.name in ("schema", "audit", "viz"):
        return await _dispatch_analysis_cmd(pool, cmd, scope)
    return await _dispatch_nav_cmd(pool, cmd, scope)


async def _run_write_command(
    pool: Pool,
    cmd: ParsedCommand,
    scope: WorkspaceScope,
    *,
    in_stream: TextIO | None,
    out_stream: TextIO,
) -> int | None:
    if cmd.name == "sync":
        await init_codegraph(pool)
        stats = await sync_workspace(
            pool, cmd.root, repo_key=scope.repo_key, workspace=scope.workspace
        )
        out_stream.write(format_sync_stats(stats, repo_key=scope.repo_key) + "\n")
        if cmd.with_metrics or cmd.sql_cov is not None:
            t_stats = await _run_telemetry_ingest(pool, cmd, scope)
            out_stream.write(
                format_telemetry_stats(t_stats, repo_key=scope.repo_key, workspace=scope.workspace)
                + "\n"
            )
        return 0
    if cmd.name == "ingest-telemetry":
        t_stats = await _run_telemetry_ingest(pool, cmd, scope)
        out_stream.write(
            format_telemetry_stats(t_stats, repo_key=scope.repo_key, workspace=scope.workspace)
            + "\n"
        )
        return 0
    if cmd.name == "drop-workspace":
        dropped = await drop_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        label = "Dropped" if dropped else "Workspace not found:"
        out_stream.write(f"{label} {scope.repo_key}/{scope.workspace}\n")
        return 0
    if cmd.name == "serve":
        return await serve_mcp(
            pool, repo_key=scope.repo_key, in_stream=in_stream, out_stream=out_stream
        )
    return None


async def _execute_command(
    cmd: ParsedCommand, *, in_stream: TextIO | None, out_stream: TextIO
) -> int:
    scope = _resolve_scope(cmd)
    if cmd.name == "drop-workspace" and scope.workspace == BASE_WORKSPACE:
        raise ValueError(
            "Cannot drop base workspace 'main'; use init_codegraph(reset=True) instead."
        )
    dsn = resolve_dsn(cmd.dsn)
    if cmd.name == "init":
        await ensure_database(dsn)
        async with await Pool.connect(dsn, max_size=2) as pool:
            await init_codegraph(pool, reset=cmd.reset)
        out_stream.write(f"Initialized codegraph schema (reset={cmd.reset}).\n")
        return 0
    async with await Pool.connect(dsn, max_size=4) as pool:
        rc = await _run_write_command(pool, cmd, scope, in_stream=in_stream, out_stream=out_stream)
        if rc is not None:
            return rc
        output = await _dispatch_query_cmd(pool, cmd, scope)
        out_stream.write(output + "\n")
        return 0


async def run_cli(
    argv: Sequence[str],
    *,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> int:
    stdout = out_stream if out_stream is not None else sys.stdout
    stderr = err_stream if err_stream is not None else sys.stderr
    try:
        cmd = parse_cli_args(argv)
    except ModuleNotFoundError as exc:  # pragma: no cover - verified without [codegraph] extra
        if exc.name == "cyclopts":
            stderr.write(
                "Error: `pgdorm-codegraph` requires the optional 'codegraph' extra.\n"
                'Install it with: uv add "pgdorm[codegraph]" (or pip install "pgdorm[codegraph]").'
                "\n"
            )
            return 1
        raise
    if cmd is None:
        return 0
    try:
        return await _execute_command(cmd, in_stream=in_stream, out_stream=stdout)
    except (TypeError, ValueError, PostgresError) as exc:
        stderr.write(f"Error: {exc}\n")
        return 1


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    args = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(args))
