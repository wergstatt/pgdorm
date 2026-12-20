"""Lean 10-tool stdio JSON-RPC 2.0 MCP server for `pgdorm.codegraph`."""

import json
import sys
from collections.abc import Mapping
from typing import TextIO

from pgdorm._pgdorm import PostgresError
from pgdorm.codegraph._cli._format import (
    format_affected,
    format_impact,
    format_node_detail,
    format_symbol_list,
    format_trace,
    truncate_output,
)
from pgdorm.codegraph._cli._format_audit import format_audit_report, format_schema_inspect
from pgdorm.codegraph._query import (
    PageSpec,
    TraceDirection,
    TraceOptions,
    audit_codegraph,
    compute_impact,
    explore_area,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    inspect_schema,
    search_symbols,
    trace_path,
)
from pgdorm.codegraph._sync import BASE_WORKSPACE, WorkspaceScope
from pgdorm.runtime import Pool

MCP_PROTOCOL_VERSION = "2024-11-05"
_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602

MCP_TOOLS: tuple[dict[str, object], ...] = (
    {
        "name": "pgdorm_cg_explore",
        "description": "Token-lean overview of symbols, snippets, and local neighborhood.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
    {
        "name": "pgdorm_cg_node",
        "description": "Inspect one symbol (outline for containers, snippet for callables/docs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "include_code": {"type": "boolean", "default": True},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_search",
        "description": "Search symbols by name, qualified name, or path.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
            },
            "required": ["query"],
        },
    },
    {
        "name": "pgdorm_cg_callers",
        "description": "Find direct callers/referencers of a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "limit": {"type": "integer", "default": 50},
                "offset": {"type": "integer", "default": 0},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_callees",
        "description": "Find direct callees/targets referenced by a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "limit": {"type": "integer", "default": 50},
                "offset": {"type": "integer", "default": 0},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_impact",
        "description": "Compute transitive Rust/FFI/Python/test/doc impact of a symbol.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "max_depth": {"type": "integer", "default": 4},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "pgdorm_cg_affected",
        "description": (
            "Map changed files or `file:start-end` spans to affected crates, FFI hops, "
            "tests, and docs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {"type": "array", "items": {"type": "string"}},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "max_depth": {"type": "integer", "default": 4},
            },
            "required": ["files"],
        },
    },
    {
        "name": "pgdorm_cg_trace",
        "description": "Find the shortest cross-layer dependency path between two symbols.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source": {"type": "string"},
                "target": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
                "direction": {
                    "type": "string",
                    "enum": ["both", "forward", "reverse"],
                    "default": "both",
                },
                "max_depth": {"type": "integer", "default": 6},
                "include_tests": {"type": "boolean", "default": False},
            },
            "required": ["source", "target"],
        },
    },
    {
        "name": "pgdorm_cg_schema",
        "description": "Inspect PG_TABLE models, columns, constraints, FKs, readers, and writers.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
            },
        },
    },
    {
        "name": "pgdorm_cg_audit",
        "description": (
            "Audit multi-write untransacted mutations, Rung-2 escape hatches, unreferenced PG "
            "columns, duplicate PG tables, live models in migrations, uncovered SQL shapes, and "
            "complexity/churn hotspots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "default": BASE_WORKSPACE},
            },
        },
    },
)


def _rpc_result(req_id: object, result: dict[str, object]) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: object, code: int, message: str) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_text(text: str, *, is_error: bool = False) -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": truncate_output(text)}],
        "isError": is_error,
    }


def _str_arg(args: Mapping[str, object], key: str, default: str | None = None) -> str:
    raw = args.get(key, default)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Expected non-empty string for argument {key!r}")
    return raw


def _int_arg(args: Mapping[str, object], key: str, default: int) -> int:
    raw = args.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"Expected integer for argument {key!r}")
    return raw


def _bool_arg(args: Mapping[str, object], key: str, default: bool) -> bool:
    raw = args.get(key, default)
    if not isinstance(raw, bool):
        raise TypeError(f"Expected boolean for argument {key!r}")
    return raw


def _str_list_arg(args: Mapping[str, object], key: str) -> list[str]:
    raw = args.get(key)
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise TypeError(f"Expected list of strings for argument {key!r}")
    return list(raw)


def _direction_arg(args: Mapping[str, object]) -> TraceDirection:
    raw = _str_arg(args, "direction", "both")
    if raw == "both":
        return "both"
    if raw == "forward":
        return "forward"
    if raw == "reverse":
        return "reverse"
    raise ValueError(f"Expected 'both', 'forward', or 'reverse' for 'direction', got {raw!r}")


