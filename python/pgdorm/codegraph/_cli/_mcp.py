"""MCP JSON-RPC 2.0 stdio server and tool manifest for `pgdorm-codegraph`."""

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from pgdorm.codegraph._cli._mcp_exec import execute_mcp_tool
from pgdorm.codegraph._query import StatCache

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
    pool: object,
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
            pool=pool,  # ty: ignore[invalid-argument-type]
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
    pool: object,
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
    pool: object,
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
