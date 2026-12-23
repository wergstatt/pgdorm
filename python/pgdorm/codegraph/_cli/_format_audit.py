"""Formatters for schema inspection, architectural audit, and telemetry ingestion."""

from pgdorm.codegraph._cli._format import Surface, truncate_output
from pgdorm.codegraph._query import AuditReport, SchemaInspectResult, TableSchemaInfo
from pgdorm.codegraph._sync import TelemetryStats

_CAP = 20


def format_telemetry_stats(stats: TelemetryStats, *, repo_key: str, workspace: str) -> str:
    """Render one-line summary of ingested SQL coverage shapes and churn hotspots."""
    return (
        f"Ingested telemetry for {repo_key} ({workspace}): "
        f"sql_shapes={stats.sql_shapes_upserted} sql_edges={stats.sql_edges_written} "
        f"hotspots={stats.hotspots_updated}"
    )


def _format_column_lines(info: TableSchemaInfo) -> list[str]:
    if not info.columns:
        return []
    lines = [f"columns ({len(info.columns)}):"]
    for col in info.columns:
        m = col.metadata
        flags = [
            f
            for f, on in (
                ("PK", m.is_pk),
                ("FK", m.is_fk),
                ("UNIQUE", m.is_unique),
                ("NULL", m.is_nullable),
            )
            if on
        ]
        flag_str = f" [{','.join(flags)}]" if flags else ""
        sql_t = f" ({m.sql_type})" if m.sql_type else ""
        comment_str = f" — {m.comment}" if m.comment else ""
        lines.append(f"  - {col.name}{sql_t}{flag_str}{comment_str}")
    return lines


def _format_table_relations(info: TableSchemaInfo) -> list[str]:
    lines: list[str] = []
    if info.outgoing_fks:
        fk_list = ", ".join(
            f"{fk.column_name}->{fk.target_table}" + (f" ({fk.detail})" if fk.detail else "")
            for fk in info.outgoing_fks
        )
        lines.append(f"fks_out: {fk_list}")
    if info.incoming_fks:
        in_list = ", ".join(f"{fk.source_table}.{fk.column_name}" for fk in info.incoming_fks)
        lines.append(f"fks_in: {in_list}")
    if info.readers:
        names = ", ".join(r.name for r in info.readers[:10])
        lines.append(f"readers ({len(info.readers)}): {names}")
    if info.writers:
        names = ", ".join(w.name for w in info.writers[:10])
        lines.append(f"writers ({len(info.writers)}): {names}")
    if info.escape_hatches:
        h_list = ", ".join(f"{h.target_key}({h.detail})" for h in info.escape_hatches)
        lines.append(f"escape_hatches: {h_list}")
    return lines


def _format_table_block(info: TableSchemaInfo) -> list[str]:
    tbl = info.table
    schema_tag = f" schema={tbl.metadata.schema_name}" if tbl.metadata.schema_name else ""
    ro_tag = " [read_only]" if tbl.metadata.is_read_only else ""
    lines = [
        f"## {tbl.qualified_name}{schema_tag}{ro_tag} — `{tbl.file_path}:{tbl.start_line}`",
    ]
    if tbl.metadata.comment:
        lines.append(f"comment: {tbl.metadata.comment}")
    lines.extend(_format_column_lines(info))
    if info.constraints:
        c_list = ", ".join(
            f"{c.name}({c.metadata.constraint_kind})" for c in info.constraints[:_CAP]
        )
        lines.append(f"constraints: {c_list}")
    lines.extend(_format_table_relations(info))
    return lines


