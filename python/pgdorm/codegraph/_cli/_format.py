"""Core CLI/MCP text formatters for status, sync stats, symbol lists, and node details."""

from collections.abc import Mapping, Sequence

from pgdorm.codegraph._query import (
    AffectedResult,
    AuditReport,
    GraphStatus,
    GroupedNeighbor,
    ImpactResult,
    NodeDetail,
    SchemaInspectResult,
    SymbolMatch,
    TableSchemaInfo,
    TraceResult,
    extract_callsite_snippet,
    format_callsite_lines,
    format_health_badges,
    group_neighbors,
    partition_neighbors,
)
from pgdorm.codegraph._sync import SyncStats, TelemetryStats

_MAX_ITEMS = 20


def format_telemetry_stats(stats: TelemetryStats, *, repo_key: str, workspace: str) -> str:
    return (
        f"Ingested telemetry for {repo_key}/{workspace}: "
        f"sql_shapes={stats.sql_shapes_upserted} "
        f"sql_edges={stats.sql_edges_written} "
        f"hotspots={stats.hotspots_updated}"
    )


def _format_column_line(col: SymbolMatch) -> str:
    col_flags = [
        lbl
        for flag, lbl in (
            (col.metadata.is_pk, "PK"),
            (col.metadata.is_fk, "FK"),
            (col.metadata.is_unique, "UNIQUE"),
            (col.metadata.is_nullable, "NULL"),
        )
        if flag
    ]
    flag_s = f" [{','.join(col_flags)}]" if col_flags else ""
    type_s = f" ({col.metadata.sql_type})" if col.metadata.sql_type else ""
    doc_s = f" — {col.metadata.comment}" if col.metadata.comment else ""
    return f"- {col.name}{type_s}{flag_s}{doc_s}"


def _format_table_relations(info: TableSchemaInfo, lines: list[str]) -> None:
    if info.constraints:
        c_list = ", ".join(f"{c.name} ({c.metadata.constraint_kind})" for c in info.constraints)
        lines.append(f"constraints: {c_list}")
    if info.outgoing_fks:
        out_s = ", ".join(
            f"{fk.column_name}->{fk.target_table}" + (f" ({fk.detail})" if fk.detail else "")
            for fk in info.outgoing_fks
        )
        lines.append(f"fks_out: {out_s}")
    if info.incoming_fks:
        lines.append(
            "fks_in: "
            + ", ".join(f"{fk.source_table}.{fk.column_name}" for fk in info.incoming_fks)
        )
    if info.readers:
        names = ", ".join(r.name for r in info.readers[:10])
        lines.append(f"readers ({len(info.readers)}): {names}")
    if info.writers:
        names = ", ".join(w.name for w in info.writers[:10])
        lines.append(f"writers ({len(info.writers)}): {names}")
    if info.escape_hatches:
        hatches = ", ".join(f"{h.target_key}({h.detail})" for h in info.escape_hatches[:10])
        lines.append(f"escape_hatches: {hatches}")


def _format_table_block(info: TableSchemaInfo) -> list[str]:
    tbl = info.table
    schema = tbl.metadata.schema_name or "public"
    flags = " [read_only]" if tbl.metadata.is_read_only else ""
    lines: list[str] = [f"## {schema}.{tbl.name}{flags} (`{tbl.file_path}:{tbl.start_line}`)"]
    if tbl.metadata.comment:
        lines.append(f"comment: {tbl.metadata.comment}")
    if info.columns:
        lines.append(f"columns ({len(info.columns)}):")
        lines.extend(_format_column_line(col) for col in info.columns)
    _format_table_relations(info, lines)
    return lines


