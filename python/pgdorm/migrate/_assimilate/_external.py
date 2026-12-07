import re
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._assimilate._adoption import AdoptionImpactWarning, AdoptionPlan
from pgdorm.migrate._catalog import MigrationStep, QueryAction
from pgdorm.migrate._plan import MigrationPlan

_PIPELINE_STEP_RE = re.compile(r"\(pipeline step (\d+)(?:,[^)]*)?\)")
_DEPENDENT_OBJECTS_SQLSTATE = "2BP01"


def parse_pipeline_step_index(exc: PostgresError) -> int | None:
    """Extract the 0-based pipeline step index from a `PostgresError` message or metadata."""
    m = _PIPELINE_STEP_RE.search(str(exc))
    if m is not None:
        return int(m.group(1))
    return exc.stmt_index


def _append_step_context(
    lines: list[str],
    exc: PostgresError,
    plan: MigrationPlan | None,
) -> None:
    step_idx = parse_pipeline_step_index(exc)
    if step_idx is not None and plan is not None and 0 <= step_idx < len(plan.steps):
        step = plan.steps[step_idx]
        lines.append(f"  Failed step [{step_idx}]: {step.description}")
        sql = step.sql or exc.sql
        if sql:
            lines.append(f"  SQL: {sql}")
        return
    if step_idx is not None:
        lines.append(f"  Failed pipeline step: {step_idx}")
    if exc.sql:
        lines.append(f"  SQL: {exc.sql}")


def format_pg_error(
    exc: PostgresError,
    *,
    plan: MigrationPlan | None = None,
    impact_warnings: Sequence[AdoptionImpactWarning] = (),
) -> str:
    """Render a clean diagnostic for a PostgreSQL error during CLI DDL execution."""
    msg = exc.message or str(exc)
    header = (
        f"PostgreSQL error [{exc.sqlstate}]: {msg}" if exc.sqlstate else f"PostgreSQL error: {msg}"
    )
    lines = [header]
    if exc.detail:
        lines.append(f"  Detail: {exc.detail}")
    if exc.hint:
        lines.append(f"  Hint: {exc.hint}")
    _append_step_context(lines, exc, plan)
    if exc.sqlstate == _DEPENDENT_OBJECTS_SQLSTATE:
        if impact_warnings:
            lines.append("  Impacted dependent objects (from AdoptionPlan.impact_warnings):")
            lines.extend(
                f"    - [{w.object_kind.upper()}] {w.object_name}: {w.detail}"
                for w in impact_warnings
            )
        else:
            lines.append(
                "  Hint: drop and recreate dependent views/objects inside an external "
                "transaction (see `execute_plan_tx`)."
            )
    return "\n".join(lines)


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


_BANNER = "-- ==========================================================================="


def _append_phase1_warnings(lines: list[str], adoption_plan: AdoptionPlan) -> None:
    if not adoption_plan.impact_warnings:
        return
    lines.extend(
        (
            _BANNER,
            "-- PHASE 1 (PRE-DDL): Review impacted unmanaged views, triggers, and routines",
            "-- Drop any blocking views/matviews inside the transaction below before DDL.",
            _BANNER,
        )
    )
    for w in adoption_plan.impact_warnings:
        lines.append(f"-- [{w.object_kind.upper()}] {w.object_name}: {w.detail}")
        if w.definition:
            lines.extend(f"--   {dline}" for dline in w.definition.strip().splitlines())
    lines.append("")


def _append_phase2_tx(
    lines: list[str], phases: ExternalPlanPhases, adoption_plan: AdoptionPlan
) -> None:
    lines.extend(
        (
            _BANNER,
            "-- PHASE 2 (TRANSACTIONAL DDL): Atomic pgdorm compiled schema assimilation",
            _BANNER,
        )
    )
    if not phases.transactional_steps:
        lines.extend(("-- (No transactional DDL steps required)", ""))
        return
    lines.extend(
        ("BEGIN;", "", "-- (Optional PRE-DDL hook: DROP blocking views/matviews here)", "")
    )
    for i, step in enumerate(phases.transactional_steps, start=1):
        _append_rendered_step(lines, str(i), step)
    lines.append("")
    if adoption_plan.impact_warnings:
        lines.extend(
            (
                _BANNER,
                "-- PHASE 3 (POST-DDL): Recreate adjusted views, matviews, and routines here",
                _BANNER,
                *(
                    f"-- TODO: Verify/recreate {w.object_kind} {w.object_name}"
                    for w in adoption_plan.impact_warnings
                ),
                "",
            )
        )
    lines.extend(("COMMIT;", ""))


def _append_phase4_post(lines: list[str], phases: ExternalPlanPhases) -> None:
    lines.extend(
        (
            _BANNER,
            "-- PHASE 4 (POST-COMMIT ONLINE / AUTOCOMMIT): CONCURRENTLY & VALIDATE steps",
            "-- Run outside any BEGIN ... COMMIT block (or call pgm.finalize_external()).",
            _BANNER,
        )
    )
    if phases.post_commit_steps:
        for i, step in enumerate(phases.post_commit_steps, start=1):
            _append_rendered_step(lines, f"post-{i}", step)
    else:
        lines.append("-- (No post-commit online steps required)")
    lines.append("")


def _split_render_phases(plan: MigrationPlan) -> ExternalPlanPhases:
    """Split steps for human/agent SQL blueprints, keeping transactional QueryActions in Phase 2."""
    tx_steps: list[MigrationStep] = []
    post_steps: list[MigrationStep] = []
    for step in plan.steps:
        if not step.transactional or step.separate_tx:
            post_steps.append(step)
        else:
            tx_steps.append(step)
    return ExternalPlanPhases(
        transactional_steps=tuple(tx_steps),
        post_commit_steps=tuple(post_steps),
    )


def render_phased_sql(adoption_plan: AdoptionPlan) -> str:
    """Render a reviewable 4-phase SQL blueprint for DBAs and AI agents."""
    phases = _split_render_phases(adoption_plan.plan)
    lines: list[str] = [
        f"-- pgdorm Assimilation Plan: {adoption_plan.plan.slug} ({adoption_plan.plan.title})",
        f"-- Checksum: {adoption_plan.plan.checksum}",
        f"-- Ignored tables: {', '.join(sorted(adoption_plan.ignored_tables)) or '(none)'}",
        f"-- Preserved unmanaged objects: {adoption_plan.preserved_unmanaged_count}",
        "",
    ]
    _append_phase1_warnings(lines, adoption_plan)
    _append_phase2_tx(lines, phases, adoption_plan)
    _append_phase4_post(lines, phases)
    return "\n".join(lines)
