"""Typed `pgdorm` CoW overlay queries, impact analysis, and workspace sync helper."""

from pgdorm.codegraph._query._impact import HUB_FANIN_THRESHOLD, compute_impact, find_affected
from pgdorm.codegraph._query._inspect import (
    codegraph_status,
    explore_area,
    find_callees,
    find_callers,
    get_node,
    search_symbols,
)
from pgdorm.codegraph._query._spans import FileSpan, merge_file_specs, parse_file_spec
from pgdorm.codegraph._query._trace import TraceDirection, TraceResult, TraceStep, trace_path
from pgdorm.codegraph._query._types import (
    AffectedResult,
    GraphStatus,
    ImpactResult,
    NeighborGroup,
    NodeDetail,
    SymbolMatch,
    format_callsite_lines,
    group_neighbors,
    neighbor_label,
)
from pgdorm.codegraph._query._workspace import sync_workspace

__all__ = [
    "HUB_FANIN_THRESHOLD",
    "AffectedResult",
    "FileSpan",
    "GraphStatus",
    "ImpactResult",
    "NeighborGroup",
    "NodeDetail",
    "SymbolMatch",
    "TraceDirection",
    "TraceResult",
    "TraceStep",
    "codegraph_status",
    "compute_impact",
    "explore_area",
    "find_affected",
    "find_callees",
    "find_callers",
    "format_callsite_lines",
    "get_node",
    "group_neighbors",
    "merge_file_specs",
    "neighbor_label",
    "parse_file_spec",
    "search_symbols",
    "sync_workspace",
    "trace_path",
]
