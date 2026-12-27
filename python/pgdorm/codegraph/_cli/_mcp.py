"""MCP JSON-RPC 2.0 stdio server and tool manifest for `pgdorm-codegraph`."""

import json
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO

from pgdorm.codegraph._cli._diff_parse import collect_diff_result
from pgdorm.codegraph._cli._format import (
    format_affected,
    format_audit_report,
    format_impact,
    format_node_detail,
    format_schema_inspect,
    format_symbol_list,
    format_trace,
    truncate_output,
)
from pgdorm.codegraph._query import (
    PageSpec,
    StatCache,
    TraceOptions,
    WorkspaceScope,
    audit_codegraph,
    compute_impact,
    ensure_fresh_sync,
    explore_area,
    fetch_neighbor_sources,
    find_affected,
    find_callees,
    find_callers,
    format_freshness_header,
    get_node,
    inspect_schema,
    resolve_repo_root,
    search_symbols,
    trace_path,
)
from pgdorm.codegraph._schema import CodeRepo
from pgdorm.codegraph._sync import QueryLogEntry, detect_workspace_context, record_query_log
from pgdorm.query import select
from pgdorm.runtime import Pool

_VALID_DIRECTIONS: frozenset[str] = frozenset({"forward", "reverse", "both"})

_VALID_SCOPES: frozenset[str] = frozenset({"all", "code", "tests", "docs"})


@dataclass(frozen=True, kw_only=True, slots=True)
class _ToolCtx:
    pool: Pool
    scope: WorkspaceScope
    root: Path | None
    args: Mapping[str, object]


def req_str_arg(args: Mapping[str, object], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise TypeError(f"Expected non-empty string for argument {key!r}")
    return val.strip()


def opt_str_arg(args: Mapping[str, object], key: str) -> str | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, str):
        raise TypeError(f"Expected string for argument {key!r}")
    cleaned = val.strip()
    return cleaned or None


def opt_int_arg(args: Mapping[str, object], key: str, default: int) -> int:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, int) or isinstance(val, bool):
        raise TypeError(f"Expected integer for argument {key!r}")
    return val


def opt_bool_arg(args: Mapping[str, object], key: str, default: bool) -> bool:
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, bool):
        raise TypeError(f"Expected boolean for argument {key!r}")
    return val


def opt_str_list_arg(args: Mapping[str, object], key: str) -> list[str] | None:
    if key not in args or args[key] is None:
        return None
    val = args[key]
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        raise TypeError(f"Expected list of strings for argument {key!r}")
    return list(val)


def _direction_arg(args: Mapping[str, object]) -> Literal["forward", "reverse", "both"]:
    raw = args.get("direction", "forward")
    if raw == "forward":
        return "forward"
    if raw == "reverse":
        return "reverse"
    if raw == "both":
        return "both"
    raise ValueError(f"Invalid direction {raw!r}; expected one of {sorted(_VALID_DIRECTIONS)}")


def _caller_scope_arg(args: Mapping[str, object]) -> str:
    raw = args.get("scope", "all")
    if not isinstance(raw, str) or raw not in _VALID_SCOPES:
        raise ValueError(f"Invalid scope {raw!r}; expected one of {sorted(_VALID_SCOPES)}")
    return raw


def _validate_project_dir(raw: str) -> Path:
    p = Path(raw)
    if not p.is_dir():
        raise ValueError(f"project_path does not exist or is not a directory: {raw!r}")
    return p.resolve()


async def _resolve_single_repo_fallback(pool: Pool) -> str | None:
    rows = await pool.all(select(CodeRepo).columns(CodeRepo.repo_key).limit(2))
    if len(rows) == 1:
        return str(rows[0][0])
    return None


