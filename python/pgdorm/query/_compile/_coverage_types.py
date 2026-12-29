"""Core data types and shared state for pure-Python SQL AST branch coverage compilation."""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class Outcome:
    """One branch outcome paired with its SQL probe predicate and description."""

    name: str
    description: str
    sql: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class BranchSpec:
    """Single statically-extracted SQL AST branch arm and its probe array slot."""

    index: int
    branch_id: str
    kind: str
    outcome: str
    sql_fragment: str
    description: str
    decision_id: int = 0
    rollup_key: str | None = None
    result_derived: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class PreparedProbe:
    """Compiled structural branch table and shadow-probe SQL/params for one statement."""

    branches: tuple[BranchSpec, ...] = ()
    probe_sql: str | None = None
    probe_params: tuple[object, ...] = ()
    probe_param_types: tuple[str, ...] = ()
    probe_param_oids: tuple[int, ...] = ()
    probe_timing: str | None = None  # "read_only" | "before_main" | "after_main"
    unprobeable_reason: str | None = None


class ProbeBuilderState:
    """Mutable accumulator for branch specs and coverage extraction state."""

    __slots__ = (
        "branches",
        "decision_counter",
        "safe_functions",
        "search_path",
        "shortcut_dml",
        "strict",
        "subq_counter",
    )

    def __init__(
        self,
        *,
        search_path: str | None = None,
        strict: bool = False,
        safe_functions: frozenset[str] = frozenset(),
        shortcut_dml: bool = False,
    ) -> None:
        self.search_path = search_path
        self.strict = strict
        self.safe_functions = safe_functions
        self.shortcut_dml = shortcut_dml
        self.branches: list[BranchSpec] = []
        self.decision_counter = 0
        self.subq_counter = 0

    def next_decision_id(self) -> int:
        did = self.decision_counter
        self.decision_counter += 1
        return did

    def add_branch(
        self,
        *,
        kind: str,
        outcome: str,
        sql_fragment: str,
        description: str,
        decision_id: int,
        rollup_key: str | None = None,
        result_derived: bool = False,
    ) -> BranchSpec:
        idx = len(self.branches)
        spec = BranchSpec(
            index=idx,
            branch_id=f"b{idx}",
            kind=kind,
            outcome=outcome,
            sql_fragment=sql_fragment,
            description=description,
            decision_id=decision_id,
            rollup_key=rollup_key,
            result_derived=result_derived,
        )
        self.branches.append(spec)
        return spec

    def add_decision(
        self,
        *,
        kind: str,
        outcomes: Sequence[Outcome],
        sql_fragment: str,
        rollup_key: str | None = None,
        result_derived: bool = False,
    ) -> list[BranchSpec]:
        """Allocate one decision ID and register all `outcomes` in order."""
        did = self.next_decision_id()
        return [
            self.add_branch(
                kind=kind,
                outcome=o.name,
                sql_fragment=sql_fragment,
                description=o.description,
                decision_id=did,
                rollup_key=rollup_key,
                result_derived=result_derived,
            )
            for o in outcomes
        ]

    def next_subq_alias(self) -> str:
        alias = f"_cov_sq{self.subq_counter}"
        self.subq_counter += 1
        return alias


__all__ = [
    "BranchSpec",
    "Outcome",
    "PreparedProbe",
    "ProbeBuilderState",
]
