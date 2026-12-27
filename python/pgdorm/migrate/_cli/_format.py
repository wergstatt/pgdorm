"""Text and JSON formatters for CLI plan, drift, history, and doctor outputs."""

import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.migrate._catalog import DriftReport, MigrationPlan
from pgdorm.migrate._exec import LegacyMigrationRecord, MigrationRecord
from pgdorm.runtime import PostgresError


def emit(text: str, *, end: str = "\n") -> None:
    """Write CLI output text to stdout without triggering print lint rules."""
    sys.stdout.write(f"{text}{end}")


def format_pg_error(exc: Exception) -> str:
    """Format a `PostgresError` into a human-readable CLI diagnostic message."""
    if not isinstance(exc, PostgresError):
        return f"PostgreSQL error: {exc}"
    msg = exc.message or str(exc)
    header = (
        f"PostgreSQL error [{exc.sqlstate}]: {msg}" if exc.sqlstate else f"PostgreSQL error: {msg}"
    )
    lines = [header]
    if exc.detail:
        lines.append(f"Detail: {exc.detail}")
    if exc.hint:
        lines.append(f"Hint: {exc.hint}")
    return "\n".join(lines)


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCheckItem:
    """Single formatted diagnostic check row for `pgdorm doctor` output."""

    name: str
    status: str
    detail: str


def format_plan(plan: MigrationPlan, *, as_json: bool = False) -> str:
    """Format a compiled `MigrationPlan` as human-readable text or JSON."""
    if as_json:
        return json.dumps(
            {
                "version": plan.version,
                "title": plan.title,
                "schema": plan.schema,
                "slug": plan.slug,
                "checksum": str(plan.checksum),
                "is_empty": plan.is_empty,
                "hazards": [
                    {
                        "level": h.level.label,
                        "code": h.code,
                        "message": h.message,
                        "table": h.table,
                        "column": h.column,
                    }
                    for h in plan.hazards
                ],
                "steps": [
                    {
                        "op_kind": s.op_kind,
                        "description": s.description,
                        "sql": s.sql,
                        "lock_mode": s.lock_mode.name,
                        "hazard_level": s.hazard_level.label,
                        "transactional": s.transactional,
                    }
                    for s in plan.steps
                ],
            },
            indent=2,
        )
    if plan.is_empty:
        return f"Schema '{plan.schema}' is up to date (0 steps)."
    lines: list[str] = [f"Migration plan '{plan.slug}' ({len(plan.steps)} step(s)):"]
    for h in plan.hazards:
        lines.append(f"  HAZARD [{h.level.label}] {h.code}: {h.message}")
    for i, s in enumerate(plan.steps, start=1):
        tx_tag = "tx" if s.transactional else "non-tx"
        lines.append(f"  [{i}] ({tx_tag}, {s.lock_mode.label}) {s.description}")
        if s.sql:
            lines.append(f"      {s.sql}")
    return "\n".join(lines)


def format_drift(report: DriftReport, *, as_json: bool = False) -> str:
    """Format a `DriftReport` as human-readable text or JSON."""
    if as_json:
        return json.dumps(
            {
                "schema": report.schema,
                "in_sync": report.in_sync,
                "has_baseline": report.has_baseline,
                "recorded_hash": report.recorded_hash,
                "live_hash": report.live_hash,
                "items": [
                    {
                        "kind": it.kind,
                        "table": it.table,
                        "detail": it.detail,
                        "schema": it.schema,
                    }
                    for it in report.items
                ],
                "invalid_indexes": [list(pair) for pair in report.invalid_indexes],
                "unvalidated_constraints": [list(pair) for pair in report.unvalidated_constraints],
            },
            indent=2,
        )
    if report.in_sync:
        return f"Schema '{report.schema}' is in sync (0 drift items)."
    lines: list[str] = [f"Drift detected on schema '{report.schema}':"]
    for it in report.items:
        tbl = f"{it.table}: " if it.table else ""
        lines.append(f"  - [{it.kind}] {tbl}{it.detail}")
    for tbl_name, idx_name in report.invalid_indexes:
        lines.append(f"  - [invalid_index] {tbl_name}.{idx_name}")
    for tbl_name, con_name in report.unvalidated_constraints:
        lines.append(f"  - [unvalidated_constraint] {tbl_name}.{con_name}")
    return "\n".join(lines)