async def _exec_graph_tool(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    name: str,
    args: Mapping[str, object],
) -> dict[str, object]:
    if name == "pgdorm_cg_impact":
        sym = _str_arg(args, "symbol")
        depth = _int_arg(args, "max_depth", 4)
        res = await compute_impact(
            pool, sym, repo_key=scope.repo_key, workspace=scope.workspace, max_depth=depth
        )
        return _tool_text(format_impact(res, symbol=sym, surface="mcp"))
    if name == "pgdorm_cg_affected":
        files = _str_list_arg(args, "files")
        depth = _int_arg(args, "max_depth", 4)
        res_aff = await find_affected(
            pool, files, repo_key=scope.repo_key, workspace=scope.workspace, max_depth=depth
        )
        return _tool_text(format_affected(res_aff))
    if name == "pgdorm_cg_trace":
        src = _str_arg(args, "source")
        tgt = _str_arg(args, "target")
        opts = TraceOptions(
            direction=_direction_arg(args),
            max_depth=_int_arg(args, "max_depth", 6),
            include_tests=_bool_arg(args, "include_tests", False),
        )
        tr = await trace_path(pool, src, tgt, scope=scope, options=opts)
        return _tool_text(format_trace(tr, source=src, target=tgt, surface="mcp"))
    if name == "pgdorm_cg_schema":
        raw_tgt = args.get("target")
        tgt_val = raw_tgt.strip() if isinstance(raw_tgt, str) and raw_tgt.strip() else None
        schema_res = await inspect_schema(
            pool, tgt_val, repo_key=scope.repo_key, workspace=scope.workspace
        )
        return _tool_text(format_schema_inspect(schema_res, target=tgt_val, surface="mcp"))
    if name == "pgdorm_cg_audit":
        report = await audit_codegraph(pool, repo_key=scope.repo_key, workspace=scope.workspace)
        return _tool_text(format_audit_report(report, surface="mcp"))
    return _tool_text(f"Unknown tool: {name!r}", is_error=True)


async def _exec_tool(
    pool: Pool,
    *,
    repo_key: str,
    name: str,
    args: Mapping[str, object],
) -> dict[str, object]:
    scope = WorkspaceScope(repo_key=repo_key, workspace=_str_arg(args, "workspace", BASE_WORKSPACE))
    if name == "pgdorm_cg_explore":
        q = _str_arg(args, "query")
        limit = _int_arg(args, "limit", 5)
        text = await explore_area(pool, q, scope=scope, limit=limit, surface="mcp")
        return _tool_text(text)
    if name == "pgdorm_cg_node":
        sym = _str_arg(args, "symbol")
        inc = _bool_arg(args, "include_code", True)
        detail = await get_node(
            pool, sym, repo_key=scope.repo_key, workspace=scope.workspace, include_code=inc
        )
        return _tool_text(format_node_detail(detail, symbol=sym, repo_key=repo_key, surface="mcp"))
    if name == "pgdorm_cg_search":
        q = _str_arg(args, "query")
        page = PageSpec(limit=_int_arg(args, "limit", 20), offset=_int_arg(args, "offset", 0))
        items, total = await search_symbols(
            pool, q, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        return _tool_text(
            format_symbol_list(
                items, total, header=f"Search {q!r} ({scope.workspace})", offset=page.offset
            )
        )
    if name in ("pgdorm_cg_callers", "pgdorm_cg_callees"):
        return await _exec_neighbor_tool(pool, scope=scope, name=name, args=args)
    return await _exec_graph_tool(pool, scope=scope, name=name, args=args)


async def _exec_neighbor_tool(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    name: str,
    args: Mapping[str, object],
) -> dict[str, object]:
    sym = _str_arg(args, "symbol")
    page = PageSpec(limit=_int_arg(args, "limit", 50), offset=_int_arg(args, "offset", 0))
    if name == "pgdorm_cg_callers":
        items, total = await find_callers(
            pool, sym, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        noun = "callers"
        label = "Callers"
    else:
        items, total = await find_callees(
            pool, sym, repo_key=scope.repo_key, workspace=scope.workspace, page=page
        )
        noun = "callees"
        label = "Callees"
    header = f"{label} of {sym} ({scope.workspace})"
    return _tool_text(
        format_symbol_list(items, total, header=header, noun=noun, offset=page.offset)
    )


async def _handle_tool_call(
    req_id: object,
    msg: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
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
    try:
        payload = await _exec_tool(pool, repo_key=repo_key, name=name, args=raw_args)
    except (TypeError, ValueError, PostgresError) as exc:
        payload = _tool_text(f"Tool error: {exc}", is_error=True)
    return _rpc_result(req_id, payload)


_SIMPLE_METHODS: dict[str, dict[str, object]] = {
    "initialize": {
        "protocolVersion": MCP_PROTOCOL_VERSION,
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "pgdorm-codegraph", "version": "1"},
    },
    "ping": {},
    "tools/list": {"tools": list(MCP_TOOLS)},
}


async def dispatch_mcp_message(
    msg: Mapping[str, object],
    *,
    pool: Pool | None,
    repo_key: str,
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
        return await _handle_tool_call(req_id, msg, pool=pool, repo_key=repo_key)
    return _rpc_error(req_id, _METHOD_NOT_FOUND, f"Unknown method: {method!r}")


async def serve_mcp(
    pool: Pool,
    *,
    repo_key: str,
    in_stream: TextIO | None = None,
    out_stream: TextIO | None = None,
) -> int:
    """Run the stdio newline-delimited JSON-RPC 2.0 MCP loop until EOF."""
    reader = in_stream if in_stream is not None else sys.stdin
    writer = out_stream if out_stream is not None else sys.stdout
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
                resp = await dispatch_mcp_message(parsed, pool=pool, repo_key=repo_key)
        if resp is not None:
            writer.write(json.dumps(resp, separators=(",", ":")) + "\n")
            writer.flush()
    return 0