def format_schema_inspect(
    res: SchemaInspectResult,
    *,
    target: str | None = None,
    surface: str = "cli",
) -> str:
    if not res.indexed:
        if surface == "mcp":
            return f"Sync the repository before inspecting schema for '{res.repo_key}'."
        return (
            f"CodeGraph for repo '{res.repo_key}' is not indexed yet. Run `pgdorm-codegraph sync`."
        )
    if not res.tables:
        if target:
            return f"No PG tables found matching '{target}' in {res.repo_key}/{res.workspace}."
        return f"No PG tables found in {res.repo_key}/{res.workspace}."
    lines: list[str] = [f"# Schema ({res.repo_key}/{res.workspace}, {len(res.tables)} table(s))"]
    for info in res.tables[:_MAX_ITEMS]:
        lines.append("")
        lines.extend(_format_table_block(info))
    if len(res.tables) > _MAX_ITEMS:
        lines.append(f"\n(+{len(res.tables) - _MAX_ITEMS} more tables)")
    return "\n".join(lines)


def _append_capped_section(lines: list[str], title: str, entries: Sequence[str]) -> None:
    if not entries:
        return
    lines.append(f"\n## {title} ({len(entries)})")
    lines.extend(entries[:_MAX_ITEMS])
    if len(entries) > _MAX_ITEMS:
        lines.append(f"(+{len(entries) - _MAX_ITEMS} more)")


def format_audit_report(report: AuditReport, *, surface: str = "cli") -> str:
    if not report.indexed:
        if surface == "mcp":
            return f"Sync the repository before running audit for '{report.repo_key}'."
        return (
            f"CodeGraph for repo '{report.repo_key}' is not indexed yet. "
            "Run `pgdorm-codegraph sync`."
        )
    lines: list[str] = [
        f"# CodeGraph Architectural Audit ({report.repo_key}/{report.workspace})",
        (
            f"untransacted_writes={len(report.untransacted_writes)} "
            f"escape_hatches={len(report.escape_hatches)} "
            f"unreferenced_columns={len(report.unreferenced_columns)} "
            f"uncovered_sql_shapes={len(report.uncovered_sql_shapes)} "
            f"hotspots={len(report.top_hotspots)} "
            f"duplicate_tables={len(report.duplicate_tables)} "
            f"live_models_in_migrations={len(report.live_models_in_migrations)}"
        ),
    ]
    _append_capped_section(
        lines,
        "Untransacted Table Writes",
        [
            f"- {w.source.qualified_name} (`{w.source.file_path}:{w.line}`) -> {w.target_table}"
            for w in report.untransacted_writes
        ],
    )
    _append_capped_section(
        lines,
        "Escape Hatches",
        [
            f"- {h.source_name} (`{h.file_path}:{h.line}`): {h.hatch_target} ({h.reason})"
            for h in report.escape_hatches
        ],
    )
    _append_capped_section(
        lines,
        "Unreferenced Columns",
        [
            f"- {c.qualified_name} (`{c.file_path}:{c.start_line}`)"
            for c in report.unreferenced_columns
        ],
    )
    _append_capped_section(
        lines,
        "Uncovered SQL Shapes",
        [f"- {s.name}: {s.signature}" for s in report.uncovered_sql_shapes],
    )
    _append_capped_section(
        lines,
        "Top Complexity & Churn Hotspots",
        [
            f"- {s.qualified_name} (`{s.file_path}:{s.start_line}`) "
            f"complexity={s.cognitive_complexity} hotspot={s.hotspot_score}"
            for s in report.top_hotspots
        ],
    )
    _append_capped_section(
        lines,
        "Duplicate PG Tables",
        [
            f"- {d.schema_name}.{d.table_name}: "
            + ", ".join(f"{s.file_path}:{s.start_line}" for s in d.symbols)
            for d in report.duplicate_tables
        ],
    )
    _append_capped_section(
        lines,
        "Live Models in Migrations",
        [
            f"- {m.file_path}:{m.line} [{m.kind}] {m.target}"
            for m in report.live_models_in_migrations
        ],
    )
    return "\n".join(lines)


_MAX_PY_FILES = 20

_MAX_DOCS = 15


