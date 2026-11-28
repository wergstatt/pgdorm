import json
from collections.abc import Sequence

from pgdorm.migrate._models import DriftReport
from pgdorm.migrate._ops import MigrationPlan
from pgdorm.migrate._schema import CliInvocationRecord, MigrationRecord
from pgdorm.model import JsonObject


def format_audit(entries: Sequence[CliInvocationRecord], *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            [
                {
                    "cli_invocation_id": e.cli_invocation_id,
                    "command": e.cli_command_id.name.lower(),
                    "outcome": e.cli_outcome_id.name.lower(),
                    "exit_code": e.exit_code,
                    "target_schema": e.target_schema,
                    "app_target": e.app_target,
                    "argv": e.argv_json,
                    "flags": e.flags_json,
                    "actor_host": e.actor_host,
                    "summary": e.summary_json,
                    "error_detail": e.error_detail,
                    "duration_ms": e.duration_ms,
                }
                for e in entries
            ],
            indent=2,
        )
    return "\n".join(
        f"#{e.cli_invocation_id:<4} {e.cli_command_id.name:<8} "
        f"{e.cli_outcome_id.name:<9} exit={e.exit_code} "
        f"({e.duration_ms}ms) {e.actor_host}"
        for e in entries
    )


def format_plan(plan: MigrationPlan, *, as_json: bool) -> str:
    if as_json:
        return json.dumps(
            {
                "version": plan.version,
                "name": plan.name,
                "checksum": plan.checksum,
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
        tx_tag = "tx" if s.transactional else "non-tx"
        lines.append(f"[{i}] ({tx_tag}, {s.lock_mode.label}) {s.description}")
        if s.sql:  # pragma: no branch - declarative plan_migration emits SQL steps
            lines.append(f"    {s.sql};")
    for h in plan.hazards:
        lines.append(f"HAZARD [{h.level.label.upper()}] {h.code}: {h.message}")
    return "\n".join(lines)


def format_drift(
    report: DriftReport,
    target_schema: str,
    summary: JsonObject,
    *,
    as_json: bool,
) -> str:
    if as_json:
        return json.dumps(summary, indent=2)
    if report.in_sync:
        return f"Schema {target_schema!r} is in sync with recorded snapshot."
    lines = [f"Drift detected in schema {target_schema!r}:"]
    for item in report.items:
        lines.append(f"  - {item.kind} ({item.table}): {item.detail}")
    for tname, iname in report.invalid_indexes:  # pragma: no cover - interrupted CONCURRENTLY
        lines.append(f"  - invalid_index ({tname}): {iname}")
    for tname, cname in report.unvalidated_constraints:
        lines.append(f"  - unvalidated_constraint ({tname}): {cname}")
    return "\n".join(lines)


def format_history(
    hist: Sequence[MigrationRecord],
    rows_payload: list[JsonObject],
    *,
    as_json: bool,
) -> str:
    if as_json:
        return json.dumps(rows_payload, indent=2)
    return "\n".join(
        f"{r.version}  {r.migration_mode_id.name:<9}  "
        f"{r.migration_status_id.name:<11}  {r.name} ({r.duration_ms}ms)"
        for r in hist
    )
