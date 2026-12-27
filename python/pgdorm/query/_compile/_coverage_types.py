"""Core data types and shared state for pure-Python SQL AST branch coverage compilation."""

from dataclasses import dataclass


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


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageSchemaInput:
    """Structural duck-typed schema metadata passed into coverage compilation."""

    not_null_cols: tuple[tuple[str, tuple[str, ...]], ...] = ()
    range_cols: tuple[tuple[str, tuple[str, ...]], ...] = ()
    safe_functions: tuple[tuple[str, str], ...] = ()
    strict: bool = False


class ProbeBuilderState:
    """Mutable accumulator for branch specs, probe boolean expressions, and bind params."""

    __slots__ = (
        "branches",
        "decision_counter",
        "param_dedup",
        "param_oids",
        "param_types",
        "params",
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
        self.params: list[object] = []
        self.param_types: list[str] = []
        self.param_oids: list[int] = []
        self.param_dedup: dict[tuple[str, object], str] = {}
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

    def next_subq_alias(self) -> str:
        alias = f"_cov_sq{self.subq_counter}"
        self.subq_counter += 1
        return alias


__all__ = [
    "BranchSpec",
    "CoverageSchemaInput",
    "PreparedProbe",
    "ProbeBuilderState",
]