async def _resolve_context(
    pool: Pool,
    args: Mapping[str, object],
    *,
    default_repo_key: str,
    default_workspace: str,
    default_root: Path | None,
) -> tuple[WorkspaceScope, Path | None]:
    project_path = opt_str_arg(args, "project_path")
    if project_path is not None:
        resolved_dir = _validate_project_dir(project_path)
        det_repo, det_ws = detect_workspace_context(resolved_dir)
        ws = opt_str_arg(args, "workspace") or det_ws
        return WorkspaceScope(repo_key=det_repo, workspace=ws), resolved_dir
    repo_key = opt_str_arg(args, "repo_key") or default_repo_key
    if not repo_key:
        fallback = await _resolve_single_repo_fallback(pool)
        if not fallback:
            raise ValueError(
                "No repository context available; pass `project_path` "
                "or start server with `--root`."
            )
        repo_key = fallback
    ws = opt_str_arg(args, "workspace") or default_workspace
    resolved_root = await resolve_repo_root(pool, repo_key=repo_key, explicit_root=default_root)
    return WorkspaceScope(repo_key=repo_key, workspace=ws), resolved_root


async def _tool_explore(ctx: _ToolCtx) -> str:
    return await explore_area(
        ctx.pool,
        req_str_arg(ctx.args, "query"),
        scope=ctx.scope,
        limit=opt_int_arg(ctx.args, "limit", 5),
        include_docs=opt_bool_arg(ctx.args, "include_docs", False),
        include_tests=opt_bool_arg(ctx.args, "include_tests", False),
    )


async def _tool_node(ctx: _ToolCtx) -> str:
    sym = req_str_arg(ctx.args, "symbol")
    det = await get_node(
        ctx.pool,
        sym,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        include_code=opt_bool_arg(ctx.args, "include_code", True),
    )
    return format_node_detail(det, symbol=sym, repo_key=ctx.scope.repo_key, surface="mcp")


async def _tool_search(ctx: _ToolCtx) -> str:
    q = req_str_arg(ctx.args, "query")
    limit = opt_int_arg(ctx.args, "limit", 20)
    offset = opt_int_arg(ctx.args, "offset", 0)
    items, total = await search_symbols(
        ctx.pool,
        q,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        limit=limit,
        offset=offset,
    )
    return format_symbol_list(items, total, header=f"# Search '{q}'", offset=offset)


async def _tool_callers(ctx: _ToolCtx) -> str:
    sym = req_str_arg(ctx.args, "symbol")
    limit = opt_int_arg(ctx.args, "limit", 25)
    offset = opt_int_arg(ctx.args, "offset", 0)
    c_scope = _caller_scope_arg(ctx.args)
    show_snips = opt_bool_arg(ctx.args, "show_snippets", False)
    items, total = await find_callers(
        ctx.pool,
        sym,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        page=PageSpec(limit=limit, offset=offset),
        caller_scope=c_scope,
    )
    sources = (
        await fetch_neighbor_sources(
            ctx.pool, scope=ctx.scope, file_paths=[c.file_path for c in items]
        )
        if show_snips and items
        else None
    )
    return format_symbol_list(
        items, total, header=f"# Callers of {sym}", noun="callers", offset=offset, sources=sources
    )


async def _tool_callees(ctx: _ToolCtx) -> str:
    sym = req_str_arg(ctx.args, "symbol")
    limit = opt_int_arg(ctx.args, "limit", 25)
    offset = opt_int_arg(ctx.args, "offset", 0)
    show_snips = opt_bool_arg(ctx.args, "show_snippets", False)
    items, total = await find_callees(
        ctx.pool,
        sym,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        page=PageSpec(limit=limit, offset=offset),
    )
    sources = (
        await fetch_neighbor_sources(
            ctx.pool, scope=ctx.scope, file_paths=[c.file_path for c in items]
        )
        if show_snips and items
        else None
    )
    return format_symbol_list(
        items, total, header=f"# Callees of {sym}", noun="callees", offset=offset, sources=sources
    )


async def _tool_impact(ctx: _ToolCtx) -> str:
    sym = req_str_arg(ctx.args, "symbol")
    res = await compute_impact(
        ctx.pool,
        sym,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        max_depth=opt_int_arg(ctx.args, "max_depth", 4),
    )
    return format_impact(res, symbol=sym, surface="mcp")


