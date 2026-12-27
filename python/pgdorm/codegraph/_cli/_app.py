"""Full live CLI runner and entrypoint for `pgdorm-codegraph`."""

import asyncio
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TextIO

from pgdorm.codegraph._cli._diff_parse import collect_diff_result
from pgdorm.codegraph._cli._format import (
    format_node_detail,
    format_status,
    format_symbol_list,
    format_sync_stats,
)
from pgdorm.codegraph._cli._format_audit import (
    format_audit_report,
    format_schema_inspect,
    format_telemetry_stats,
)
from pgdorm.codegraph._cli._format_graph import format_affected, format_impact, format_trace
from pgdorm.codegraph._cli._mcp import MCP_TOOLS, serve_mcp
from pgdorm.codegraph._cli._parse import CLI_HELP, ParsedCommand, parse_cli_args
from pgdorm.codegraph._cli._test_cmd import run_test_command
from pgdorm.codegraph._query import (
    PageSpec,
    TraceOptions,
    VizOptions,
    WorkspaceScope,
    audit_codegraph,
    codegraph_status,
    compute_impact,
    ensure_fresh_sync,
    explore_area,
    fetch_neighbor_sources,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    inspect_schema,
    render_codegraph_viz,
    resolve_repo_root,
    search_symbols,
    trace_path,
)
from pgdorm.codegraph._schema import BASE_WORKSPACE
from pgdorm.codegraph._sync import (
    QueryLogEntry,
    TelemetryStats,
    collect_vcs_churn,
    detect_workspace_context,
    drop_workspace,
    ensure_database,
    fetch_usage_stats,
    format_usage_stats,
    ingest_churn_hotspots,
    ingest_sql_coverage,
    init_codegraph,
    record_query_log,
    resolve_dsn,
    sync_workspace,
)
from pgdorm.runtime import Pool


def _parse_cli_args(argv: Sequence[str]) -> ParsedCommand | None:
    return parse_cli_args(argv)


def _resolve_scope(cmd: ParsedCommand) -> tuple[WorkspaceScope, Path]:
    root = (cmd.root or Path.cwd()).resolve()
    det_repo, det_ws = detect_workspace_context(root)
    repo_key = cmd.repo_key or det_repo
    workspace = cmd.workspace or det_ws
    return WorkspaceScope(repo_key=repo_key, workspace=workspace), root


async def _maybe_auto_sync_cli(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope
) -> tuple[int, int]:
    if cmd.no_sync:
        return 0, 0
    resolved_root = await resolve_repo_root(pool, repo_key=scope.repo_key, explicit_root=cmd.root)
    if resolved_root is None:
        return 0, 0
    fresh = await ensure_fresh_sync(pool, resolved_root, scope=scope)
    return fresh.sync_ms, fresh.files_changed


def _coerce_direction(raw: str) -> Literal["forward", "reverse", "both"]:
    if raw == "forward":
        return "forward"
    if raw == "reverse":
        return "reverse"
    if raw == "both":
        return "both"
    raise ValueError(f"Invalid direction {raw!r}")


async def _run_sync_cmd(pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path) -> str:
    await init_codegraph(pool)
    stats = await sync_workspace(pool, root, repo_key=scope.repo_key, workspace=scope.workspace)
    lines = [format_sync_stats(stats, repo_key=scope.repo_key)]
    if cmd.with_metrics or cmd.sql_cov is not None:
        tel = await _run_telemetry(pool, cmd, scope, root)
        lines.append(
            format_telemetry_stats(tel, repo_key=scope.repo_key, workspace=scope.workspace)
        )
    return "\n".join(lines)