def format_schema_inspect(
    result: SchemaInspectResult,
    *,
    target: str | None = None,
    surface: Surface = "cli",
) -> str:
    """Format `inspect_schema` output for CLI or MCP."""
    if not result.indexed:
        hint = "Run `pgdorm-codegraph sync`." if surface == "cli" else "Sync the repository first."
        return f"Repository {result.repo_key!r} ({result.workspace}) is not indexed yet. {hint}"
    if not result.tables:
        qual = f" matching {target!r}" if target else ""
        return f"No PG_TABLE models found{qual} in {result.repo_key} ({result.workspace})."
    lines = [
        f"# Schema {result.repo_key} ({result.workspace}): {len(result.tables)} table(s)",
    ]
    for info in result.tables[:_CAP]:
        lines.append("")
        lines.extend(_format_table_block(info))
    extra = len(result.tables) - _CAP
    if extra > 0:
        lines.append(f"\n... (+{extra} more tables)")
    return truncate_output("\n".join(lines))


def _append_audit_section(lines: list[str], title: str, entries: list[str]) -> None:
    if not entries:
        return
    lines.append("")
    lines.append(f"## {title} ({len(entries)})")
    lines.extend(entries[:_CAP])
    extra = len(entries) - _CAP
    if extra > 0:
        lines.append(f"- ... (+{extra} more)")


def format_audit_report(report: AuditReport, *, surface: Surface = "cli") -> str:
    """Format `audit_codegraph` output for CLI or MCP."""
    if not report.indexed:
        hint = "Run `pgdorm-codegraph sync`." if surface == "cli" else "Sync the repository first."
        return f"Repository {report.repo_key!r} ({report.workspace}) is not indexed yet. {hint}"
    lines = [
        f"# CodeGraph Audit: {report.repo_key} ({report.workspace})",
        (
            f"summary: untransacted_writes={len(report.untransacted_writes)} "
            f"escape_hatches={len(report.escape_hatches)} "
            f"unreferenced_columns={len(report.unreferenced_columns)} "
            f"uncovered_sql_shapes={len(report.uncovered_sql_shapes)} "
            f"duplicate_tables={len(report.duplicate_tables)} "
            f"live_models_in_migrations={len(report.live_models_in_migrations)} "
            f"hotspots={len(report.top_hotspots)}"
        ),
    ]
    _append_audit_section(
        lines,
        "Untransacted Table Writes",
        [
            f"- {f.source.qualified_name} `{f.source.file_path}:{f.line}` -> {f.target_table}"
            for f in report.untransacted_writes
        ],
    )
    _append_audit_section(
        lines,
        "Duplicate PG Tables",
        [
            f"- {d.schema_name}.{d.table_name}: "
            + ", ".join(f"{s.qualified_name} (`{s.file_path}:{s.start_line}`)" for s in d.symbols)
            for d in report.duplicate_tables
        ],
    )
    _append_audit_section(
        lines,
        "Live Models in Migrations",
        [
            f"- `{m.file_path}:{m.line}` [{m.kind}] {m.target}: {m.detail}"
            for m in report.live_models_in_migrations
        ],
    )
    _append_audit_section(
        lines,
        "Escape Hatches",
        [
            f"- {f.source_name} `{f.file_path}:{f.line}` [{f.hatch_target}]: {f.reason}"
            for f in report.escape_hatches
        ],
    )
    _append_audit_section(
        lines,
        "Unreferenced PG Columns",
        [
            f"- {c.qualified_name} `{c.file_path}:{c.start_line}`"
            for c in report.unreferenced_columns
        ],
    )
    _append_audit_section(
        lines,
        "Uncovered SQL Shapes",
        [
            f"- {s.name} `{s.file_path}:{s.start_line}` "
            f"({s.metadata.covered_branches}/{s.metadata.total_branches} branches, "
            f"missed={s.metadata.missed_branches})"
            for s in report.uncovered_sql_shapes
        ],
    )
    _append_audit_section(
        lines,
        "Top Complexity & Churn Hotspots",
        [
            f"- {s.qualified_name} `{s.file_path}:{s.start_line}` "
            f"hotspot={s.hotspot_score or 0} complexity={s.cognitive_complexity or 0}"
            for s in report.top_hotspots
        ],
    )
    return truncate_output("\n".join(lines))
