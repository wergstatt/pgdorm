import json
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import DriftReport, MigrationStep, PythonAction
from pgdorm.migrate._exec import (
    AdoptResult,
    LegacyMigrationRecord,
    MigrationRecord,
    UpgradeDryRunPlan,
)
from pgdorm.migrate._plan import MigrationPlan, RebaseResult, SquashResult


def format_pg_error(exc: PostgresError) -> str:
    """Render a clean diagnostic for a PostgreSQL error during CLI DDL execution."""
    msg = exc.message or str(exc)
    lines = [
        f"PostgreSQL error [{exc.sqlstate}]: {msg}" if exc.sqlstate else f"PostgreSQL error: {msg}"
    ]
    if exc.detail:
        lines.append(f"  Detail: {exc.detail}")
    if exc.hint:
        lines.append(f"  Hint: {exc.hint}")
    return "\n".join(lines)


def format_plan(plan: MigrationPlan, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "version": plan.version,
                "title": plan.title,
                "slug": plan.slug,
                "checksum": str(plan.checksum),
                "steps": [
                    {
                        "description": s.description,
                        "sql": s.sql,
                        "lock_mode": s.lock_mode.label,
                        "transactional": s.transactional,
                        "separate_tx": s.separate_tx,
                    }
                    for s in plan.steps
                ],
                "hazards": [
                    {"level": h.level.label, "code": h.code, "message": h.message}
                    for h in plan.hazards
                ],
            },
            indent=2,
        )
    if plan.is_empty:
        return "Schema is up to date (0 steps)."
    lines: list[str] = []
    for i, s in enumerate(plan.steps, start=1):
        lines.append(
            f"[{i}] ({'tx' if s.transactional else 'non-tx'}, {s.lock_mode.label}) {s.description}"
        )
        if s.sql:  # pragma: no branch - declarative plan_migration emits SQL steps
            lines.append(f"    {s.sql};")
    lines.extend(f"HAZARD [{h.level.label.upper()}] {h.code}: {h.message}" for h in plan.hazards)
    return "\n".join(lines)


def format_drift(report: DriftReport, target_schema: str, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "has_baseline": report.has_baseline,
                "in_sync": report.in_sync,
                "items": [
                    {"kind": i.kind, "table": i.table, "detail": i.detail} for i in report.items
                ],
                "invalid_indexes": [list(x) for x in report.invalid_indexes],
                "unvalidated_constraints": [list(x) for x in report.unvalidated_constraints],
            },
            indent=2,
        )
    if not report.has_baseline:  # pragma: no cover - empty-ledger text branch
        return (
            f"No baseline recorded in schema {target_schema!r} "
            "(run 'pgdorm baseline' or 'pgdorm sync' to record a snapshot; "
            "use 'pgdorm plan' to compare against Python models)."
        )
    if report.in_sync:
        return f"Schema {target_schema!r} is in sync with recorded snapshot."
    lines = [
        f"Drift detected in schema {target_schema!r}:",
        *(f"  - {item.kind} ({item.table}): {item.detail}" for item in report.items),
        *(f"  - invalid_index ({t}): {n}" for t, n in report.invalid_indexes),
        *(f"  - unvalidated_constraint ({t}): {n}" for t, n in report.unvalidated_constraints),
    ]
    return "\n".join(lines)


def _format_step_sql(step: MigrationStep) -> str:
    if step.sql is not None:
        return f"{step.sql};"
    if isinstance(step.action, PythonAction):
        return f"-- RunPython: {step.action.name}"
    return f"-- {step.description}"  # pragma: no cover - exhaustive over Ddl/Query/PythonAction


def format_plan_sql(plan: MigrationPlan) -> str:
    return "\n".join(_format_step_sql(step) for step in plan.steps)


def _format_upgrade_dry_run_json(dry_run: UpgradeDryRunPlan) -> str:
    return json.dumps(
        {
            "schema": dry_run.schema,
            "dry_run": True,
            "migrations": [
                {
                    "version": item.migration.version,
                    "title": item.migration.title,
                    "slug": item.migration.slug,
                    "checksum": str(item.plan.checksum),
                    "groups": [
                        {
                            "transactional": grp.transactional,
                            "steps": [
                                {
                                    "description": s.description,
                                    "sql": s.sql,
                                    "op_kind": s.op_kind,
                                    "lock_mode": s.lock_mode.label,
                                    "hazard_level": s.hazard_level.label,
                                    "transactional": s.transactional,
                                    "separate_tx": s.separate_tx,
                                }
                                for s in grp.steps
                            ],
                        }
                        for grp in item.groups
                    ],
                    "hazards": [
                        {"level": h.level.label, "code": h.code, "message": h.message}
                        for h in item.plan.hazards
                    ],
                }
                for item in dry_run.migrations
            ],
        },
        indent=2,
    )


def _format_upgrade_dry_run_sql(dry_run: UpgradeDryRunPlan) -> str:
    lines: list[str] = []
    for item in dry_run.migrations:
        lines.append(f"-- Migration: {item.migration.slug} ({item.migration.title})")
        lines.extend(_format_step_sql(step) for step in item.plan.steps)
    return "\n".join(lines)