def _append_capped_paths(
    lines: list[str],
    heading: str,
    paths: Sequence[str],
    *,
    cap: int,
) -> None:
    if not paths:
        return
    lines.append(f"\n## {heading} ({len(paths)})")
    for p in paths[:cap]:
        lines.append(f"- {p}")
    extra = len(paths) - cap
    if extra > 0:
        lines.append(f"... (+{extra} more)")


def _append_capped_docs(
    lines: list[str],
    docs: Sequence[SymbolMatch],
    *,
    cap: int = _MAX_DOCS,
) -> None:
    if not docs:
        return
    lines.append(f"\n## Affected Docs ({len(docs)})")
    for d in docs[:cap]:
        lines.append(f"- {d.file_path}: {d.name} (L{d.start_line})")
    extra = len(docs) - cap
    if extra > 0:
        lines.append(f"... (+{extra} more)")


def _summary_line(
    *,
    unit: int,
    integration: int,
    docs_tests: int,
    docs: int,
    py: int,
    hub_damped: Sequence[str] = (),
) -> str:
    base = (
        f"summary: unit={unit} integration={integration} "
        f"docs_tests={docs_tests} docs={docs} py={py}"
    )
    if hub_damped:
        return f"{base} hub_damped={','.join(hub_damped)}"
    return base


def format_impact(
    res: ImpactResult,
    *,
    symbol: str,
    surface: str = "cli",
) -> str:
    if not res.focal_symbols:
        hint = (
            "Use `pgdorm_cg_search` to find matching symbols."
            if surface == "mcp"
            else "Run `pgdorm-codegraph query <pattern>` to find matching symbols."
        )
        return f"Symbol {symbol!r} not found. {hint}"

    lines: list[str] = [
        f"# Impact of {symbol} (max_depth={res.max_depth})",
        _summary_line(
            unit=len(res.unit_tests),
            integration=len(res.integration_tests),
            docs_tests=len(res.docs_tests),
            docs=len(res.affected_docs),
            py=len(res.python_files),
            hub_damped=res.hub_damped,
        ),
    ]
    _append_capped_paths(lines, "Unit Tests", res.unit_tests, cap=25)
    _append_capped_paths(lines, "Integration Tests", res.integration_tests, cap=25)
    _append_capped_paths(lines, "Docs Tests", res.docs_tests, cap=25)
    _append_capped_docs(lines, res.affected_docs)
    _append_capped_paths(lines, "Python Files", res.python_files, cap=_MAX_PY_FILES)
    return "\n".join(lines)


def format_affected(res: AffectedResult) -> str:
    changed_s = ", ".join(res.changed_files) if res.changed_files else "(none)"
    lines: list[str] = []
    if res.diff_range:
        lines.append(f"[diff: {res.diff_range}]")
    lines.extend(
        [
            f"# Affected Scope (max_depth={res.max_depth})",
            f"changed: {changed_s}",
            _summary_line(
                unit=len(res.unit_tests),
                integration=len(res.integration_tests),
                docs_tests=len(res.docs_tests),
                docs=len(res.affected_docs),
                py=len(res.python_files),
                hub_damped=res.hub_damped,
            ),
        ]
    )
    if res.changed_symbols:
        lines.append(f"\n## Changed Symbols ({len(res.changed_symbols)})")
        for s in res.changed_symbols[:25]:
            lines.append(f"- {s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}`")
    if res.unreferenced_changed:
        lines.append(
            f"\n## Unreferenced Symbols (potential dead code) ({len(res.unreferenced_changed)})"
        )
        for s in res.unreferenced_changed[:20]:
            lines.append(f"- {s.qualified_name} ({s.kind}) `{s.file_path}:{s.start_line}`")
    _append_capped_paths(lines, "Unit Tests", res.unit_tests, cap=25)
    _append_capped_paths(lines, "Integration Tests", res.integration_tests, cap=25)
    _append_capped_paths(lines, "Docs Tests", res.docs_tests, cap=25)
    _append_capped_docs(lines, res.affected_docs)
    _append_capped_paths(lines, "Python Files", res.python_files, cap=_MAX_PY_FILES)
    if res.suggested_commands:
        lines.append("\n## Suggested Inner-Loop Commands")
        for cmd in res.suggested_commands:
            lines.append(f"- `{cmd}`")
    return "\n".join(lines)