def format_record_dict(
    rec: MigrationRecord, *, adopted: Sequence[LegacyMigrationRecord] = ()
) -> dict[str, object]:
    """Serialize a `MigrationRecord` and optional legacy provenance rows to a JSON-ready dict."""
    mode_map = {1: "SYNC", 2: "VERSIONED", 3: "BASELINE"}
    status_map = {1: "RUNNING", 2: "APPLIED", 3: "FAILED"}
    mode_id = int(rec.migration_mode_type_id)
    status_id = int(rec.migration_status_type_id)
    out: dict[str, object] = {
        "migration_record_id": rec.migration_record_id,
        "target_schema": rec.target_schema,
        "version": rec.version,
        "title": rec.title,
        "slug": rec.slug,
        "mode": mode_map.get(mode_id, str(mode_id)),
        "status": status_map.get(status_id, str(status_id)),
        "checksum": str(rec.checksum),
        "before_snapshot_hash": rec.before_snapshot_hash,
        "after_snapshot_hash": rec.after_snapshot_hash,
    }
    if adopted:
        adopted_list = [
            {
                "source": a.source,
                "legacy_id": a.legacy_id,
                "parent_ids": a.parent_ids,
                "title": a.title,
                "source_file": a.source_file,
            }
            for a in adopted
        ]
        return {**out, "adopted": adopted_list}
    return out


def format_history(
    records: Sequence[MigrationRecord],
    *,
    adopted_by_rec: dict[int, list[LegacyMigrationRecord]] | None = None,
    as_json: bool = False,
) -> str:
    """Format migration ledger history rows and nested adopted legacy provenance."""
    adopted_map = adopted_by_rec or {}
    if as_json:
        return json.dumps(
            [
                format_record_dict(r, adopted=adopted_map.get(r.migration_record_id, ()))
                for r in records
            ],
            indent=2,
        )
    if not records:
        return "No migrations applied."
    mode_map = {1: "SYNC", 2: "VERSIONED", 3: "BASELINE"}
    status_map = {1: "RUNNING", 2: "APPLIED", 3: "FAILED"}
    lines: list[str] = []
    for rec in records:
        mode = mode_map.get(int(rec.migration_mode_type_id), "?")
        status = status_map.get(int(rec.migration_status_type_id), "?")
        ck8 = str(rec.checksum)[:8]
        lines.append(f"{rec.version}  {mode:<9}  {status:<7}  {ck8}  {rec.title}")
        for leg in adopted_map.get(rec.migration_record_id, ()):
            title_part = f" ({leg.title})" if leg.title else ""
            parent_part = f" <- {leg.parent_ids}" if leg.parent_ids else ""
            lines.append(f"    adopted [{leg.source}] {leg.legacy_id}{title_part}{parent_part}")
    return "\n".join(lines)


def format_doctor_report(
    *,
    ok: bool,
    server_version: str,
    server_version_num: int,
    checks: Sequence[DoctorCheckItem],
    as_json: bool = False,
) -> str:
    """Format a `pgdorm doctor` diagnostic report."""
    if as_json:
        return json.dumps(
            {
                "ok": ok,
                "server_version": server_version,
                "server_version_num": server_version_num,
                "checks": [
                    {"name": c.name, "status": c.status, "detail": c.detail} for c in checks
                ],
            },
            indent=2,
        )
    return "\n".join(f"[{c.status.upper()}] {c.name}: {c.detail}" for c in checks)
