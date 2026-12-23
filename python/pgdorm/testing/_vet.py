"""Declarative `EXPLAIN (GENERIC_PLAN)` query-corpus vetting (`vet_plans`)."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import overload

from pgdorm.typing import Executable, ExplainOptions, ExplainPolicy, Pool, ReadPool, ReadQuery

_DEFAULT_VET_OPTIONS = ExplainOptions(generic_plan=True, buffers=True)


@dataclass(frozen=True, kw_only=True, slots=True)
class VetViolation:
    """One statement whose PostgreSQL query plan violated `ExplainPolicy`."""

    index: int
    op_tag: str | None
    sql: str
    summary: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class VetReport:
    """Aggregate report returned by `vet_plans()`."""

    checked: int
    skipped_allow_seq_scan: int
    violations: tuple[VetViolation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations

    def assert_ok(self) -> None:
        if not self.violations:
            return
        lines = [
            f"vet_plans() found {len(self.violations)} violation(s) "
            f"across {self.checked} query(ies):"
        ]
        for v in self.violations:
            tag = f" [{v.op_tag}]" if v.op_tag else ""
            reasons = "; ".join(v.reasons)
            lines.append(f"  - #{v.index}{tag}: {reasons} | Plan: {v.summary} | SQL: {v.sql}")
        raise AssertionError("\n".join(lines))


def _stmt_allows_seq_scan(stmt: object) -> bool:
    return getattr(stmt, "_allow_seq_scan_reason", None) is not None


def _stmt_op_tag(stmt: object) -> str | None:
    tag = getattr(stmt, "_tag", None)
    return tag if isinstance(tag, str) else None


@overload
async def vet_plans(
    pool: Pool,
    statements: Iterable[Executable[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport: ...


@overload
async def vet_plans(
    pool: ReadPool,
    statements: Iterable[ReadQuery[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport: ...


async def vet_plans(
    pool: ReadPool,
    statements: Iterable[Executable[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport:
    """Run `EXPLAIN (GENERIC_PLAN, BUFFERS, FORMAT JSON)` over `statements` and check `policy`.

    Statements marked with `.allow_seq_scan(reason=...)` automatically opt out of
    `policy.forbid_seq_scan` while remaining subject to `max_total_cost` and `forbid_temp_spill`.
    """
    base_policy = ExplainPolicy() if policy is None else policy
    if not isinstance(base_policy, ExplainPolicy):
        raise TypeError(
            f"vet_plans(policy=...) expects an ExplainPolicy, got {type(base_policy).__name__}"
        )
    opts = _DEFAULT_VET_OPTIONS if options is None else options
    checked = 0
    skipped = 0
    violations: list[VetViolation] = []
    for idx, stmt in enumerate(statements):
        checked += 1
        eff_policy = base_policy
        if base_policy.forbid_seq_scan and _stmt_allows_seq_scan(stmt):
            skipped += 1
            eff_policy = replace(base_policy, forbid_seq_scan=False)
        # typing-boundary: overload ensures ReadPool only receives ReadQuery statements
        plan = await pool.explain(stmt, opts)  # ty: ignore[invalid-argument-type]
        if reasons := plan.policy_violations(eff_policy):
            violations.append(
                VetViolation(
                    index=idx,
                    op_tag=_stmt_op_tag(stmt),
                    sql=plan.sql,
                    summary=plan.summary(),
                    reasons=reasons,
                )
            )
    return VetReport(
        checked=checked,
        skipped_allow_seq_scan=skipped,
        violations=tuple(violations),
    )
