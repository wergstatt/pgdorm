"""Batch `EXPLAIN` plan policy verification (`vet_plans`, `VetReport`, `VetViolation`)."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, overload, runtime_checkable

from pgdorm.testing._root import pgd
from pgdorm.typing import (
    Executable,
    ExplainOptions,
    ExplainPlan,
    ExplainPolicy,
    Pool,
    ReadPool,
    ReadQuery,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class VetViolation:
    index: int
    op_tag: str | None
    sql: str
    summary: str
    reasons: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class VetReport:
    checked: int
    skipped_allow_seq_scan: int
    violations: tuple[VetViolation, ...]
    plans: tuple[ExplainPlan, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.violations

    def format_report(self) -> str:
        if not self.violations:
            return (
                f"vet_plans OK: {self.checked} plan(s) checked "
                f"({self.skipped_allow_seq_scan} seq-scan exempted)."
            )
        lines = [
            f"vet_plans FAILED: {len(self.violations)} violation(s) across {self.checked} plan(s):"
        ]
        for v in self.violations:
            tag = f" [{v.op_tag}]" if v.op_tag else ""
            lines.append(f"  #{v.index}{tag}: {v.summary}")
            for reason in v.reasons:
                lines.append(f"    - {reason}")
        return "\n".join(lines)

    def assert_ok(self) -> None:
        if not self.ok:
            raise AssertionError(self.format_report())


@runtime_checkable
class _HasOpTag(Protocol):
    op_tag: object


@runtime_checkable
class _HasAllowSeqScan(Protocol):
    allow_seq_scan_reason: object


def _extract_stmt_meta(stmt: object) -> tuple[str | None, bool]:
    op_tag: object = stmt.op_tag if isinstance(stmt, _HasOpTag) else None
    allow_seq = isinstance(stmt, _HasAllowSeqScan) and bool(stmt.allow_seq_scan_reason)
    return (op_tag if isinstance(op_tag, str) else None), allow_seq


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
    pool: Pool | ReadPool,
    statements: Iterable[Executable[object]],
    *,
    policy: ExplainPolicy | None = None,
    options: ExplainOptions | None = None,
) -> VetReport:
    if policy is not None and not isinstance(policy, pgd.ExplainPolicy):
        raise TypeError(
            f"vet_plans() expects an ExplainPolicy instance, got {type(policy).__name__}"
        )
    active_policy = policy if policy is not None else pgd.ExplainPolicy()
    active_options = (
        options if options is not None else pgd.ExplainOptions(generic_plan=True, buffers=True)
    )

    plans: list[ExplainPlan] = []
    violations: list[VetViolation] = []
    skipped_seq = 0

    for idx, stmt in enumerate(statements):
        op_tag, allow_seq = _extract_stmt_meta(stmt)
        plan: ExplainPlan = await pool.explain(stmt, options=active_options)  # ty: ignore[invalid-argument-type]
        plans.append(plan)
        effective_policy = active_policy
        if allow_seq:
            skipped_seq += 1
            effective_policy = pgd.ExplainPolicy(
                max_total_cost=active_policy.max_total_cost,
                forbid_seq_scan=False,
                forbid_temp_spill=active_policy.forbid_temp_spill,
                except_tables=active_policy.except_tables,
            )
        reasons = plan.policy_violations(effective_policy)
        if reasons:
            violations.append(
                VetViolation(
                    index=idx,
                    op_tag=op_tag,
                    sql=plan.sql,
                    summary=plan.summary(),
                    reasons=tuple(reasons),
                )
            )

    return VetReport(
        checked=len(plans),
        skipped_allow_seq_scan=skipped_seq,
        violations=tuple(violations),
        plans=tuple(plans),
    )


__all__ = [
    "VetReport",
    "VetViolation",
    "vet_plans",
]
