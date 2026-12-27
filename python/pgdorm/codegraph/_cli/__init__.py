"""CodeGraph CLI and MCP server facade."""

from pgdorm.codegraph._cli._app import main, run_cli
from pgdorm.codegraph._cli._diff_parse import (
    DiffSpecResult,
    collect_diff_result,
    collect_diff_spans,
    parse_unified_diff_spans,
)
from pgdorm.codegraph._cli._mcp import (
    MCP_PROTOCOL_VERSION,
    MCP_TOOLS,
    dispatch_mcp_message,
    serve_mcp,
)

__all__ = [
    "MCP_PROTOCOL_VERSION",
    "MCP_TOOLS",
    "DiffSpecResult",
    "collect_diff_result",
    "collect_diff_spans",
    "dispatch_mcp_message",
    "main",
    "parse_unified_diff_spans",
    "run_cli",
    "serve_mcp",
]
