"""`cyclopts` argument definitions and typed command parser for `pgdorm-codegraph`."""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pgdorm.codegraph._query import CallerScope, TraceDirection, VizFormat, VizMode


@dataclass(frozen=True, kw_only=True, slots=True)
class RepoOpts:
    workspace: str | None = None
    root: Path | None = None
    repo_key: str | None = None
    dsn: str | None = None
    no_sync: bool = False


_DEFAULT_REPO_OPTS = RepoOpts()


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCommand:
    name: str
    dsn: str | None = None
    root: Path | None = None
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
    include_docs: bool = False
    caller_scope: CallerScope = "all"
    show_snippets: bool = False
    no_sync: bool = False
    reset: bool = False
    include_code: bool = True
    limit: int = 20
    offset: int = 0
    max_depth: int = 4
    days: int = 30
    mcp: bool = False
    with_metrics: bool = False
    sql_cov: Path | None = None
    viz_mode: VizMode = "fullstack"
    viz_format: VizFormat = "dot"


def _register_extra_commands(app: object) -> None:
    from cyclopts import App, Parameter  # noqa: PLC0415

    assert isinstance(app, App)

    @app.command(
        name="ingest-telemetry", help="Ingest SQL branch coverage and/or VCS churn metrics."
    )
    def _cmd_ingest_telemetry(
        *,
        sql_cov: Path | None = None,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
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
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
            name="schema",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            no_sync=opts.no_sync,
            target=target,
        )

    @app.command(name="audit", help="Run architectural health audit on the workspace code graph.")
    def _cmd_audit(
        *,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
            name="audit",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            no_sync=opts.no_sync,
        )

    @app.command(name="stats", help="Show usage, latency, miss-rate, and unused-tool telemetry.")
    def _cmd_stats(
        *,
        days: int = 30,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
            name="stats",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            days=days,
        )

    @app.command(name="viz", help="Export Graphviz DOT or SVG diagram from the code graph.")
    def _cmd_viz(
        *,
        mode: VizMode = "fullstack",
        target: str = "",
        fmt: Annotated[VizFormat, Parameter(name="--format")] = "dot",
        max_depth: int = 4,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
            name="viz",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            no_sync=opts.no_sync,
            target=target,
            viz_mode=mode,
            viz_format=fmt,
            max_depth=max_depth,
        )


def parse_cli_args(raw_argv: Sequence[str]) -> ParsedCommand | None:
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
    ) -> ParsedCommand:
        return ParsedCommand(name="init", dsn=dsn, reset=reset)

    @app.command(name="sync", help="Extract and sync repository checkout into `cg`.")
    def _cmd_sync(
        *,
        with_metrics: Annotated[
            bool, Parameter(negative="", help="Also ingest VCS churn and SQL coverage telemetry.")
        ] = False,
        sql_cov: Path | None = None,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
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
        *, opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS
    ) -> ParsedCommand:
        return ParsedCommand(
            name="status", dsn=opts.dsn, root=opts.root,
            repo_key=opts.repo_key, workspace=opts.workspace, no_sync=opts.no_sync,
        )  # fmt: skip

    @app.command(name="query", help="Search symbols by name, qualified name, FTS, or path.")
    def _cmd_query(
        text: str, *, limit: int = 20, offset: int = 0,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="query", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, query=text, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="explore", help="Show code-first symbols, snippets, callers, and FFI hops.")
    def _cmd_explore(
        text: str, *, limit: int = 5,
        include_docs: Annotated[bool, Parameter(negative="", help="Include doc sections.")] = False,
        include_tests: Annotated[bool, Parameter(negative="", help="Include test files.")] = False,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="explore", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, query=text, limit=limit,
            include_docs=include_docs, include_tests=include_tests,
        )  # fmt: skip

    @app.command(name="node", help="Inspect one symbol or file path (outline or snippet).")
    def _cmd_node(
        symbol: str, *, include_code: bool = True,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="node", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync,
            symbol=symbol, include_code=include_code,
        )  # fmt: skip

    @app.command(name="callers", help="List direct callers/referencers of a symbol.")
    def _cmd_callers(
        symbol: str, *, scope: CallerScope = "all",
        show_snippets: Annotated[bool, Parameter(negative="", help="3-line callsites.")] = False,
        limit: int = 50, offset: int = 0,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="callers", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, symbol=symbol,
            caller_scope=scope, show_snippets=show_snippets, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="callees", help="List direct callees/targets of a symbol.")
    def _cmd_callees(
        symbol: str, *, scope: CallerScope = "all",
        show_snippets: Annotated[bool, Parameter(negative="", help="3-line target lines.")] = False,
        limit: int = 50, offset: int = 0,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="callees", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, symbol=symbol,
            caller_scope=scope, show_snippets=show_snippets, limit=limit, offset=offset,
        )  # fmt: skip

    @app.command(name="impact", help="Compute transitive Rust/FFI/Python/test/doc impact.")
    def _cmd_impact(
        symbol: str, *, max_depth: int = 4,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="impact", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, symbol=symbol, max_depth=max_depth,
        )  # fmt: skip

    @app.command(name="affected", help="Map changed files or diff hunks to crates, tests, docs.")
    def _cmd_affected(
        *files: str,
        diff: Annotated[bool, Parameter(negative="", help="Read hunks from jj/git diff.")] = False,
        rev: str | None = None, max_depth: int = 4,
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="affected", dsn=opts.dsn, root=opts.root, repo_key=opts.repo_key,
            workspace=opts.workspace, no_sync=opts.no_sync, files=files, diff=diff, rev=rev,
            max_depth=max_depth,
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
        opts: Annotated[RepoOpts, Parameter(name="*")] = _DEFAULT_REPO_OPTS,
    ) -> ParsedCommand:
        return ParsedCommand(
            name="trace",
            dsn=opts.dsn,
            root=opts.root,
            repo_key=opts.repo_key,
            workspace=opts.workspace,
            no_sync=opts.no_sync,
            symbol=source,
            target=target,
            direction=direction,
            max_depth=max_depth,
            include_tests=include_tests,
        )

    @app.command(name="drop-workspace", help="Delete a secondary workspace overlay by cascade.")
    def _cmd_drop_workspace(
        workspace: str, *, repo_key: str | None = None, dsn: str | None = None,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(name="drop-workspace", dsn=dsn, repo_key=repo_key, workspace=workspace)

    @app.command(name="serve", help="Run the 10-tool stdio JSON-RPC 2.0 MCP server.")
    def _cmd_serve(
        *, mcp: Annotated[bool, Parameter(negative="", help="Enable stdio MCP mode.")] = True,
        root: Path = Path(), repo_key: str | None = None,
        workspace: str | None = None, dsn: str | None = None,
    ) -> ParsedCommand:  # fmt: skip
        return ParsedCommand(
            name="serve", dsn=dsn, root=root, repo_key=repo_key, workspace=workspace, mcp=mcp
        )

    _register_extra_commands(app)
    res: object = app(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, ParsedCommand)
    return res
