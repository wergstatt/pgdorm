"""Typer 0.29+ core state, shared options, and read/graph query commands for `pgdorm-codegraph`."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, TextIO

import typer

from pgdorm.codegraph._cli._diff_parse import collect_diff_result
from pgdorm.codegraph._cli._format import format_node_detail, format_symbol_list
from pgdorm.codegraph._cli._format_audit import format_audit_report, format_schema_inspect
from pgdorm.codegraph._cli._format_graph import format_affected, format_impact, format_trace
from pgdorm.codegraph._query import (
    PageSpec,
    TraceOptions,
    VizOptions,
    WorkspaceScope,
    audit_codegraph,
    compute_impact,
    explore_area,
    fetch_neighbor_sources,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    inspect_schema,
    render_codegraph_viz,
    search_symbols,
    trace_path,
)
from pgdorm.runtime import Pool

OptDsn = Annotated[str | None, typer.Option("--dsn", help="PostgreSQL connection DSN.")]
OptRoot = Annotated[Path | None, typer.Option("--root", help="Repository root directory.")]
OptRepoKey = Annotated[str | None, typer.Option("--repo-key", help="Override repository key.")]
OptWorkspace = Annotated[str | None, typer.Option("--workspace", help="Override workspace name.")]
OptNoSync = Annotated[
    bool, typer.Option("--no-sync", help="Skip automatic dirty-file freshness sync.")
]
OptLimit = Annotated[int, typer.Option("--limit", help="Maximum rows to return.")]
OptOffset = Annotated[int, typer.Option("--offset", help="Pagination offset.")]
OptMaxDepth = Annotated[int, typer.Option("--max-depth", help="Maximum graph traversal depth.")]
OptShowSnippets = Annotated[
    bool, typer.Option("--show-snippets", help="Include source snippets around call sites.")
]
OptSqlCov = Annotated[
    Path | None, typer.Option("--sql-cov", help="Path to SQL coverage JSON report.")
]

CallerScope = Literal["all", "code", "tests", "docs"]
TraceDirection = Literal["forward", "reverse", "both"]
TestTier = Literal["unit", "integration", "docs", "all"]
VizMode = Literal["dataflow", "schema", "layers", "package", "calls", "impact", "trace"]
VizFormat = Literal["dot", "svg"]


@dataclass(frozen=True, kw_only=True, slots=True)
class ScopeOpts:
    dsn: str | None = None
    root: Path | None = None
    repo_key: str | None = None
    workspace: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ExecCtx:
    scope: WorkspaceScope
    root: Path
    scope_opts: ScopeOpts
    in_stream: TextIO | None
    out: TextIO


@dataclass(frozen=True, kw_only=True, slots=True)
class CliAction:
    scope_opts: ScopeOpts
    ensure_db: bool = False
    precheck: Callable[[], None] | None = None
    run_offline: Callable[[ExecCtx], Awaitable[int]] | None = None
    run_connected: Callable[[Pool, ExecCtx], Awaitable[int]] | None = None
    query_tool: str = ""
    query_text: str = ""
    no_sync: bool = False
    run_query: Callable[[Pool, ExecCtx], Awaitable[str]] | None = None


class ActionBox:
    __slots__ = ("action",)

    def __init__(self) -> None:
        self.action: CliAction | None = None


def store_action(ctx: typer.Context, action: CliAction) -> None:
    if isinstance(ctx.obj, ActionBox):
        ctx.obj.action = action


def _store_query(
    ctx: typer.Context,
    tool: str,
    text: str,
    fn: Callable[[Pool, ExecCtx], Awaitable[str]],
    *,
    scope: ScopeOpts,
    no_sync: bool,
) -> None:
    store_action(
        ctx,
        CliAction(
            scope_opts=scope, query_tool=tool, query_text=text, no_sync=no_sync, run_query=fn
        ),
    )


APP = typer.Typer(
    name="pgdorm-codegraph",
    help="PostgreSQL-backed Python & Markdown CodeGraph CLI and MCP server.",
    pretty_exceptions_show_locals=False,
    add_completion=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@APP.callback(invoke_without_command=True)
def _root_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@APP.command("query")
def cmd_query(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Search pattern or symbol query.")],
    *,
    limit: OptLimit = 20,
    offset: OptOffset = 0,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Search symbols."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        items, total = await search_symbols(
            pool,
            query,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            limit=limit,
            offset=offset,
        )
        return format_symbol_list(items, total, header=f"# Query '{query}'", offset=offset)

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "query", query, _q, scope=scope, no_sync=no_sync)


@APP.command("explore")
def cmd_explore(
    ctx: typer.Context,
    query: Annotated[str, typer.Argument(help="Area or symbol query to explore.")],
    *,
    limit: OptLimit = 20,
    include_docs: Annotated[
        bool, typer.Option("--include-docs", help="Include Markdown doc sections.")
    ] = False,
    include_tests: Annotated[
        bool, typer.Option("--include-tests", help="Include test symbols.")
    ] = False,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Explore area with snippets & neighborhood."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        return await explore_area(
            pool,
            query,
            scope=ec.scope,
            limit=limit,
            include_docs=include_docs,
            include_tests=include_tests,
        )

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "explore", query, _q, scope=scope, no_sync=no_sync)


@APP.command("node")
def cmd_node(
    ctx: typer.Context,
    symbol: Annotated[str, typer.Argument(help="Symbol name or file path.")],
    *,
    no_code: Annotated[bool, typer.Option("--no-code", help="Omit source snippet.")] = False,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Inspect symbol or file outline."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        det = await get_node(
            pool,
            symbol,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            include_code=not no_code,
        )
        return format_node_detail(det, symbol=symbol, repo_key=ec.scope.repo_key, surface="cli")

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "node", symbol, _q, scope=scope, no_sync=no_sync)


@APP.command("callers")
def cmd_callers(
    ctx: typer.Context,
    symbol: Annotated[str, typer.Argument(help="Target symbol to inspect callers for.")],
    *,
    caller_scope: Annotated[
        CallerScope, typer.Option("--scope", help="Filter caller scope.")
    ] = "all",
    show_snippets: OptShowSnippets = False,
    limit: OptLimit = 20,
    offset: OptOffset = 0,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """List callers of a symbol."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        items, total = await find_callers(
            pool,
            symbol,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            page=PageSpec(limit=limit, offset=offset),
            caller_scope=caller_scope,
        )
        srcs = (
            await fetch_neighbor_sources(
                pool, scope=ec.scope, file_paths=[c.file_path for c in items]
            )
            if show_snippets and items
            else None
        )
        return format_symbol_list(
            items,
            total,
            header=f"# Callers of {symbol}",
            noun="callers",
            offset=offset,
            sources=srcs,
        )

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "callers", symbol, _q, scope=scope, no_sync=no_sync)