async def _tool_affected(ctx: _ToolCtx) -> str:
    files_arg = opt_str_list_arg(ctx.args, "files")
    use_diff = opt_bool_arg(ctx.args, "diff", files_arg is None)
    rev = opt_str_arg(ctx.args, "rev")
    from_rev = opt_str_arg(ctx.args, "from_rev")
    to_rev = opt_str_arg(ctx.args, "to_rev")
    stack = opt_bool_arg(ctx.args, "stack", False)
    diff_range = ""
    if files_arg is not None:
        specs: list[str] = files_arg
    elif use_diff:
        if ctx.root is None:
            raise ValueError(
                "Cannot compute VCS diff without a repository root; pass `project_path` or `files`."
            )
        diff_res = collect_diff_result(
            ctx.root, rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack
        )
        specs = list(diff_res.spans)
        diff_range = diff_res.diff_range
    else:
        specs = []
    res = await find_affected(
        ctx.pool,
        specs,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        max_depth=opt_int_arg(ctx.args, "max_depth", 4),
        diff_range=diff_range,
    )
    return format_affected(res)


async def _tool_trace(ctx: _ToolCtx) -> str:
    src = req_str_arg(ctx.args, "source")
    tgt = req_str_arg(ctx.args, "target")
    res = await trace_path(
        ctx.pool,
        src,
        tgt,
        scope=ctx.scope,
        options=TraceOptions(
            direction=_direction_arg(ctx.args),
            max_depth=opt_int_arg(ctx.args, "max_depth", 6),
            include_tests=opt_bool_arg(ctx.args, "include_tests", False),
        ),
    )
    return format_trace(res, source=src, target=tgt, surface="mcp")


async def _tool_schema(ctx: _ToolCtx) -> str:
    target = opt_str_arg(ctx.args, "target")
    res = await inspect_schema(
        ctx.pool, target, repo_key=ctx.scope.repo_key, workspace=ctx.scope.workspace
    )
    return format_schema_inspect(res, target=target, surface="mcp")


async def _tool_audit(ctx: _ToolCtx) -> str:
    rep = await audit_codegraph(
        ctx.pool, repo_key=ctx.scope.repo_key, workspace=ctx.scope.workspace
    )
    return format_audit_report(rep, surface="mcp")


_TOOL_HANDLERS: dict[str, Callable[[_ToolCtx], Awaitable[str]]] = {
    "pgdorm_cg_explore": _tool_explore,
    "pgdorm_cg_node": _tool_node,
    "pgdorm_cg_search": _tool_search,
    "pgdorm_cg_callers": _tool_callers,
    "pgdorm_cg_callees": _tool_callees,
    "pgdorm_cg_impact": _tool_impact,
    "pgdorm_cg_affected": _tool_affected,
    "pgdorm_cg_trace": _tool_trace,
    "pgdorm_cg_schema": _tool_schema,
    "pgdorm_cg_audit": _tool_audit,
}


async def execute_mcp_tool(
    name: str,
    arguments: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
    workspace: str = "main",
    root: Path | None = None,
    stat_cache: StatCache | None = None,
) -> str:
    if pool is None:
        raise RuntimeError("CodeGraph database pool is not initialized")
    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        raise ValueError(f"Unknown MCP tool: {name!r}")
    scope, resolved_root = await _resolve_context(
        pool,
        arguments,
        default_repo_key=repo_key,
        default_workspace=workspace,
        default_root=root,
    )
    header = ""
    sync_ms = 0
    files_synced = 0
    if opt_bool_arg(arguments, "auto_sync", True) and resolved_root is not None:
        fresh = await ensure_fresh_sync(pool, resolved_root, scope=scope, stat_cache=stat_cache)
        header = format_freshness_header(fresh) + "\n\n"
        sync_ms, files_synced = fresh.sync_ms, fresh.files_changed
    t0 = time.monotonic()
    body = await handler(_ToolCtx(pool=pool, scope=scope, root=resolved_root, args=arguments))
    query_ms = int((time.monotonic() - t0) * 1000)
    await record_query_log(
        pool,
        QueryLogEntry(
            repo_key=scope.repo_key,
            workspace=scope.workspace,
            surface="mcp",
            tool_name=name,
            query_text=str(arguments.get("query") or arguments.get("symbol") or ""),
            sync_ms=sync_ms,
            query_ms=query_ms,
            files_synced=files_synced,
        ),
    )
    return truncate_output(f"{header}{body}" if header else body)