def format_trace(
    res: TraceResult,
    *,
    source: str,
    target: str,
    surface: str = "cli",
) -> str:
    hint = (
        "Use `pgdorm_cg_search` to locate exact symbols."
        if surface == "mcp"
        else "Run `pgdorm-codegraph query <pattern>` to locate exact symbols."
    )
    if res.source is None and res.target is None:
        return f"Neither {source!r} nor {target!r} was found. {hint}"
    if res.source is None:
        return f"Source symbol {source!r} not found. {hint}"
    if res.target is None:
        return f"Target symbol {target!r} not found. {hint}"
    if not res.found or not res.steps:
        return (
            f"No path found from `{res.source.qualified_name}` to `{res.target.qualified_name}` "
            f"within max_depth={res.max_depth}."
        )
    hops = max(0, len(res.steps) - 1)
    lines: list[str] = [
        f"# Trace: {res.source.qualified_name} -> {res.target.qualified_name} "
        f"({hops} hop(s), max_depth={res.max_depth})"
    ]
    for step in res.steps:
        sym = step.symbol
        if step.edge_kind:
            edge_lbl = f"{step.edge_kind} @L{step.line}" if step.line > 0 else step.edge_kind
            lines.append(
                f"  --[{edge_lbl}]--> {sym.qualified_name} (`{sym.file_path}:{sym.start_line}`)"
            )
        else:
            lines.append(f"  {sym.qualified_name} (`{sym.file_path}:{sym.start_line}`)")
    return "\n".join(lines)


def truncate_output(text: str, *, max_length: int = 12000) -> str:
    if len(text) <= max_length:
        return text
    cut = text.rfind("\n", 0, max_length)
    prefix = text[:cut] if cut > 0 else text[:max_length]
    return f"{prefix}\n\n... (output truncated)"


def format_pagination_footer(
    shown: int,
    total: int,
    noun: str,
    *,
    offset: int = 0,
) -> str:
    if offset == 0 and shown >= total:
        return ""
    if offset == 0:
        return f"Showing {shown} of {total} {noun}; pass limit/offset to paginate."
    if shown == 0:
        pos = min(offset, total)
        return f"Showing {pos}-{pos} of {total} {noun}; pass limit/offset to paginate."
    return (
        f"Showing {offset + 1}-{offset + shown} of {total} {noun}; pass limit/offset to paginate."
    )


def format_sync_stats(stats: SyncStats, *, repo_key: str) -> str:
    mode = "base" if stats.is_base else "overlay"
    return (
        f"Synced {repo_key} ({stats.workspace}, {mode}): "
        f"upserted={stats.files_upserted} tombstoned={stats.files_tombstoned} "
        f"deleted={stats.files_deleted} unchanged={stats.files_unchanged} "
        f"symbols={stats.symbols_written} edges={stats.edges_written}"
    )


def format_status(st: GraphStatus, *, surface: str = "cli") -> str:
    if not st.indexed:
        hint = (
            "Sync the repo first, then retry with pgdorm_cg_search."
            if surface == "mcp"
            else "Run `pgdorm-codegraph sync` to index this repository."
        )
        return f"CodeGraph for repo '{st.repo_key}' is not indexed yet. {hint}"
    if st.is_base:
        ws_label = f"{st.workspace} (base)"
    elif st.fallback_to_base:
        ws_label = f"{st.workspace} (uninitialized overlay; reading base 'main')"
    else:
        ws_label = f"{st.workspace} (overlay)"
    lines = [
        f"repo: {st.repo_key}",
        f"root: {st.root_path}",
        f"workspace: {ws_label}",
        f"files: {st.file_count} | nodes: {st.node_count} | edges: {st.edge_count}",
    ]
    if not st.is_base:
        lines.append(f"overlay_files: {st.overlay_file_count} | tombstones: {st.tombstone_count}")
    return "\n".join(lines)


