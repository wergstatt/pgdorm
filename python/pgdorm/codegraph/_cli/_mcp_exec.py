"""MCP tool argument validation and dispatch handlers for `pgdorm-codegraph`."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pgdorm.codegraph._cli._diff_parse import collect_diff_spans
from pgdorm.codegraph._cli._format import format_node_detail, format_symbol_list
from pgdorm.codegraph._cli._format_audit import format_audit_report, format_schema_inspect
from pgdorm.codegraph._cli._format_graph import format_affected, format_impact, format_trace
from pgdorm.codegraph._query import (
    CallerScope,
    PageSpec,
    TraceDirection,
    TraceOptions,
    audit_codegraph,
    compute_impact,
    explore_area,
    fetch_neighbor_sources,
    find_affected,
    find_callees,
    find_callers,
    get_node,
    inspect_schema,
    search_symbols,
    trace_path,
)
from pgdorm.codegraph._sync import WorkspaceScope
from pgdorm.runtime import Pool


@dataclass(frozen=True, kw_only=True, slots=True)
class ToolOutcome:
    """Structured tool response plus telemetry counters for `cg.query_log`."""

    text: str
    query_text: str = ""
    result_count: int = 0
    is_empty: bool = False
    is_error: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class McpContext:
    """Resolved pool, workspace scope, and checkout root for one MCP tool call."""

    pool: Pool
    scope: WorkspaceScope
    root: Path | None


def str_arg(args: Mapping[str, object], key: str, default: str | None = None) -> str:
    raw = args.get(key, default)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Expected non-empty string for argument {key!r}")
    return raw


def opt_str_arg(args: Mapping[str, object], key: str) -> str | None:
    raw = args.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise TypeError(f"Expected string for argument {key!r}")
    cleaned = raw.strip()
    return cleaned or None


def int_arg(args: Mapping[str, object], key: str, default: int) -> int:
    raw = args.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise TypeError(f"Expected integer for argument {key!r}")
    return raw


def bool_arg(args: Mapping[str, object], key: str, default: bool) -> bool:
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
    raw = str_arg(args, "direction", "both")
    if raw == "both":
        return "both"
    if raw == "forward":
        return "forward"
    if raw == "reverse":
        return "reverse"
    raise ValueError(f"Expected 'both', 'forward', or 'reverse' for 'direction', got {raw!r}")


def _caller_scope_arg(args: Mapping[str, object]) -> CallerScope:
    raw = str_arg(args, "scope", "all")
    if raw == "all":
        return "all"
    if raw == "code":
        return "code"
    if raw == "tests":
        return "tests"
    if raw == "docs":
        return "docs"
    raise ValueError(f"Expected 'all', 'code', 'tests', or 'docs' for 'scope', got {raw!r}")


async def _exec_affected_tool(ctx: McpContext, args: Mapping[str, object]) -> ToolOutcome:
    raw_files = args.get("files")
    explicit_files = _str_list_arg(args, "files") if raw_files is not None else []
    use_diff = bool_arg(args, "diff", not bool(explicit_files))
    rev = opt_str_arg(args, "rev")
    specs: list[str] = list(explicit_files)
    if use_diff:
        if ctx.root is None:
            raise ValueError(
                "Cannot run diff without an active checkout root; pass 'files' or 'project_path'."
            )
        diff_specs = await asyncio.to_thread(collect_diff_spans, ctx.root, rev=rev)
        specs.extend(diff_specs)
    depth = int_arg(args, "max_depth", 4)
    res_aff = await find_affected(
        ctx.pool,
        specs,
        repo_key=ctx.scope.repo_key,
        workspace=ctx.scope.workspace,
        max_depth=depth,
    )
    qtext = (
        ",".join(res_aff.changed_files) if res_aff.changed_files else ("--diff" if use_diff else "")
    )
    hits = len(res_aff.changed_symbols) + len(res_aff.unit_tests) + len(res_aff.integration_tests)
    return ToolOutcome(
        text=format_affected(res_aff),
        query_text=qtext,
        result_count=hits,
        is_empty=not bool(res_aff.changed_files),
    )


async def _exec_graph_tool(ctx: McpContext, name: str, args: Mapping[str, object]) -> ToolOutcome:
    if name == "pgdorm_cg_impact":
        sym = str_arg(args, "symbol")
        depth = int_arg(args, "max_depth", 4)
        res = await compute_impact(
            ctx.pool,
            sym,
            repo_key=ctx.scope.repo_key,
            workspace=ctx.scope.workspace,
            max_depth=depth,
        )
        return ToolOutcome(
            text=format_impact(res, symbol=sym, surface="mcp"),
            query_text=sym,
            result_count=len(res.impacted),
            is_empty=not bool(res.focal_symbols),
        )
    if name == "pgdorm_cg_affected":
        return await _exec_affected_tool(ctx, args)
    if name == "pgdorm_cg_trace":
        src = str_arg(args, "source")
        tgt = str_arg(args, "target")
        opts = TraceOptions(
            direction=_direction_arg(args),
            max_depth=int_arg(args, "max_depth", 6),
            include_tests=bool_arg(args, "include_tests", False),
        )
        tr = await trace_path(ctx.pool, src, tgt, scope=ctx.scope, options=opts)
        return ToolOutcome(
            text=format_trace(tr, source=src, target=tgt, surface="mcp"),
            query_text=f"{src}->{tgt}",
            result_count=len(tr.steps),
            is_empty=not tr.found,
        )
    if name == "pgdorm_cg_schema":
        tgt_val = opt_str_arg(args, "target")
        schema_res = await inspect_schema(
            ctx.pool, tgt_val, repo_key=ctx.scope.repo_key, workspace=ctx.scope.workspace
        )
        return ToolOutcome(
            text=format_schema_inspect(schema_res, target=tgt_val, surface="mcp"),
            query_text=tgt_val or "*",
            result_count=len(schema_res.tables),
            is_empty=not bool(schema_res.tables),
        )
    if name == "pgdorm_cg_audit":
        report = await audit_codegraph(
            ctx.pool, repo_key=ctx.scope.repo_key, workspace=ctx.scope.workspace
        )
        findings = (
            len(report.untransacted_writes)
            + len(report.escape_hatches)
            + len(report.unreferenced_columns)
            + len(report.duplicate_tables)
            + len(report.live_models_in_migrations)
        )
        return ToolOutcome(
            text=format_audit_report(report, surface="mcp"),
            query_text="audit",
            result_count=findings,
            is_empty=not report.indexed,
        )
    return ToolOutcome(text=f"Unknown tool: {name!r}", is_error=True)


async def _exec_neighbor_tool(
    ctx: McpContext, name: str, args: Mapping[str, object]
) -> ToolOutcome:
    sym = str_arg(args, "symbol")
    page = PageSpec(limit=int_arg(args, "limit", 50), offset=int_arg(args, "offset", 0))
    caller_scope = _caller_scope_arg(args)
    show_snippets = bool_arg(args, "show_snippets", False)
    if name == "pgdorm_cg_callers":
        items, total = await find_callers(
            ctx.pool,
            sym,
            repo_key=ctx.scope.repo_key,
            workspace=ctx.scope.workspace,
            page=page,
            caller_scope=caller_scope,
        )
        noun, label = "callers", "Callers"
    else:
        items, total = await find_callees(
            ctx.pool,
            sym,
            repo_key=ctx.scope.repo_key,
            workspace=ctx.scope.workspace,
            page=page,
            caller_scope=caller_scope,
        )
        noun, label = "callees", "Callees"
    sources = (
        await fetch_neighbor_sources(
            ctx.pool, scope=ctx.scope, file_paths=[s.file_path for s in items]
        )
        if show_snippets and items
        else None
    )
    scope_tag = f", scope={caller_scope}" if caller_scope != "all" else ""
    header = f"{label} of {sym} ({ctx.scope.workspace}{scope_tag})"
    return ToolOutcome(
        text=format_symbol_list(
            items, total, header=header, noun=noun, offset=page.offset, sources=sources
        ),
        query_text=sym,
        result_count=total,
        is_empty=total == 0,
    )


async def execute_mcp_tool(ctx: McpContext, name: str, args: Mapping[str, object]) -> ToolOutcome:
    """Dispatch a single validated MCP tool call."""
    if name == "pgdorm_cg_explore":
        q = str_arg(args, "query")
        limit = int_arg(args, "limit", 5)
        text = await explore_area(
            ctx.pool,
            q,
            scope=ctx.scope,
            limit=limit,
            surface="mcp",
            include_docs=bool_arg(args, "include_docs", False),
            include_tests=bool_arg(args, "include_tests", False),
        )
        is_empty = text.startswith(("No symbols matched ", "Repository "))
        return ToolOutcome(
            text=text, query_text=q, result_count=0 if is_empty else 1, is_empty=is_empty
        )
    if name == "pgdorm_cg_node":
        sym = str_arg(args, "symbol")
        inc = bool_arg(args, "include_code", True)
        detail = await get_node(
            ctx.pool,
            sym,
            repo_key=ctx.scope.repo_key,
            workspace=ctx.scope.workspace,
            include_code=inc,
        )
        return ToolOutcome(
            text=format_node_detail(detail, symbol=sym, repo_key=ctx.scope.repo_key, surface="mcp"),
            query_text=sym,
            result_count=0 if detail is None else 1,
            is_empty=detail is None,
        )
    if name == "pgdorm_cg_search":
        q = str_arg(args, "query")
        page = PageSpec(limit=int_arg(args, "limit", 20), offset=int_arg(args, "offset", 0))
        items, total = await search_symbols(
            ctx.pool, q, repo_key=ctx.scope.repo_key, workspace=ctx.scope.workspace, page=page
        )
        return ToolOutcome(
            text=format_symbol_list(
                items, total, header=f"Search {q!r} ({ctx.scope.workspace})", offset=page.offset
            ),
            query_text=q,
            result_count=total,
            is_empty=total == 0,
        )
    if name in ("pgdorm_cg_callers", "pgdorm_cg_callees"):
        return await _exec_neighbor_tool(ctx, name, args)
    return await _exec_graph_tool(ctx, name, args)