async def _run_admin_cmd(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path
) -> str | None:
    out: str | None = None
    if cmd.name == "init":
        await init_codegraph(pool, reset=cmd.reset)
        out = "Initialized codegraph schema."
    elif cmd.name == "sync":
        out = await _run_sync_cmd(pool, cmd, scope, root)
    elif cmd.name == "ingest-telemetry":
        tel = await _run_telemetry(pool, cmd, scope, root)
        out = format_telemetry_stats(tel, repo_key=scope.repo_key, workspace=scope.workspace)
    elif cmd.name == "drop-workspace":
        ws_name = cmd.workspace or scope.workspace
        dropped = await drop_workspace(pool, repo_key=scope.repo_key, workspace=ws_name)
        out = (
            f"Dropped {scope.repo_key}/{ws_name}."
            if dropped
            else f"Workspace not found: {scope.repo_key}/{ws_name}"
        )
    elif cmd.name == "status":
        st = await codegraph_status(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        out = format_status(st, surface="cli")
    elif cmd.name == "stats":
        known = tuple(str(t.get("name", "")) for t in MCP_TOOLS)
        rep = await fetch_usage_stats(
            pool, repo_key=scope.repo_key, days=cmd.days, known_tools=known
        )
        out = format_usage_stats(rep)
    return out


async def _run_telemetry(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path
) -> TelemetryStats:
    sql_shapes = 0
    sql_edges = 0
    if cmd.sql_cov is not None:
        s = await ingest_sql_coverage(
            pool, cmd.sql_cov, repo_key=scope.repo_key, workspace=scope.workspace
        )
        sql_shapes, sql_edges = s.sql_shapes_upserted, s.sql_edges_written
    churn = collect_vcs_churn(root)
    hotspots = await ingest_churn_hotspots(
        pool, churn, repo_key=scope.repo_key, workspace=scope.workspace
    )
    return TelemetryStats(
        sql_shapes_upserted=sql_shapes, sql_edges_written=sql_edges, hotspots_updated=hotspots
    )


async def _run_query_cmd(pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path) -> str:
    sync_ms, files_synced = await _maybe_auto_sync_cli(pool, cmd, scope)
    t0 = time.monotonic()
    text = await _dispatch_query_body(pool, cmd, scope, root)
    query_ms = int((time.monotonic() - t0) * 1000)
    await record_query_log(
        pool,
        QueryLogEntry(
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            surface="cli",
            tool_name=cmd.name,
            query_text=cmd.query or cmd.symbol or cmd.source or (cmd.target or ""),
            sync_ms=sync_ms,
            query_ms=query_ms,
            files_synced=files_synced,
        ),
    )
    return text


async def _dispatch_callers_or_callees(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope
) -> str:
    page = PageSpec(limit=cmd.limit, offset=cmd.offset)
    if cmd.name == "callers":
        items, total = await find_callers(
            pool,
            cmd.symbol,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            page=page,
            caller_scope=cmd.caller_scope,
        )
        noun, header = "callers", f"# Callers of {cmd.symbol}"
    else:
        items, total = await find_callees(
            pool, cmd.symbol, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        noun, header = "callees", f"# Callees of {cmd.symbol}"
    srcs = (
        await fetch_neighbor_sources(pool, scope=scope, file_paths=[c.file_path for c in items])
        if cmd.show_snippets and items
        else None
    )
    return format_symbol_list(
        items, total, header=header, noun=noun, offset=cmd.offset, sources=srcs
    )


async def _dispatch_graph_cmd(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path
) -> str:
    if cmd.name == "impact":
        imp = await compute_impact(
            pool,
            cmd.symbol,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            max_depth=cmd.max_depth,
        )
        return format_impact(imp, symbol=cmd.symbol, surface="cli")
    if cmd.name == "affected":
        use_diff = cmd.diff or cmd.stack or bool(cmd.from_rev or cmd.to_rev or cmd.rev)
        if use_diff:
            diff_res = collect_diff_result(
                root, rev=cmd.rev, from_rev=cmd.from_rev, to_rev=cmd.to_rev, stack=cmd.stack
            )
            specs: list[str] = list(diff_res.spans)
            diff_range = diff_res.diff_range
        else:
            specs = list(cmd.files)
            diff_range = ""
        aff = await find_affected(
            pool,
            specs,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            max_depth=cmd.max_depth,
            diff_range=diff_range,
        )
        return format_affected(aff)
    if cmd.name == "trace":
        tgt = cmd.target or ""
        tr = await trace_path(
            pool,
            cmd.source,
            tgt,
            scope=scope,
            options=TraceOptions(
                direction=_coerce_direction(cmd.direction),
                max_depth=cmd.max_depth,
                include_tests=cmd.include_tests,
            ),
        )
        return format_trace(tr, source=cmd.source, target=tgt, surface="cli")
    if cmd.name == "schema":
        sch = await inspect_schema(
            pool, cmd.target, repo_key=scope.repo_key, workspace=scope.workspace
        )
        return format_schema_inspect(sch, target=cmd.target, surface="cli")
    if cmd.name == "audit":
        rep = await audit_codegraph(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        return format_audit_report(rep, surface="cli")
    if cmd.name == "viz":
        return await render_codegraph_viz(
            pool,
            scope=scope,
            options=VizOptions(
                mode=cmd.viz_mode, target=cmd.target, fmt=cmd.viz_format, max_depth=cmd.max_depth
            ),
        )
    raise ValueError(f"Unknown command: {cmd.name!r}")


async def _dispatch_query_body(
    pool: Pool, cmd: ParsedCommand, scope: WorkspaceScope, root: Path
) -> str:
    if cmd.name == "query":
        items, total = await search_symbols(
            pool,
            cmd.query,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            limit=cmd.limit,
            offset=cmd.offset,
        )
        return format_symbol_list(items, total, header=f"# Query '{cmd.query}'", offset=cmd.offset)
    if cmd.name == "explore":
        return await explore_area(
            pool,
            cmd.query,
            scope=scope,
            limit=cmd.limit,
            include_docs=cmd.include_docs,
            include_tests=cmd.include_tests,
        )
    if cmd.name == "node":
        det = await get_node(
            pool,
            cmd.symbol,
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            include_code=cmd.include_code,
        )
        return format_node_detail(det, symbol=cmd.symbol, repo_key=scope.repo_key, surface="cli")
    if cmd.name in ("callers", "callees"):
        return await _dispatch_callers_or_callees(pool, cmd, scope)
    return await _dispatch_graph_cmd(pool, cmd, scope, root)


async def _run_connected_cli(
    pool: Pool,
    cmd: ParsedCommand,
    scope: WorkspaceScope,
    root: Path,
    *,
    in_stream: TextIO | None,
    out: TextIO,
) -> int:
    if cmd.name == "serve":
        return await serve_mcp(
            pool,
            repo_key=scope.repo_key if cmd.root or cmd.repo_key else "",
            workspace=scope.workspace,
            root=cmd.root,
            in_stream=in_stream,
            out_stream=out,
        )
    admin_out = await _run_admin_cmd(pool, cmd, scope, root)
    result_text = (
        admin_out if admin_out is not None else await _run_query_cmd(pool, cmd, scope, root)
    )
    out.write(result_text.rstrip("\n") + "\n")
    return 0


def _parse_and_resolve_dsn(args: Sequence[str]) -> tuple[ParsedCommand | None, str]:
    cmd = parse_cli_args(args)
    if cmd is None:
        return None, ""
    if cmd.name == "test":
        return cmd, ""
    if cmd.name == "drop-workspace" and cmd.workspace == BASE_WORKSPACE:
        raise ValueError(f"Cannot drop base workspace {BASE_WORKSPACE!r}")
    return cmd, resolve_dsn(cmd.dsn)


async def run_cli(
    argv: Sequence[str] | None = None,
    *,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    out = out_stream if out_stream is not None else sys.stdout
    err = err_stream if err_stream is not None else sys.stderr
    try:
        cmd, dsn = _parse_and_resolve_dsn(args)
    except ValueError as exc:
        err.write(f"Error: {exc}\n")
        return 1
    if cmd is None:
        out.write(CLI_HELP)
        return 0
    scope, root = _resolve_scope(cmd)
    if cmd.name == "test":
        try:
            return await run_test_command(cmd, scope=scope, root=root, out=out)
        except Exception as exc:  # noqa: BLE001
            err.write(f"Error: {exc}\n")
            return 1
    if cmd.name in ("init", "sync"):
        await ensure_database(dsn)
    pool = await Pool.connect(dsn, max_size=4)
    try:
        return await _run_connected_cli(pool, cmd, scope, root, in_stream=in_stream, out=out)
    except Exception as exc:  # noqa: BLE001
        err.write(f"Error: {exc}\n")
        return 1
    finally:
        await pool.close()


def main(argv: Sequence[str] | None = None) -> None:
    rc = asyncio.run(run_cli(argv))
    raise SystemExit(rc)
