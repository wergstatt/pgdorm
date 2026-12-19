"""`cyclopts`-powered CLI for `pgdorm-codegraph` / `python -m pgdorm.codegraph`."""

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, TextIO

from pgdorm._pgdorm import PostgresError
from pgdorm.codegraph._cli._format import (
    format_affected,
    format_impact,
    format_node_detail,
    format_status,
    format_symbol_list,
    format_sync_stats,
)
from pgdorm.codegraph._cli._mcp import serve_mcp
from pgdorm.codegraph._query import (
    codegraph_status,
    compute_impact,
    explore_area,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    search_symbols,
    sync_workspace,
)
from pgdorm.codegraph._sync import BASE_WORKSPACE, ensure_database, init_codegraph, resolve_dsn
from pgdorm.runtime import Pool


@dataclass(frozen=True, kw_only=True, slots=True)
class _ParsedCommand:
    name: str
    dsn: str | None = None
    root: Path = Path()
    repo_key: str | None = None
    workspace: str = BASE_WORKSPACE
    query: str = ""
    symbol: str = ""
    files: tuple[str, ...] = ()
    reset: bool = False
    include_code: bool = True
    limit: int = 20
    offset: int = 0
    max_depth: int = 4
    mcp: bool = False


def _resolve_repo_key(root: Path, repo_key: str | None) -> str:
    return repo_key or root.resolve().name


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
        workspace: str = BASE_WORKSPACE,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="sync", dsn=dsn, root=root, repo_key=repo_key, workspace=workspace
        )

    @app.command(name="status", help="Show workspace file/node/edge/tombstone counts.")
    def _cmd_status(
        *,
        workspace: str = BASE_WORKSPACE,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="status", dsn=dsn, root=root, repo_key=repo_key, workspace=workspace
        )

    @app.command(name="query", help="Search symbols by name, qualified name, or path.")
    def _cmd_query(
        text: str,
        *,
        workspace: str = BASE_WORKSPACE,
        limit: int = 20,
        offset: int = 0,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="query",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            query=text,
            limit=limit,
            offset=offset,
        )

    @app.command(name="explore", help="Show top symbols, snippets, and neighborhood.")
    def _cmd_explore(
        text: str,
        *,
        workspace: str = BASE_WORKSPACE,
        limit: int = 5,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="explore",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            query=text,
            limit=limit,
        )

    @app.command(name="node", help="Inspect one symbol (outline or snippet plus neighbors).")
    def _cmd_node(
        symbol: str,
        *,
        workspace: str = BASE_WORKSPACE,
        include_code: bool = True,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="node",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            symbol=symbol,
            include_code=include_code,
        )

    @app.command(name="callers", help="List direct callers/referencers of a symbol.")
    def _cmd_callers(
        symbol: str,
        *,
        workspace: str = BASE_WORKSPACE,
        limit: int = 50,
        offset: int = 0,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="callers",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            symbol=symbol,
            limit=limit,
            offset=offset,
        )

    @app.command(name="callees", help="List direct callees/targets of a symbol.")
    def _cmd_callees(
        symbol: str,
        *,
        workspace: str = BASE_WORKSPACE,
        limit: int = 50,
        offset: int = 0,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="callees",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            symbol=symbol,
            limit=limit,
            offset=offset,
        )

    @app.command(name="impact", help="Compute transitive Rust/FFI/Python/test/doc impact.")
    def _cmd_impact(
        symbol: str,
        *,
        workspace: str = BASE_WORKSPACE,
        max_depth: int = 4,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="impact",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            symbol=symbol,
            max_depth=max_depth,
        )

    @app.command(name="affected", help="Map changed files to affected crates, tests, and docs.")
    def _cmd_affected(
        *files: str,
        workspace: str = BASE_WORKSPACE,
        max_depth: int = 4,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(
            name="affected",
            dsn=dsn,
            root=root,
            repo_key=repo_key,
            workspace=workspace,
            files=files,
            max_depth=max_depth,
        )

    @app.command(name="serve", help="Run the 7-tool stdio JSON-RPC 2.0 MCP server.")
    def _cmd_serve(
        *,
        mcp: Annotated[bool, Parameter(negative="", help="Enable stdio MCP mode.")] = True,
        root: Path = Path(),
        repo_key: str | None = None,
        dsn: str | None = None,
    ) -> _ParsedCommand:
        return _ParsedCommand(name="serve", dsn=dsn, root=root, repo_key=repo_key, mcp=mcp)

    res: object = app(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, _ParsedCommand)
    return res


async def _dispatch_nav_cmd(pool: Pool, cmd: _ParsedCommand, repo_key: str) -> str:
    if cmd.name == "node":
        detail = await get_node(
            pool,
            cmd.symbol,
            repo_key=repo_key,
            workspace=cmd.workspace,
            include_code=cmd.include_code,
        )
        return format_node_detail(detail, symbol=cmd.symbol, repo_key=repo_key)
    if cmd.name == "callers":
        items, total = await find_callers(
            pool,
            cmd.symbol,
            repo_key=repo_key,
            workspace=cmd.workspace,
            limit=cmd.limit,
            offset=cmd.offset,
        )
        return format_symbol_list(
            items,
            total,
            header=f"Callers of {cmd.symbol} ({cmd.workspace})",
            noun="callers",
            offset=cmd.offset,
        )
    if cmd.name == "callees":
        items, total = await find_callees(
            pool,
            cmd.symbol,
            repo_key=repo_key,
            workspace=cmd.workspace,
            limit=cmd.limit,
            offset=cmd.offset,
        )
        return format_symbol_list(
            items,
            total,
            header=f"Callees of {cmd.symbol} ({cmd.workspace})",
            noun="callees",
            offset=cmd.offset,
        )
    if cmd.name == "impact":
        res = await compute_impact(
            pool,
            cmd.symbol,
            repo_key=repo_key,
            workspace=cmd.workspace,
            max_depth=cmd.max_depth,
        )
        return format_impact(res, symbol=cmd.symbol)
    res_aff = await find_affected(
        pool,
        cmd.files,
        repo_key=repo_key,
        workspace=cmd.workspace,
        max_depth=cmd.max_depth,
    )
    return format_affected(res_aff)


async def _dispatch_query_cmd(
    pool: Pool,
    cmd: _ParsedCommand,
    repo_key: str,
) -> str:
    if cmd.name == "status":
        status = await codegraph_status(pool, repo_key=repo_key, workspace=cmd.workspace)
        return format_status(status)
    if cmd.name == "query":
        items, total = await search_symbols(
            pool,
            cmd.query,
            repo_key=repo_key,
            workspace=cmd.workspace,
            limit=cmd.limit,
            offset=cmd.offset,
        )
        return format_symbol_list(
            items, total, header=f"Search {cmd.query!r} ({cmd.workspace})", offset=cmd.offset
        )
    if cmd.name == "explore":
        return await explore_area(
            pool, cmd.query, repo_key=repo_key, workspace=cmd.workspace, limit=cmd.limit
        )
    return await _dispatch_nav_cmd(pool, cmd, repo_key)


async def _execute_command(
    cmd: _ParsedCommand,
    *,
    in_stream: TextIO | None,
    out_stream: TextIO,
) -> int:
    dsn = resolve_dsn(cmd.dsn)
    repo_key = _resolve_repo_key(cmd.root, cmd.repo_key)
    if cmd.name == "init":
        await ensure_database(dsn)
        async with await Pool.connect(dsn, max_size=2) as pool:
            await init_codegraph(pool, reset=cmd.reset)
        out_stream.write(f"Initialized codegraph schema (reset={cmd.reset}).\n")
        return 0
    async with await Pool.connect(dsn, max_size=4) as pool:
        if cmd.name == "sync":
            await init_codegraph(pool)
            stats = await sync_workspace(pool, cmd.root, repo_key=repo_key, workspace=cmd.workspace)
            out_stream.write(format_sync_stats(stats, repo_key=repo_key) + "\n")
            return 0
        if cmd.name == "serve":
            return await serve_mcp(
                pool, repo_key=repo_key, in_stream=in_stream, out_stream=out_stream
            )
        output = await _dispatch_query_cmd(pool, cmd, repo_key)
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
    except (ValueError, PostgresError) as exc:
        stderr.write(f"Error: {exc}\n")
        return 1


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    args = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(args))
