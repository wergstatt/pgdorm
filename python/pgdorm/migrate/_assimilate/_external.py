from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption import AdoptionPlan
from pgdorm.migrate._catalog import MigrationStep, QueryAction
from pgdorm.migrate._plan import MigrationPlan


@dataclass(frozen=True, kw_only=True, slots=True)
class ExternalPlanPhases:
    """Split a `MigrationPlan` into atomic transactional steps and post-commit online steps."""

    transactional_steps: tuple[MigrationStep, ...]
    post_commit_steps: tuple[MigrationStep, ...]

    @property
    def transactional_sql(self) -> tuple[str, ...]:
        return tuple(s.sql for s in self.transactional_steps if s.sql is not None)

    @property
    def post_commit_sql(self) -> tuple[str, ...]:
        return tuple(s.sql for s in self.post_commit_steps if s.sql is not None)


def split_plan_phases(plan: MigrationPlan) -> ExternalPlanPhases:
    """Partition `plan.steps` into atomic TX DDL and autocommit/online post-commit steps."""
    tx_steps: list[MigrationStep] = []
    post_steps: list[MigrationStep] = []
    for step in plan.steps:
        if not step.transactional or step.separate_tx or isinstance(step.action, QueryAction):
            post_steps.append(step)
        else:
            tx_steps.append(step)
    return ExternalPlanPhases(
        transactional_steps=tuple(tx_steps),
        post_commit_steps=tuple(post_steps),
    )


def _append_rendered_step(lines: list[str], tag: str, step: MigrationStep) -> None:
    lines.append(f"-- [{tag}] ({step.lock_mode.label}) {step.description}")
    if isinstance(step.action, QueryAction):
        lines.append("-- (Parameterized query executed automatically by pgm.finalize_external())")
    if step.sql:
        lines.append(f"{step.sql};")


def render_phased_sql(adoption_plan: AdoptionPlan) -> str:
    """Render a reviewable 4-phase SQL blueprint for DBAs and AI agents."""
    phases = split_plan_phases(adoption_plan.plan)
    lines: list[str] = [
        f"-- pgdorm Assimilation Plan: {adoption_plan.plan.version} ({adoption_plan.plan.name})",
        f"-- Checksum: {adoption_plan.plan.checksum}",
        f"-- Ignored tables: {', '.join(sorted(adoption_plan.ignored_tables)) or '(none)'}",
        f"-- Preserved unmanaged objects: {adoption_plan.preserved_unmanaged_count}",
        "",
    ]

    if adoption_plan.impact_warnings:
        lines.append(
            "-- ==========================================================================="
        )
        lines.append(
            "-- PHASE 1 (PRE-DDL): Review impacted unmanaged views, triggers, and routines"
        )
        lines.append("-- Drop any blocking views/matviews inside the transaction below before DDL.")
        lines.append(
            "-- ==========================================================================="
        )
        for w in adoption_plan.impact_warnings:
            lines.append(f"-- [{w.object_kind.upper()}] {w.object_name}: {w.detail}")
            if w.definition:
                for dline in w.definition.strip().splitlines():
                    lines.append(f"--   {dline}")
        lines.append("")

    lines.append("-- ===========================================================================")
    lines.append("-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation")
    lines.append("-- ===========================================================================")
    if phases.transactional_steps:
        lines.append("BEGIN;")
        lines.append("")
        lines.append("-- (Optional PRE-DDL hook: DROP blocking views/matviews here)")
        lines.append("")
        for i, step in enumerate(phases.transactional_steps, start=1):
            _append_rendered_step(lines, str(i), step)
        lines.append("")
        if adoption_plan.impact_warnings:
            lines.append(
                "-- ==========================================================================="
            )
            lines.append(
                "-- PHASE 3 (POST-DDL): Recreate adjusted views, matviews, and routines here"
            )
            lines.append(
                "-- ==========================================================================="
            )
            for w in adoption_plan.impact_warnings:
                lines.append(f"-- TODO: Verify/recreate {w.object_kind} {w.object_name}")
            lines.append("")
        lines.append("COMMIT;")
    else:
        lines.append("-- (No transactional DDL steps required)")
    lines.append("")

    lines.append("-- ===========================================================================")
    lines.append("-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps")
    lines.append("-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).")
    lines.append("-- ===========================================================================")
    if phases.post_commit_steps:
        for i, step in enumerate(phases.post_commit_steps, start=1):
            _append_rendered_step(lines, f"post-{i}", step)
    else:
        lines.append("-- (No post-commit online steps required)")
    lines.append("")
    return "\n".join(lines)