def _format_callee_line(g: GroupedNeighbor) -> str:
    sym = g.symbol
    ek = f" [{','.join(g.edge_kinds)}]" if g.edge_kinds else ""
    line_s = format_callsite_lines(g.lines)
    called = f" (called {line_s})" if line_s else ""
    return f"- {sym.name}{ek} -> {sym.file_path}:{sym.start_line}-{sym.end_line}{called}"


def _format_caller_entry(g: GroupedNeighbor) -> str:
    sym = g.symbol
    parts = ["<module>" if sym.kind == "FILE" else sym.name]
    if line_s := format_callsite_lines(g.lines):
        parts.append(line_s)
    if g.edge_kinds:
        parts.append(f"[{','.join(g.edge_kinds)}]")
    return " ".join(parts)


def _append_caller_lines(
    lines: list[str],
    grouped: Sequence[GroupedNeighbor],
    sources: Mapping[str, str] | None,
) -> None:
    if sources is not None:
        for g in grouped:
            lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")
            src = sources.get(g.symbol.file_path, "")
            if src and g.lines and (snip := extract_callsite_snippet(src, g.lines[0])):
                lines.append(snip)
        return
    by_file: dict[str, list[GroupedNeighbor]] = {}
    for g in grouped:
        by_file.setdefault(g.symbol.file_path, []).append(g)
    for fp, entries in by_file.items():
        lines.append(f"- {fp}: {', '.join(_format_caller_entry(g) for g in entries)}")


def _append_callee_lines(
    lines: list[str],
    grouped: Sequence[GroupedNeighbor],
    sources: Mapping[str, str] | None,
) -> None:
    emitted_snips: set[tuple[str, int]] = set()
    for g in grouped:
        lines.append(_format_callee_line(g))
        if sources is None:
            continue
        src = sources.get(g.symbol.file_path, "")
        key = (g.symbol.file_path, g.symbol.start_line)
        if (
            src
            and key not in emitted_snips
            and (snip := extract_callsite_snippet(src, g.symbol.start_line))
        ):
            emitted_snips.add(key)
            lines.append(snip)


def _append_match_lines(lines: list[str], items: Sequence[SymbolMatch]) -> int:
    name_counts: dict[str, int] = {}
    for item in items:
        name_counts[item.name] = name_counts.get(item.name, 0) + 1
    if any(c > 1 for c in name_counts.values()):
        grouped = group_neighbors(items)
        for g in grouped:
            lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")
        return len(grouped)
    for item in items:
        ek = f" [{item.edge_kind}]" if item.edge_kind else ""
        ln = item.line or item.start_line
        lines.append(f"- {item.qualified_name} ({item.kind}){ek} `{item.file_path}:{ln}`")
    return len(items)


def format_symbol_list(
    items: Sequence[SymbolMatch],
    total: int,
    *,
    header: str,
    noun: str = "matches",
    offset: int = 0,
    sources: Mapping[str, str] | None = None,
) -> str:
    if not items:
        return f"{header}\n(no matches found)"
    lines: list[str] = [header]
    if noun == "callees":
        grouped = group_neighbors(items)
        _append_callee_lines(lines, grouped, sources)
        shown = len(grouped)
    elif noun == "callers":
        grouped = group_neighbors(items)
        _append_caller_lines(lines, grouped, sources)
        shown = len(grouped)
    else:
        shown = _append_match_lines(lines, items)
    if footer := format_pagination_footer(shown, total, noun, offset=offset):
        lines.append(footer)
    return "\n".join(lines)