@APP.command("callees")
def cmd_callees(
    ctx: typer.Context,
    symbol: Annotated[str, typer.Argument(help="Source symbol to inspect callees for.")],
    *,
    show_snippets: OptShowSnippets = False,
    limit: OptLimit = 20,
    offset: OptOffset = 0,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """List callees of a symbol."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        items, total = await find_callees(
            pool,
            symbol,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            page=PageSpec(limit=limit, offset=offset),
        )
        srcs = (
            await fetch_neighbor_sources(
                pool, scope=ec.scope, file_paths=[c.file_path for c in items]
            )
            if show_snippets and items
            else None
        )
        return format_symbol_list(
            items,
            total,
            header=f"# Callees of {symbol}",
            noun="callees",
            offset=offset,
            sources=srcs,
        )

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "callees", symbol, _q, scope=scope, no_sync=no_sync)


@APP.command("impact")
def cmd_impact(
    ctx: typer.Context,
    symbol: Annotated[str, typer.Argument(help="Focal symbol for reverse impact analysis.")],
    *,
    max_depth: OptMaxDepth = 4,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Compute reverse impact blast radius."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        imp = await compute_impact(
            pool,
            symbol,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            max_depth=max_depth,
        )
        return format_impact(imp, symbol=symbol, surface="cli")

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "impact", symbol, _q, scope=scope, no_sync=no_sync)


@APP.command("affected")
def cmd_affected(
    ctx: typer.Context,
    files: Annotated[
        list[str] | None, typer.Argument(help="Changed file paths or file:start-end specs.")
    ] = None,
    *,
    diff: Annotated[bool, typer.Option("--diff", help="Read hunks from VCS diff.")] = False,
    rev: Annotated[str | None, typer.Option("--rev", help="Single VCS revision to diff.")] = None,
    from_rev: Annotated[str | None, typer.Option("--from", help="Start revision.")] = None,
    to_rev: Annotated[str | None, typer.Option("--to", help="End revision.")] = None,
    stack: Annotated[bool, typer.Option("--stack", help="Diff full stack against trunk.")] = False,
    max_depth: OptMaxDepth = 4,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Find impacted tests/docs from changed files or VCS diff."""
    file_tuple = tuple(files or ())

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        use_diff = diff or stack or bool(from_rev or to_rev or rev)
        if use_diff:
            diff_res = collect_diff_result(
                ec.root, rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack
            )
            specs, diff_range = list(diff_res.spans), diff_res.diff_range
        else:
            specs, diff_range = list(file_tuple), ""
        aff = await find_affected(
            pool,
            specs,
            repo_key=ec.scope.repo_key,
            workspace=ec.scope.workspace,
            max_depth=max_depth,
            diff_range=diff_range,
        )
        return format_affected(aff)

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "affected", "", _q, scope=scope, no_sync=no_sync)


