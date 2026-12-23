"""Lean 10-tool stdio JSON-RPC 2.0 MCP server with transparent auto-sync and telemetry."""

import asyncio
import json
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from pgdorm._pgdorm import PostgresError
from pgdorm.codegraph._cli._format import truncate_output
from pgdorm.codegraph._cli._mcp_exec import (
    McpContext,
    ToolOutcome,
    bool_arg,
    execute_mcp_tool,
    opt_str_arg,
)
from pgdorm.codegraph._cli._mcp_tools import (
    MCP_INSTRUCTIONS,
    MCP_PROTOCOL_VERSION,
    MCP_TOOL_NAMES,
    MCP_TOOLS,
)
from pgdorm.codegraph._query import (
    FreshnessResult,
    StatCache,
    ensure_fresh_sync,
    format_freshness_header,
    resolve_repo_root,
)
from pgdorm.codegraph._schema import CodeRepo
from pgdorm.codegraph._sync import (
    BASE_WORKSPACE,
    QueryLogEntry,
    WorkspaceScope,
    detect_workspace_context,
    record_query_log,
)
from pgdorm.query import select
from pgdorm.runtime import Pool

_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602


def _rpc_result(req_id: object, result: dict[str, object]) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: object, code: int, message: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_text(text: str, *, is_error: bool = False) -> dict[str, object]:
    return {"content": [{"type": "text", "text": truncate_output(text)}], "isError": is_error}


def _existing_dir(path: Path) -> Path | None:
    resolved = path.resolve()
    return resolved if resolved.is_dir() else None


async def _fallback_single_repo(pool: Pool) -> tuple[str, Path | None]:
    rows = await pool.all(select(CodeRepo).columns(CodeRepo.repo_key, CodeRepo.root_path).limit(2))
    if len(rows) == 1:
        return str(rows[0][0]), await asyncio.to_thread(_existing_dir, Path(str(rows[0][1])))
    raise ValueError(
        "No repository context: pass --root /path/to/repo when starting the MCP server "
        "or pass project_path."
    )


async def _resolve_call_context(
    pool: Pool,
    *,
    repo_key: str,
    default_workspace: str,
    server_root: Path | None,
    args: Mapping[str, object],
) -> McpContext:
    proj_raw = opt_str_arg(args, "project_path")
    if proj_raw is not None:
        eff_root = await asyncio.to_thread(_existing_dir, Path(proj_raw))
        if eff_root is None:
            raise ValueError(f"project_path does not exist or is not a directory: {proj_raw!r}")
        eff_repo, eff_ws = await asyncio.to_thread(detect_workspace_context, eff_root)
    elif repo_key:
        eff_root = await resolve_repo_root(pool, repo_key=repo_key, explicit_root=server_root)
        eff_repo = repo_key
        eff_ws = default_workspace
    else:
        eff_repo, eff_root = await _fallback_single_repo(pool)
        eff_ws = default_workspace
    ws_override = opt_str_arg(args, "workspace")
    scope = WorkspaceScope(repo_key=eff_repo, workspace=ws_override or eff_ws)
    return McpContext(pool=pool, scope=scope, root=eff_root)


