"""Lazy-loaded Typer 0.29+ admin/test/serve commands and runner for `pgdorm-codegraph`."""

import contextlib
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Annotated, TextIO

import typer

from pgdorm.codegraph._cli._format import format_status, format_sync_stats
from pgdorm.codegraph._cli._format_audit import format_telemetry_stats
from pgdorm.codegraph._cli._mcp import MCP_TOOLS, serve_mcp
from pgdorm.codegraph._cli._test_cmd import TestCmdOptions, run_test_command
from pgdorm.codegraph._cli._typer_queries import (
    APP,
    ActionBox,
    CliAction,
    ExecCtx,
    OptDsn,
    OptMaxDepth,
    OptNoSync,
    OptRepoKey,
    OptRoot,
    OptSqlCov,
    OptWorkspace,
    ScopeOpts,
    TestTier,
    store_action,
)
from pgdorm.codegraph._query import (
    WorkspaceScope,
    codegraph_status,
    ensure_fresh_sync,
    resolve_repo_root,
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


def _store_admin_text(
    ctx: typer.Context,
    fn: Callable[[Pool, ExecCtx], Awaitable[str]],
    *,
    scope: ScopeOpts,
    ensure_db: bool = False,
    precheck: Callable[[], None] | None = None,
) -> None:
    async def _run(pool: Pool, ec: ExecCtx) -> int:
        text = await fn(pool, ec)
        ec.out.write(text.rstrip("\n") + "\n")
        return 0

    store_action(
        ctx,
        CliAction(scope_opts=scope, ensure_db=ensure_db, precheck=precheck, run_connected=_run),
    )


def _resolve_scope(opts: ScopeOpts) -> tuple[WorkspaceScope, Path]:
    root = (opts.root or Path.cwd()).resolve()
    det_repo, det_ws = detect_workspace_context(root)
    return WorkspaceScope(repo_key=opts.repo_key or det_repo, workspace=opts.workspace or det_ws), (
        root
    )


async def _maybe_auto_sync_cli(
    pool: Pool, *, no_sync: bool, explicit_root: Path | None, scope: WorkspaceScope
) -> tuple[int, int]:
    if no_sync:
        return 0, 0
    resolved_root = await resolve_repo_root(
        pool, repo_key=scope.repo_key, explicit_root=explicit_root
    )
    if resolved_root is None:
        return 0, 0
    fresh = await ensure_fresh_sync(pool, resolved_root, scope=scope)
    return fresh.sync_ms, fresh.files_changed


async def _run_telemetry(
    pool: Pool, *, sql_cov: Path | None, scope: WorkspaceScope, root: Path
) -> TelemetryStats:
    sql_shapes = 0
    sql_edges = 0
    if sql_cov is not None:
        s = await ingest_sql_coverage(
            pool, sql_cov, repo_key=scope.repo_key, workspace=scope.workspace
        )
        sql_shapes, sql_edges = s.sql_shapes_upserted, s.sql_edges_written
    churn = collect_vcs_churn(root)
    hotspots = await ingest_churn_hotspots(
        pool, churn, repo_key=scope.repo_key, workspace=scope.workspace
    )
    return TelemetryStats(
        sql_shapes_upserted=sql_shapes, sql_edges_written=sql_edges, hotspots_updated=hotspots
    )


@APP.command("init")
def cmd_init(
    ctx: typer.Context,
    *,
    reset: Annotated[bool, typer.Option("--reset", help="Drop and rebuild `_pgdc`.")] = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Initialize disposable `_pgdc` schema."""

    async def _fn(pool: Pool, _ec: ExecCtx) -> str:
        await init_codegraph(pool, reset=reset)
        return "Initialized codegraph schema."

    _store_admin_text(
        ctx,
        _fn,
        scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace),
        ensure_db=True,
    )


@APP.command("sync")
def cmd_sync(
    ctx: typer.Context,
    *,
    with_metrics: Annotated[
        bool, typer.Option("--with-metrics", help="Also ingest VCS churn and SQL coverage.")
    ] = False,
    sql_cov: OptSqlCov = None,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Index repository into CodeGraph."""

    async def _fn(pool: Pool, ec: ExecCtx) -> str:
        await init_codegraph(pool)
        stats = await sync_workspace(
            pool, ec.root, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace
        )
        lines = [format_sync_stats(stats, repo_key=ec.scope.repo_key)]
        if with_metrics or sql_cov is not None:
            tel = await _run_telemetry(pool, sql_cov=sql_cov, scope=ec.scope, root=ec.root)
            lines.append(
                format_telemetry_stats(
                    tel, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace
                )
            )
        return "\n".join(lines)

    _store_admin_text(
        ctx,
        _fn,
        scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace),
        ensure_db=True,
    )


@APP.command("ingest-telemetry")
def cmd_ingest_telemetry(
    ctx: typer.Context,
    *,
    sql_cov: OptSqlCov = None,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Ingest SQL coverage and VCS churn telemetry."""

    async def _fn(pool: Pool, ec: ExecCtx) -> str:
        tel = await _run_telemetry(pool, sql_cov=sql_cov, scope=ec.scope, root=ec.root)
        return format_telemetry_stats(tel, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace)

    _store_admin_text(
        ctx, _fn, scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    )


@APP.command("drop-workspace")
def cmd_drop_workspace(
    ctx: typer.Context,
    workspace_name: Annotated[str, typer.Argument(help="Overlay workspace name to drop.")],
    *,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
) -> None:
    """Drop a non-base overlay workspace."""

    def _precheck() -> None:
        if workspace_name == BASE_WORKSPACE:
            raise ValueError(f"Cannot drop base workspace {BASE_WORKSPACE!r}")

    async def _fn(pool: Pool, ec: ExecCtx) -> str:
        dropped = await drop_workspace(pool, repo_key=ec.scope.repo_key, workspace=workspace_name)
        return (
            f"Dropped {ec.scope.repo_key}/{workspace_name}."
            if dropped
            else f"Workspace not found: {ec.scope.repo_key}/{workspace_name}"
        )

    _store_admin_text(
        ctx,
        _fn,
        scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace_name),
        precheck=_precheck,
    )


@APP.command("status")
def cmd_status(
    ctx: typer.Context,
    *,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Show repository/workspace index status."""

    async def _fn(pool: Pool, ec: ExecCtx) -> str:
        st = await codegraph_status(pool, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace)
        return format_status(st, surface="cli")

    _store_admin_text(
        ctx, _fn, scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    )


@APP.command("stats")
def cmd_stats(
    ctx: typer.Context,
    *,
    days: Annotated[int, typer.Option("--days", help="Lookback window in days.")] = 30,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Show CodeGraph QueryLog usage stats."""

    async def _fn(pool: Pool, ec: ExecCtx) -> str:
        known = tuple(str(t.get("name", "")) for t in MCP_TOOLS)
        rep = await fetch_usage_stats(
            pool, repo_key=ec.scope.repo_key, days=days, known_tools=known
        )
        return format_usage_stats(rep)

    _store_admin_text(
        ctx, _fn, scope=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    )


@APP.command("serve")
def cmd_serve(
    ctx: typer.Context,
    *,
    mcp: Annotated[bool, typer.Option("--mcp", help="Run stdio JSON-RPC MCP server.")] = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Start MCP JSON-RPC stdio server (--mcp)."""
    del mcp

    async def _run(pool: Pool, ec: ExecCtx) -> int:
        return await serve_mcp(
            pool,
            repo_key=ec.scope.repo_key if ec.scope_opts.root or ec.scope_opts.repo_key else "",
            workspace=ec.scope.workspace,
            root=ec.scope_opts.root,
            in_stream=ec.in_stream,
            out_stream=ec.out,
        )

    store_action(
        ctx,
        CliAction(
            scope_opts=ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace),
            run_connected=_run,
        ),
    )


@APP.command("test")
def cmd_test(
    ctx: typer.Context,
    files: Annotated[
        list[str] | None, typer.Argument(help="Changed file paths or file:start-end specs.")
    ] = None,
    *,
    rev: Annotated[str | None, typer.Option("--rev", help="Single VCS revision to diff.")] = None,
    from_rev: Annotated[str | None, typer.Option("--from", help="Start revision.")] = None,
    to_rev: Annotated[str | None, typer.Option("--to", help="End revision.")] = None,
    stack: Annotated[bool, typer.Option("--stack", help="Diff full stack against trunk.")] = False,
    tier: Annotated[TestTier, typer.Option("--tier", help="Test tier filter.")] = "all",
    node_ids: Annotated[
        bool, typer.Option("--node-ids", help="Target specific pytest node IDs.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print selected test plan without running pytest.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit JSON output.")] = False,
    max_depth: OptMaxDepth = 4,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Run or list selectively impacted tests (live PG or <80ms offline cache)."""
    opts = TestCmdOptions(
        dsn=dsn,
        files=tuple(files or ()),
        rev=rev,
        from_rev=from_rev,
        to_rev=to_rev,
        stack=stack,
        tier=tier,
        node_ids=node_ids,
        dry_run=dry_run,
        as_json=as_json,
        max_depth=max_depth,
        no_sync=no_sync,
    )

    async def _offline(ec: ExecCtx) -> int:
        return await run_test_command(opts, scope=ec.scope, root=ec.root, out=ec.out)

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    store_action(ctx, CliAction(scope_opts=scope, run_offline=_offline))


def _parse_typer_action(
    args: list[str], *, out: TextIO, err: TextIO
) -> tuple[CliAction | None, int]:
    box = ActionBox()
    cmd = typer.main.get_command(APP)
    rc = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            cmd.main(args=args, prog_name="pgdorm-codegraph", standalone_mode=True, obj=box)
        except SystemExit as exc:
            rc = exc.code if isinstance(exc.code, int) else 1
    return box.action, rc


async def _execute_query_action(pool: Pool, action: CliAction, ec: ExecCtx) -> int:
    assert action.run_query is not None
    sync_ms, files_synced = await _maybe_auto_sync_cli(
        pool, no_sync=action.no_sync, explicit_root=action.scope_opts.root, scope=ec.scope
    )
    t0 = time.monotonic()
    text = await action.run_query(pool, ec)
    query_ms = int((time.monotonic() - t0) * 1000)
    await record_query_log(
        pool,
        QueryLogEntry(
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            surface="cli",
            tool_name=action.query_tool,
            query_text=action.query_text,
            sync_ms=sync_ms,
            query_ms=query_ms,
            files_synced=files_synced,
        ),
    )
    ec.out.write(text.rstrip("\n") + "\n")
    return 0


async def _run_connected_action(action: CliAction, ec: ExecCtx, *, err: TextIO) -> int:
    try:
        if action.precheck is not None:
            action.precheck()
        dsn = resolve_dsn(action.scope_opts.dsn)
    except ValueError as exc:
        err.write(f"Error: {exc}\n")
        return 1
    if action.ensure_db:
        await ensure_database(dsn)
    pool = await Pool.connect(dsn, max_size=4)
    try:
        if action.run_connected is not None:
            return await action.run_connected(pool, ec)
        return await _execute_query_action(pool, action, ec)
    except Exception as exc:  # noqa: BLE001
        err.write(f"Error: {exc}\n")
        return 1
    finally:
        await pool.close()


async def run_typer_cli(
    argv: Sequence[str] | None = None,
    *,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
    err_stream: TextIO | None = None,
) -> int:
    """Parse and run `pgdorm-codegraph` commands through Typer."""
    args = list(sys.argv[1:] if argv is None else argv)
    out = out_stream if out_stream is not None else sys.stdout
    err = err_stream if err_stream is not None else sys.stderr
    action, parse_rc = _parse_typer_action(args, out=out, err=err)
    if action is None:
        return parse_rc
    scope, root = _resolve_scope(action.scope_opts)
    ec = ExecCtx(scope=scope, root=root, scope_opts=action.scope_opts, in_stream=in_stream, out=out)
    if action.run_offline is not None:
        try:
            return await action.run_offline(ec)
        except Exception as exc:  # noqa: BLE001
            err.write(f"Error: {exc}\n")
            return 1
    return await _run_connected_action(action, ec, err=err)