MCP_PROTOCOL_VERSION = "2024-11-05"

_COMMON_PROPS: dict[str, dict[str, object]] = {
    "project_path": {"type": "string", "description": "Optional workspace/repo root path."},
    "workspace": {"type": "string", "description": "Optional workspace overlay name."},
    "auto_sync": {"type": "boolean", "description": "Auto-sync dirty files before querying."},
}


def _tool(
    name: str,
    description: str,
    props: dict[str, dict[str, object]],
    required: list[str] | None = None,
) -> dict[str, object]:
    schema: dict[str, object] = (
        {"type": "object", "properties": {**props, **_COMMON_PROPS}, "required": required}
        if required
        else {"type": "object", "properties": {**props, **_COMMON_PROPS}}
    )
    return {"name": name, "description": description, "inputSchema": schema}


MCP_TOOLS: tuple[dict[str, object], ...] = (
    _tool(
        "pgdorm_cg_explore",
        "Explore an area of the codebase with ranked code-first snippets and neighborhoods.",
        {
            "query": {"type": "string"},
            "limit": {"type": "integer"},
            "include_docs": {"type": "boolean"},
            "include_tests": {"type": "boolean"},
        },
        ["query"],
    ),
    _tool(
        "pgdorm_cg_node",
        "Inspect a symbol or file structural outline with callers, callees, and health badges.",
        {"symbol": {"type": "string"}, "include_code": {"type": "boolean"}},
        ["symbol"],
    ),
    _tool(
        "pgdorm_cg_search",
        "Search symbols across Python and Markdown docs.",
        {"query": {"type": "string"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}},
        ["query"],
    ),
    _tool(
        "pgdorm_cg_callers",
        "List callers/referrers of a symbol with optional scope filtering and inline snippets.",
        {
            "symbol": {"type": "string"},
            "scope": {"type": "string", "enum": ["all", "code", "tests", "docs"]},
            "show_snippets": {"type": "boolean"},
            "limit": {"type": "integer"},
            "offset": {"type": "integer"},
        },
        ["symbol"],
    ),
    _tool(
        "pgdorm_cg_callees",
        "List callees of a symbol with optional target snippets.",
        {
            "symbol": {"type": "string"},
            "show_snippets": {"type": "boolean"},
            "limit": {"type": "integer"},
            "offset": {"type": "integer"},
        },
        ["symbol"],
    ),
    _tool(
        "pgdorm_cg_impact",
        "Compute reverse blast radius (tests, docs, Python files).",
        {"symbol": {"type": "string"}, "max_depth": {"type": "integer"}},
        ["symbol"],
    ),
    _tool(
        "pgdorm_cg_affected",
        "Map changed files or live VCS diff hunks to changed symbols, dead helpers, and tests.",
        {
            "files": {"type": "array", "items": {"type": "string"}},
            "diff": {"type": "boolean"},
            "rev": {"type": "string"},
            "from_rev": {"type": "string"},
            "to_rev": {"type": "string"},
            "stack": {"type": "boolean"},
            "max_depth": {"type": "integer"},
        },
    ),
    _tool(
        "pgdorm_cg_trace",
        "Find shortest call/ORM/table path between two symbols.",
        {
            "source": {"type": "string"},
            "target": {"type": "string"},
            "direction": {"type": "string", "enum": ["forward", "reverse", "both"]},
            "max_depth": {"type": "integer"},
            "include_tests": {"type": "boolean"},
        },
        ["source", "target"],
    ),
    _tool(
        "pgdorm_cg_schema",
        "Inspect pgdorm ORM tables, columns, constraints, FKs, readers, and writers.",
        {"target": {"type": "string"}},
    ),
    _tool(
        "pgdorm_cg_audit",
        "Audit untransacted multi-writes, escape hatches, unreferenced columns, and migrations.",
        {},
    ),
)

