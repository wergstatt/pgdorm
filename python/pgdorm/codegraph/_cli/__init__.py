"""CLI and stdio JSON-RPC 2.0 MCP server for `pgdorm.codegraph`."""

from pgdorm.codegraph._cli._app import main, run_cli
from pgdorm.codegraph._cli._diff_parse import (
    DiffRunner,
    collect_diff_spans,
    detect_vcs_diff_command,
    parse_unified_diff_spans,
)
from pgdorm.codegraph._cli._format import (
    MAX_OUTPUT_LENGTH,
    Surface,
    format_node_detail,
    format_pagination_footer,
    format_status,
    format_symbol_list,
    format_sync_stats,
    truncate_output,
)
from pgdorm.codegraph._cli._format_graph import format_affected, format_impact, format_trace
from pgdorm.codegraph._cli._mcp import (
    MCP_INSTRUCTIONS,
    MCP_PROTOCOL_VERSION,
    MCP_TOOL_NAMES,
    MCP_TOOLS,
    dispatch_mcp_message,
    serve_mcp,
)

__all__ = [
    "MAX_OUTPUT_LENGTH",
    "MCP_INSTRUCTIONS",
    "MCP_PROTOCOL_VERSION",
    "MCP_TOOLS",
    "MCP_TOOL_NAMES",
    "DiffRunner",
    "Surface",
    "collect_diff_spans",
    "detect_vcs_diff_command",
    "dispatch_mcp_message",
    "format_affected",
    "format_impact",
    "format_node_detail",
    "format_pagination_footer",
    "format_status",
    "format_symbol_list",
    "format_sync_stats",
    "format_trace",
    "main",
    "parse_unified_diff_spans",
    "run_cli",
    "serve_mcp",
    "truncate_output",
]
