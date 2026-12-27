"""CLI/MCP formatters for ORM schema inspection, architectural audit, and telemetry."""

from collections.abc import Sequence

from pgdorm.codegraph._query import (
    AuditReport,
    SchemaInspectResult,
    SymbolMatch,
    TableSchemaInfo,
)
from pgdorm.codegraph._sync import TelemetryStats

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
