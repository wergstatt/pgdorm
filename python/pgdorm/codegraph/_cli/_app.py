"""`cyclopts`-powered CLI for `pgdorm-codegraph` / `python -m pgdorm.codegraph`."""

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, TextIO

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
from pgdorm.codegraph._query import (
    TraceDirection,
    VizFormat,
    VizMode,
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


@dataclass(frozen=True, kw_only=True, slots=True)
class _RepoOpts:
    workspace: str | None = None
    root: Path = Path()
    repo_key: str | None = None
    dsn: str | None = None


_DEFAULT_REPO_OPTS = _RepoOpts()


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedCommand:
    name: str
    dsn: str | None = None
    root: Path = Path()
    repo_key: str | None = None
    workspace: str | None = None
    query: str = ""
    symbol: str = ""
    target: str = ""
    files: tuple[str, ...] = ()
    diff: bool = False
    rev: str | None = None
    direction: TraceDirection = "both"
    include_tests: bool = False
    reset: bool = False
    include_code: bool = True
    limit: int = 20
    offset: int = 0
    max_depth: int = 4
    mcp: bool = False
    with_metrics: bool = False
    sql_cov: Path | None = None
    viz_mode: VizMode = "fullstack"
    viz_format: VizFormat = "dot"


def _resolve_context(cmd: _ParsedCommand) -> tuple[str, str]:
    target = Path.cwd() if cmd.name == "drop-workspace" else cmd.root
    detected_repo, detected_ws = detect_workspace_context(target)
    return cmd.repo_key or detected_repo, cmd.workspace or detected_ws


def _register_extra_commands(app: object) -> None:
    from cyclopts import App, Parameter  # noqa: PLC0415

    assert isinstance(app, App)

    @app.command(
        name="ingest-telemetry", help="Ingest SQL branch coverage and/or VCS churn metrics."
    )
    def _cmd_ingest_telemetry(
        *,
        sql_cov: Path | None = None,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="ingest-telemetry",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            sql_cov=sql_cov,
            with_metrics=True,
        )

    @app.command(
        name="schema", help="Inspect PG_TABLE schemas, columns, FKs, readers, and writers."
    )
    def _cmd_schema(
        target: str = "",
        *,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="schema",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            target=target,
        )

    @app.command(name="audit", help="Run architectural health audit on the workspace code graph.")
    def _cmd_audit(
        *,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="audit",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
        )

    @app.command(name="viz", help="Export Graphviz DOT or SVG diagram from the code graph.")
    def _cmd_viz(
        *,
        mode: VizMode = "fullstack",
        target: str = "",
        fmt: Annotated[VizFormat, Parameter(name="--format")] = "dot",
        max_depth: int = 4,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="viz",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            target=target,
            viz_mode=mode,
            viz_format=fmt,
            max_depth=max_depth,
        )


def _parse_cli_args(raw_argv: Sequence[str]) -> _ParsedCommand | None:
    from cyclopts import App, Parameter  # noqa: PLC0415

    app = App(
        name="pgdorm-codegraph",
        help="PostgreSQL-backed code graph CLI and MCP server for pgdorm.",
    )

    @app.command(name="init", help="Bootstrap the disposable `cg` schema.")
    def _cmd_init(
        *,
        reset: Annotated[bool, Parameter(negative="", help="Drop and recreate `cg`.")] = False,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(name="init", dsn=dsn, reset=reset)

    @app.command(name="sync", help="Extract and sync repository checkout into `cg`.")
    def _cmd_sync(
        *,
        with_metrics: Annotated[
            bool, Parameter(negative="", help="Also ingest VCS churn and SQL coverage telemetry.")
        ] = False,
        sql_cov: Path | None = None,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="sync",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            with_metrics=with_metrics,
            sql_cov=sql_cov,
        )

    @app.command(name="status", help="Show workspace file/node/edge/tombstone counts.")
    def _cmd_status(
        *, opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="status", dsn=opts.dsn, root=opts.root,
            repo_key=opts.repo_key, workspace=opts.workspace,
        )  # fmt: skip

    @app.command(name="query", help="Search symbols by name, qualified name, FTS, or path.")
    def _cmd_query(
        text: str, *, limit: int = 20, offset: int = 0,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="query", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, query=text, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="explore", help="Show top symbols, snippets, and neighborhood.")
    def _cmd_explore(
        text: str, *, limit: int = 5,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="explore", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, query=text, limit=limit,
        )  # fmt: skip

    @app.command(name="node", help="Inspect one symbol (outline or snippet plus neighbors).")
    def _cmd_node(
        symbol: str, *, include_code: bool = True,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="node", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, symbol=symbol, include_code=include_code,
        )  # fmt: skip

    @app.command(name="callers", help="List direct callers/referencers of a symbol.")
    def _cmd_callers(
        symbol: str, *, limit: int = 50, offset: int = 0,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="callers", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, symbol=symbol, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="callees", help="List direct callees/targets of a symbol.")
    def _cmd_callees(
        symbol: str, *, limit: int = 50, offset: int = 0,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="callees", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, symbol=symbol, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="impact", help="Compute transitive Rust/FFI/Python/test/doc impact.")
    def _cmd_impact(
        symbol: str, *, max_depth: int = 4,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="impact", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, symbol=symbol, max_depth=max_depth,
        )  # fmt: skip

    @app.command(name="affected", help="Map changed files or diff hunks to crates, tests, docs.")
    def _cmd_affected(
        *files: str,
        diff: Annotated[bool, Parameter(negative="", help="Read hunks from jj/git diff.")] = False,
        rev: str | None = None, max_depth: int = 4,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="affected", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, files=files, diff=diff, rev=rev, max_depth=max_depth,
        )  # fmt: skip

    @app.command(name="trace", help="Find the shortest cross-layer path between two symbols.")
    def _cmd_trace(
        source: str,
        target: str,
        *,
        direction: TraceDirection = "both",
        max_depth: int = 6,
        include_tests: Annotated[
            bool, Parameter(negative="", help="Include test files in traversal.")
        ] = False,
        opts: Annotated[_RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="trace",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            symbol=source,
            target=target,
            direction=direction,
            max_depth=max_depth,
            include_tests=include_tests,
        )

    @app.command(name="drop-workspace", help="Delete a secondary workspace overlay by cascade.")
    def _cmd_drop_workspace(
        workspace: str, *, repo_key: str | None = None, dsn: str | None = None,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(
            name="drop-workspace", dsn=dsn, repo_key=repo_key, workspace=workspace
        )

    @app.command(name="serve", help="Run the 10-tool stdio JSON-RPC 2.0 MCP server.")
    def _cmd_serve(
        *, mcp: Annotated[bool, Parameter(negative="", help="Enable stdio MCP mode.")] = True,
        root: Path = Path(), repo_key: str | None = None, dsn: str | None = None,
    ) -> _ParsedCommand:  # fmt: skip
        return _ParsedCommand(name="serve", dsn=dsn, root=root, repo_key=repo_key, mcp=mcp)

    _register_extra_commands(app)
    res: object = app(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, _ParsedCommand)
    return res


async def _run_telemetry_ingest(
    pool: Pool, cmd: _ParsedCommand, repo_key: str, workspace: str
) -> TelemetryStats:
    sql_shapes = 0
    sql_edges = 0
    if cmd.sql_cov is not None:
        cov_stats = await ingest_sql_coverage(
            pool, cmd.sql_cov, repo_key=repo_key, workspace=workspace
        )
        sql_shapes = cov_stats.sql_shapes_upserted
        sql_edges = cov_stats.sql_edges_written
    churn = await asyncio.to_thread(collect_vcs_churn, cmd.root.resolve())
    hotspots = await ingest_churn_hotspots(pool, churn, repo_key=repo_key, workspace=workspace)
    return TelemetryStats(
        sql_shapes_upserted=sql_shapes,
        sql_edges_written=sql_edges,
        hotspots_updated=hotspots,
    )


async def _dispatch_nav_cmd(pool: Pool, cmd: _ParsedCommand, repo_key: str, workspace: str) -> str:
    if cmd.name == "node":
        detail = await get_node(
            pool, cmd.symbol, repo_key=repo_key, workspace=workspace, include_code=cmd.include_code
        )
        return format_node_detail(detail, symbol=cmd.symbol, repo_key=repo_key, surface="cli")
    if cmd.name == "callers":
        items, total = await find_callers(
            pool, cmd.symbol, repo_key=repo_key, workspace=workspace,
            limit=cmd.limit, offset=cmd.offset,
        )  # fmt: skip
        return format_symbol_list(
            items, total, header=f"Callers of {cmd.symbol} ({workspace})",
            noun="callers", offset=cmd.offset,
        )  # fmt: skip
    if cmd.name == "callees":
        items, total = await find_callees(
            pool, cmd.symbol, repo_key=repo_key, workspace=workspace,
            limit=cmd.limit, offset=cmd.offset,
        )  # fmt: skip
        return format_symbol_list(
            items, total, header=f"Callees of {cmd.symbol} ({workspace})",
            noun="callees", offset=cmd.offset,
        )  # fmt: skip
    if cmd.name == "impact":
        res = await compute_impact(
            pool, cmd.symbol, repo_key=repo_key, workspace=workspace, max_depth=cmd.max_depth
        )
        return format_impact(res, symbol=cmd.symbol, surface="cli")
    if cmd.name == "trace":
        tr = await trace_path(
            pool, cmd.symbol, cmd.target, repo_key=repo_key, workspace=workspace,
            direction=cmd.direction, max_depth=cmd.max_depth, include_tests=cmd.include_tests,
        )  # fmt: skip
        return format_trace(tr, source=cmd.symbol, target=cmd.target, surface="cli")
    specs = (*cmd.files, *collect_diff_spans(cmd.root, rev=cmd.rev)) if cmd.diff else cmd.files
    res_aff = await find_affected(
        pool, specs, repo_key=repo_key, workspace=workspace, max_depth=cmd.max_depth
    )
    return format_affected(res_aff)


async def _dispatch_analysis_cmd(
    pool: Pool, cmd: _ParsedCommand, repo_key: str, workspace: str
) -> str:
    if cmd.name == "schema":
        schema_res = await inspect_schema(
            pool, cmd.target or None, repo_key=repo_key, workspace=workspace
        )
        return format_schema_inspect(schema_res, target=cmd.target or None, surface="cli")
    if cmd.name == "audit":
        report = await audit_codegraph(pool, repo_key=repo_key, workspace=workspace)
        return format_audit_report(report, surface="cli")
    return await render_codegraph_viz(
        pool,
        repo_key=repo_key,
        workspace=workspace,
        mode=cmd.viz_mode,
        target=cmd.target or None,
        fmt=cmd.viz_format,
        max_depth=cmd.max_depth,
    )


async def _dispatch_query_cmd(
    pool: Pool, cmd: _ParsedCommand, repo_key: str, workspace: str
) -> str:
    if cmd.name == "status":
        status = await codegraph_status(pool, repo_key=repo_key, workspace=workspace)
        return format_status(status, surface="cli")
    if cmd.name == "query":
        items, total = await search_symbols(
            pool, cmd.query, repo_key=repo_key, workspace=workspace,
            limit=cmd.limit, offset=cmd.offset,
        )  # fmt: skip
        return format_symbol_list(
            items, total, header=f"Search {cmd.query!r} ({workspace})", offset=cmd.offset
        )
    if cmd.name == "explore":
        return await explore_area(
            pool, cmd.query, repo_key=repo_key, workspace=workspace,
            limit=cmd.limit, surface="cli",
        )  # fmt: skip
    if cmd.name in ("schema", "audit", "viz"):
        return await _dispatch_analysis_cmd(pool, cmd, repo_key, workspace)
    return await _dispatch_nav_cmd(pool, cmd, repo_key, workspace)


async def _execute_command(
    cmd: _ParsedCommand, *, in_stream: TextIO | None, out_stream: TextIO
) -> int:
    repo_key, workspace = _resolve_context(cmd)
    if cmd.name == "drop-workspace" and workspace == BASE_WORKSPACE:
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
        if cmd.name == "sync":
            await init_codegraph(pool)
            stats = await sync_workspace(pool, cmd.root, repo_key=repo_key, workspace=workspace)
            out_stream.write(format_sync_stats(stats, repo_key=repo_key) + "\n")
            if cmd.with_metrics or cmd.sql_cov is not None:
                t_stats = await _run_telemetry_ingest(pool, cmd, repo_key, workspace)
                out_stream.write(
                    format_telemetry_stats(t_stats, repo_key=repo_key, workspace=workspace) + "\n"
                )
            return 0
        if cmd.name == "ingest-telemetry":
            t_stats = await _run_telemetry_ingest(pool, cmd, repo_key, workspace)
            out_stream.write(
                format_telemetry_stats(t_stats, repo_key=repo_key, workspace=workspace) + "\n"
            )
            return 0
        if cmd.name == "drop-workspace":
            dropped = await drop_workspace(pool, repo_key=repo_key, workspace=workspace)
            label = "Dropped" if dropped else "Workspace not found:"
            out_stream.write(f"{label} {repo_key}/{workspace}\n")
            return 0
        if cmd.name == "serve":
            return await serve_mcp(
                pool, repo_key=repo_key, in_stream=in_stream, out_stream=out_stream
            )
        output = await _dispatch_query_cmd(pool, cmd, repo_key, workspace)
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
        cmd = _parse_cli_args(argv)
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