@APP.command("trace")
def cmd_trace(
    ctx: typer.Context,
    source: Annotated[str, typer.Argument(help="Source symbol name.")],
    target: Annotated[str, typer.Argument(help="Target symbol name.")],
    *,
    direction: Annotated[
        TraceDirection, typer.Option("--direction", help="Graph traversal direction.")
    ] = "forward",
    max_depth: OptMaxDepth = 6,
    include_tests: Annotated[
        bool, typer.Option("--include-tests", help="Allow paths traversing tests.")
    ] = False,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Find shortest path between two symbols."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        tr = await trace_path(
            pool,
            source,
            target,
            scope=ec.scope,
            options=TraceOptions(
                direction=direction, max_depth=max_depth, include_tests=include_tests
            ),
        )
        return format_trace(tr, source=source, target=target, surface="cli")

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "trace", source, _q, scope=scope, no_sync=no_sync)


@APP.command("schema")
def cmd_schema(
    ctx: typer.Context,
    target: Annotated[str | None, typer.Argument(help="Optional table or schema filter.")] = None,
    *,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Inspect ORM tables, columns, and FKs."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        sch = await inspect_schema(
            pool, target, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace
        )
        return format_schema_inspect(sch, target=target, surface="cli")

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "schema", target or "", _q, scope=scope, no_sync=no_sync)


@APP.command("audit")
def cmd_audit(
    ctx: typer.Context,
    *,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Run architectural guardrail audit."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        rep = await audit_codegraph(pool, repo_key=ec.scope.repo_key, workspace=ec.scope.workspace)
        return format_audit_report(rep, surface="cli")

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "audit", "", _q, scope=scope, no_sync=no_sync)


@APP.command("viz")
def cmd_viz(
    ctx: typer.Context,
    *,
    mode: Annotated[VizMode, typer.Option("--mode", help="Visualization mode.")] = "dataflow",
    target: Annotated[str | None, typer.Option("--target", help="Optional focal symbol.")] = None,
    fmt: Annotated[VizFormat, typer.Option("--format", help="Output format.")] = "dot",
    max_depth: OptMaxDepth = 4,
    no_sync: OptNoSync = False,
    dsn: OptDsn = None,
    root: OptRoot = None,
    repo_key: OptRepoKey = None,
    workspace: OptWorkspace = None,
) -> None:
    """Render Graphviz DOT/SVG visualization (schema|layers|dataflow|calls)."""

    async def _q(pool: Pool, ec: ExecCtx) -> str:
        return await render_codegraph_viz(
            pool,
            scope=ec.scope,
            options=VizOptions(mode=mode, target=target, fmt=fmt, max_depth=max_depth),
        )

    scope = ScopeOpts(dsn=dsn, root=root, repo_key=repo_key, workspace=workspace)
    _store_query(ctx, "viz", target or "", _q, scope=scope, no_sync=no_sync)