_SERVER_INSTRUCTIONS = (
    "Use `pgdorm_cg_explore` to orient in unfamiliar areas, `pgdorm_cg_node` for file/symbol "
    "outlines, `pgdorm_cg_callers` before edits, and `pgdorm_cg_affected` after edits."
)


def _ok_resp(req_id: object, result: object) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err_resp(req_id: object, code: int, message: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_result(text: str, *, is_error: bool = False) -> dict[str, object]:
    return {"isError": is_error, "content": [{"type": "text", "text": text}]}


async def _handle_tools_call(
    req_id: object,
    params: object,
    *,
    pool: Pool | None,
    repo_key: str,
    workspace: str,
    root: Path | None,
    stat_cache: StatCache | None,
) -> dict[str, object]:
    if not isinstance(params, Mapping):
        return _err_resp(req_id, -32602, "Invalid params: expected object")
    tool_name = params.get("name")
    if not isinstance(tool_name, str):
        return _err_resp(req_id, -32602, "Invalid params: missing string 'name'")
    raw_args = params.get("arguments") or {}
    if not isinstance(raw_args, Mapping):
        return _err_resp(req_id, -32602, "Invalid params: 'arguments' must be an object")
    try:
        text = await execute_mcp_tool(
            tool_name,
            raw_args,
            pool=pool,
            repo_key=repo_key,
            workspace=workspace,
            root=root,
            stat_cache=stat_cache,
        )
    except Exception as exc:  # noqa: BLE001
        return _ok_resp(req_id, _tool_result(str(exc), is_error=True))
    return _ok_resp(req_id, _tool_result(text, is_error=False))


async def dispatch_mcp_message(
    message: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
    workspace: str = "main",
    root: Path | None = None,
    stat_cache: StatCache | None = None,
) -> dict[str, object] | None:
    req_id = message.get("id")
    method = message.get("method")
    if not isinstance(method, str):
        return _err_resp(req_id, -32600, "Invalid Request: missing method")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        resp: dict[str, object] = _ok_resp(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pgdorm-codegraph", "version": "2"},
                "instructions": _SERVER_INSTRUCTIONS,
            },
        )
    elif method == "ping":
        resp = _ok_resp(req_id, {})
    elif method == "tools/list":
        resp = _ok_resp(req_id, {"tools": list(MCP_TOOLS)})
    elif method == "tools/call":
        resp = await _handle_tools_call(
            req_id,
            message.get("params"),
            pool=pool,
            repo_key=repo_key,
            workspace=workspace,
            root=root,
            stat_cache=stat_cache,
        )
    else:
        resp = _err_resp(req_id, -32601, f"Method not found: {method}")
    return resp


async def serve_mcp(
    pool: Pool | None,
    *,
    repo_key: str,
    workspace: str = "main",
    root: Path | None = None,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> int:
    reader = in_stream if in_stream is not None else sys.stdin
    writer = out_stream if out_stream is not None else sys.stdout
    cache = StatCache()
    for raw_line in reader:
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed: object = json.loads(line)
        except json.JSONDecodeError as exc:
            resp: dict[str, object] | None = _err_resp(None, -32700, f"Parse error: {exc}")
        else:
            if not isinstance(parsed, Mapping):
                resp = _err_resp(None, -32600, "Invalid Request: expected JSON object")
            else:
                resp = await dispatch_mcp_message(
                    parsed,
                    pool=pool,
                    repo_key=repo_key,
                    workspace=workspace,
                    root=root,
                    stat_cache=cache,
                )
        if resp is not None:
            writer.write(json.dumps(resp) + "\n")
            writer.flush()
    return 0