async def _handle_tool_call(
    req_id: object,
    msg: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
    default_workspace: str = BASE_WORKSPACE,
    root: Path | None = None,
    stat_cache: StatCache | None = None,
) -> dict[str, object]:
    params = msg.get("params")
    if not isinstance(params, Mapping):
        return _rpc_error(req_id, _INVALID_PARAMS, "Expected object 'params' for tools/call.")
    name = params.get("name")
    raw_args = params.get("arguments", {})
    if not isinstance(name, str) or not isinstance(raw_args, Mapping):
        return _rpc_error(req_id, _INVALID_PARAMS, "Expected string 'name' and object 'arguments'.")
    if pool is None:
        return _rpc_result(req_id, _tool_text("Database pool is not connected.", is_error=True))

    fresh: FreshnessResult | None = None
    t0 = time.monotonic()
    ctx = McpContext(
        pool=pool, scope=WorkspaceScope(repo_key=repo_key, workspace=default_workspace), root=root
    )
    try:
        ctx = await _resolve_call_context(
            pool,
            repo_key=repo_key,
            default_workspace=default_workspace,
            server_root=root,
            args=raw_args,
        )
        auto_sync = bool_arg(raw_args, "auto_sync", True)
        if auto_sync and ctx.root is not None and name in MCP_TOOL_NAMES:
            fresh = await ensure_fresh_sync(pool, ctx.root, scope=ctx.scope, stat_cache=stat_cache)
        t_q = time.monotonic()
        outcome = await execute_mcp_tool(ctx, name, raw_args)
        query_ms = int((time.monotonic() - t_q) * 1000)
    except (TypeError, ValueError, PostgresError) as exc:
        outcome = ToolOutcome(text=f"Tool error: {exc}", is_error=True)
        query_ms = int((time.monotonic() - t0) * 1000)

    await record_query_log(
        pool,
        QueryLogEntry(
            repo_key=ctx.scope.repo_key or "<unresolved>",
            workspace=ctx.scope.workspace,
            surface="mcp",
            tool_name=name,
            query_text=outcome.query_text,
            sync_ms=0 if fresh is None else fresh.sync_ms,
            query_ms=query_ms,
            files_synced=0 if fresh is None else fresh.files_changed,
            result_count=outcome.result_count,
            is_empty=outcome.is_empty,
            is_error=outcome.is_error,
        ),
    )
    body = (
        f"{format_freshness_header(fresh)}\n{outcome.text}"
        if fresh is not None and not outcome.is_error
        else outcome.text
    )
    return _rpc_result(req_id, _tool_text(body, is_error=outcome.is_error))


_SIMPLE_METHODS: dict[str, dict[str, object]] = {
    "initialize": {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "pgdorm-codegraph", "version": "2"},
        "instructions": MCP_INSTRUCTIONS,
    },
    "ping": {},
    "tools/list": {"tools": list(MCP_TOOLS)},
}


async def dispatch_mcp_message(
    msg: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
    default_workspace: str = BASE_WORKSPACE,
    root: Path | None = None,
    stat_cache: StatCache | None = None,
) -> dict[str, object] | None:
    """Handle one parsed JSON-RPC 2.0 request/notification; return None for notifications."""
    req_id = msg.get("id")
    method = msg.get("method")
    if not isinstance(method, str):
        return _rpc_error(req_id, _INVALID_REQUEST, "Missing or invalid 'method' field.")
    if method == "notifications/initialized":
        return None
    if method in _SIMPLE_METHODS:
        return _rpc_result(req_id, _SIMPLE_METHODS[method])
    if method == "tools/call":
        return await _handle_tool_call(
            req_id,
            msg,
            pool=pool,
            repo_key=repo_key,
            default_workspace=default_workspace,
            root=root,
            stat_cache=stat_cache,
        )
    return _rpc_error(req_id, _METHOD_NOT_FOUND, f"Unknown method: {method!r}")


async def serve_mcp(
    pool: Pool,
    *,
    repo_key: str,
    default_workspace: str = BASE_WORKSPACE,
    root: Path | None = None,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> int:
    """Run the stdio newline-delimited JSON-RPC 2.0 MCP loop until EOF."""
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
            resp: dict[str, object] | None = _rpc_error(None, _PARSE_ERROR, f"Parse error: {exc}")
        else:
            if not isinstance(parsed, Mapping):
                resp = _rpc_error(None, _INVALID_REQUEST, "JSON-RPC payload must be an object.")
            else:
                resp = await dispatch_mcp_message(
                    parsed,
                    pool=pool,
                    repo_key=repo_key,
                    default_workspace=default_workspace,
                    root=root,
                    stat_cache=cache,
                )
        if resp is not None:
            writer.write(json.dumps(resp, separators=(",", ":")) + "\n")
            writer.flush()
    return 0
