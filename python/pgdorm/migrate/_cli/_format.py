import json
from collections.abc import Sequence

from pgdorm.migrate._catalog import DriftReport
from pgdorm.migrate._exec import MigrationRecord, RollbackStepPlan
from pgdorm.migrate._plan import MigrationPlan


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


def format_history(hist: Sequence[MigrationRecord], *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            [
                {
                    "version": r.version,
                    "title": r.title,
                    "slug": r.slug,
                    "checksum": str(r.checksum),
                    "mode": r.migration_mode_type_id.name,
                    "status": r.migration_status_type_id.name,
                    "duration_ms": r.duration_ms,
                }
                for r in hist
            ],
            indent=2,
        )
    return "\n".join(
        f"{r.version}  {r.migration_mode_type_id.name:<9}  "
        f"{r.migration_status_type_id.name:<11}  {str(r.checksum)[:8]}  "
        f"{r.title} ({r.duration_ms}ms)"
        for r in hist
    )


def format_rollback_plan(items: Sequence[RollbackStepPlan], *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            [
                {
                    "version": item.record.version,
                    "title": item.record.title,
                    "slug": item.record.slug,
                    "checksum": str(item.plan.checksum),
                    "expected_after_hash": item.expected_after_hash,
                    "steps": [
                        {
                            "description": s.description,
                            "sql": s.sql,
                            "lock_mode": s.lock_mode.label,
                            "transactional": s.transactional,
                            "separate_tx": s.separate_tx,
                        }
                        for s in item.plan.steps
                    ],
                    "hazards": [
                        {"level": h.level.label, "code": h.code, "message": h.message}
                        for h in item.plan.hazards
                    ],
                }
                for item in items
            ],
            indent=2,
        )
    if not items:
        return "Nothing to roll back."
    blocks = [
        f"Rollback {item.record.slug} ({item.record.title}):\n"
        f"{format_plan(item.plan, as_json=False)}"
        for item in items
    ]
    return "\n\n".join(blocks)