def _format_file_outline(detail: NodeDetail, lines: list[str]) -> None:
    lines.append(f"\n## Outline ({len(detail.members)})")
    for m in detail.members:
        badges: list[str] = []
        if m.cognitive_complexity is not None:
            badges.append(f"c={m.cognitive_complexity}")
        if (cnt := detail.member_caller_counts.get(m.symbol_key, 0)) > 0:
            badges.append(f"callers={cnt}")
        badge_s = f" [{' '.join(badges)}]" if badges else ""
        sig_s = f" — `{m.signature}`" if (m.signature and m.kind != "DOC_SECTION") else ""
        lines.append(f"- L{m.start_line}-{m.end_line} {m.name} ({m.kind}){badge_s}{sig_s}")


def _append_node_extras(detail: NodeDetail, lines: list[str]) -> None:
    if detail.sql_shapes:
        lines.append(f"\n## SQL Shapes ({len(detail.sql_shapes)})")
        for shape in detail.sql_shapes[:20]:
            lines.append(f"- {shape.name} ({shape.signature}, execs={shape.metadata.executions})")
    if detail.escape_hatches:
        lines.append(f"\n## Escape Hatches ({len(detail.escape_hatches)})")
        for hatch in detail.escape_hatches[:20]:
            reason = f" — {hatch.detail}" if hatch.detail else ""
            lines.append(f"- {hatch.target_key} @L{hatch.line}{reason}")


def _append_caller_bucket(lines: list[str], heading: str, bucket: Sequence[SymbolMatch]) -> None:
    if not bucket:
        return
    grouped = group_neighbors(bucket)
    lines.append(f"\n## {heading} ({len(grouped)})")
    for g in grouped[:20]:
        lines.append(f"- {g.symbol.file_path}: {_format_caller_entry(g)}")


def _append_node_neighbors(detail: NodeDetail, lines: list[str]) -> None:
    if detail.callers:
        code_c, test_c, doc_c = partition_neighbors(detail.callers)
        _append_caller_bucket(lines, "Code Callers", code_c)
        _append_caller_bucket(lines, "Test Callers", test_c)
        _append_caller_bucket(lines, "Doc References", doc_c)
    if detail.callees:
        grouped_ce = group_neighbors(detail.callees)
        lines.append(f"\n## Callees ({len(grouped_ce)})")
        for g in grouped_ce[:20]:
            lines.append(_format_callee_line(g))


def format_node_detail(
    detail: NodeDetail | None,
    *,
    symbol: str,
    repo_key: str,
    surface: str = "cli",
) -> str:
    if detail is None:
        hint = (
            "Use `pgdorm_cg_search` to discover exact symbol names."
            if surface == "mcp"
            else "Run `pgdorm-codegraph query <pattern>` to discover exact symbol names."
        )
        return f"Symbol {symbol!r} not found in repo '{repo_key}'. {hint}"
    sym = detail.symbol
    lines: list[str] = [
        f"# {sym.qualified_name} ({sym.kind})",
        f"location: `{sym.file_path}:{sym.start_line}-{sym.end_line}`",
    ]
    if sym.signature:
        lines.append(f"sig: `{sym.signature}`")
    if health := format_health_badges(
        sym, sql_shapes=detail.sql_shapes, escape_hatches=detail.escape_hatches
    ):
        lines.append(f"health: {health}")
    if detail.also_matched:
        alts = ", ".join(
            f"`{m.qualified_name}` ({m.file_path}:{m.start_line})" for m in detail.also_matched[:5]
        )
        lines.append(f"also matched: {alts}")
    if detail.snippet:
        lines.append(f"\n```\n{detail.snippet}\n```")
    if sym.kind == "FILE" and detail.members:
        _format_file_outline(detail, lines)
    elif detail.members:
        lines.append(f"\n## Members ({len(detail.members)})")
        for m in detail.members[:40]:
            sig_s = f": `{m.signature}`" if m.signature else ""
            lines.append(f"- {m.name} ({m.kind}) L{m.start_line}{sig_s}")
    _append_node_extras(detail, lines)
    _append_node_neighbors(detail, lines)
    return "\n".join(lines)