def format_upgrade_dry_run(dry_run: UpgradeDryRunPlan, *, as_json: bool, as_sql: bool) -> str:
    if as_json:
        return _format_upgrade_dry_run_json(dry_run)
    if as_sql:
        return _format_upgrade_dry_run_sql(dry_run)
    if dry_run.is_empty:
        return "No pending migrations (0 steps)."
    lines: list[str] = []
    for item in dry_run.migrations:
        lines.append(
            f"Migration {item.migration.slug} ({item.migration.title}) — "
            f"{len(item.plan.steps)} step(s), {len(item.groups)} group(s):"
        )
        step_num = 1
        for g_idx, grp in enumerate(item.groups, start=1):
            mode = "tx" if grp.transactional else "non-tx"
            lines.append(f"  Group {g_idx} ({mode}):")
            for step in grp.steps:
                lines.append(f"    [{step_num}] ({step.lock_mode.label}) {step.description}")
                lines.append(f"      {_format_step_sql(step)}")
                step_num += 1
        lines.extend(
            f"  HAZARD [{h.level.label.upper()}] {h.code}: {h.message}" for h in item.plan.hazards
        )
    return "\n".join(lines)


def format_rebase(res: RebaseResult, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "after_version": res.after_version,
                "rebased": [
                    {
                        "old_version": item.old_version,
                        "new_version": item.new_version,
                        "title": item.title,
                        "old_path": str(item.old_path),
                        "new_path": str(item.new_path),
                        "cleared_snapshot_hashes": item.cleared_snapshot_hashes,
                    }
                    for item in res.rebased
                ],
                "warnings": list(res.warnings),
            },
            indent=2,
        )
    if not res.rebased:
        return f"No migrations needed rebasing (after {res.after_version})."
    lines = [
        f"Rebased {item.old_version} -> {item.new_version} "
        f"({item.old_path.name} -> {item.new_path.name})"
        for item in res.rebased
    ]
    lines.extend(f"WARNING: {w}" for w in res.warnings)
    return "\n".join(lines)


def format_squash(res: SquashResult, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "through_version": res.through_version,
                "squashed_versions": list(res.squashed_versions),
                "output_path": str(res.output_path),
                "removed_paths": [str(p) for p in res.removed_paths],
                "used_model_diff": res.used_model_diff,
            },
            indent=2,
        )
    mode = "model-diff" if res.used_model_diff else "concatenated"
    return f"Squashed {len(res.squashed_versions)} migration(s) into {res.output_path} ({mode})."


def format_adopt(res: AdoptResult, *, rendered_path: Path | None, as_json: bool) -> str:
    reminder = (
        f"Keep {res.version_table!r} in ignore_tables (or [tool.pgdorm].ignore_tables) "
        f"until cutover finishes, or drop {res.version_table_schema}.{res.version_table}."
    )
    if as_json:
        return json.dumps(
            {
                "version": res.baseline.version,
                "title": res.baseline.title,
                "slug": res.baseline.slug,
                "source_tool": res.source_tool,
                "version_table": res.version_table,
                "version_table_schema": res.version_table_schema,
                "heads": list(res.heads),
                "imported_count": len(res.imported),
                "rendered_initial": str(rendered_path) if rendered_path is not None else None,
                "reminder": reminder,
            },
            indent=2,
        )
    heads_str = ", ".join(res.heads)
    lines = [
        f"Adopted {res.source_tool} schema {res.baseline.target_schema!r} at {res.baseline.slug} "
        f"({len(res.imported)} legacy revision(s) imported; heads: {heads_str})."
    ]
    if rendered_path is not None:
        lines.append(f"Wrote initial migration: {rendered_path}")
    lines.append(f"Note: {reminder}")
    return "\n".join(lines)


def _format_legacy_line(rec: LegacyMigrationRecord) -> str:
    title_part = f" ({rec.title})" if rec.title else ""
    parents_part = f" <- {', '.join(rec.parent_ids)}" if rec.parent_ids else ""
    return f"  adopted [{rec.source_tool}] {rec.legacy_id}{title_part}{parents_part}"


def format_history(
    hist: Sequence[MigrationRecord],
    *,
    as_json: bool,
    adopted: Sequence[LegacyMigrationRecord] = (),
) -> str:
    by_baseline: dict[int, list[LegacyMigrationRecord]] = defaultdict(list)
    for leg in adopted:
        by_baseline[leg.adopted_migration_record_id].append(leg)

    if as_json:
        payload: list[dict[str, object]] = []
        for r in hist:
            leg_rows = by_baseline.get(r.migration_record_id)
            extra: dict[str, object] = (
                {
                    "adopted": [
                        {
                            "source_tool": leg.source_tool,
                            "legacy_id": leg.legacy_id,
                            "app_label": leg.app_label,
                            "title": leg.title,
                            "parent_ids": list(leg.parent_ids),
                        }
                        for leg in leg_rows
                    ]
                }
                if leg_rows
                else {}
            )
            payload.append(
                {
                    "version": r.version,
                    "title": r.title,
                    "slug": r.slug,
                    "checksum": str(r.checksum),
                    "mode": r.migration_mode_type_id.name,
                    "status": r.migration_status_type_id.name,
                    "duration_ms": r.duration_ms,
                    **extra,
                }
            )
        return json.dumps(payload, indent=2)

    lines: list[str] = []
    for r in hist:
        lines.append(
            f"{r.version}  {r.migration_mode_type_id.name:<9}  "
            f"{r.migration_status_type_id.name:<11}  {str(r.checksum)[:8]}  "
            f"{r.title} ({r.duration_ms}ms)"
        )
        for leg in by_baseline.get(r.migration_record_id, ()):
            lines.append(_format_legacy_line(leg))
    return "\n".join(lines)
