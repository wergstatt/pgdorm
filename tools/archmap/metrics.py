import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path

lazy import complexipy

from archmap.local_tables import local_table_counts
from archmap.paths import BENCH_DIR, BUDGET_TOML, CRATES_DIR, PKG_ROOT, TOOLS_DIR, rel


@dataclass(frozen=True, kw_only=True, slots=True)
class Budget:
    module_loc: int
    function_cognitive: int
    modules: dict[str, int]
    functions: dict[str, int]
    test_local_tables: dict[str, int]


@dataclass(frozen=True, kw_only=True, slots=True)
class Overrun:
    key: str
    value: int
    limit: int
    cap: int | None

    def describe(self, unit: str) -> str:
        if self.cap is None:
            return f"{self.key}: {self.value} {unit} > limit {self.limit} (new debt)"
        return f"{self.key}: {self.value} {unit} > grandfathered cap {self.cap} (debt grew)"


def source_files() -> list[Path]:
    py = sorted(p for root in (PKG_ROOT, TOOLS_DIR, BENCH_DIR) for p in root.rglob("*.py"))
    rs = sorted(p for p in CRATES_DIR.glob("*/src/**/*.rs"))
    return [*py, *rs]


def loc(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


@cache
def module_sizes() -> dict[str, int]:
    return {rel(p): loc(p) for p in source_files()}


@cache
def function_complexity() -> dict[str, int]:
    """Cognitive complexity (SonarSource rules, via complexipy) per `path::function`."""
    scores: dict[str, int] = {}
    for path in sorted(p for root in (PKG_ROOT, TOOLS_DIR, BENCH_DIR) for p in root.rglob("*.py")):
        for fn in complexipy.file_complexity(str(path)).functions:
            key = f"{rel(path)}::{fn.name}"
            scores[key] = max(scores.get(key, 0), fn.complexity)
    return scores


@cache
def file_complexity() -> dict[str, int]:
    totals: dict[str, int] = {}
    for key, score in function_complexity().items():
        path = key.split("::", 1)[0]
        totals[path] = totals.get(path, 0) + score
    return totals


def load_budget(path: Path = BUDGET_TOML) -> Budget:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    limits = data["limits"]
    return Budget(
        module_loc=int(limits["module_loc"]),
        function_cognitive=int(limits["function_cognitive"]),
        modules={str(k): int(v) for k, v in data.get("modules", {}).items()},
        functions={str(k): int(v) for k, v in data.get("functions", {}).items()},
        test_local_tables={str(k): int(v) for k, v in data.get("test_local_tables", {}).items()},
    )


def _overruns(values: dict[str, int], limit: int, caps: dict[str, int]) -> list[Overrun]:
    out: list[Overrun] = []
    for key, value in sorted(values.items()):
        cap = caps.get(key)
        if value > max(limit, cap or 0):
            out.append(Overrun(key=key, value=value, limit=limit, cap=cap))
    return out


def budget_violations(budget: Budget) -> list[str]:
    loc_over = _overruns(module_sizes(), budget.module_loc, budget.modules)
    cc_over = _overruns(function_complexity(), budget.function_cognitive, budget.functions)
    tables_over = _overruns(local_table_counts(), 0, budget.test_local_tables)
    return (
        [o.describe("lines") for o in loc_over]
        + [o.describe("cognitive complexity") for o in cc_over]
        + [o.describe("local tables (use the Dormitory)") for o in tables_over]
    )


def _debt(values: dict[str, int], limit: int, caps: dict[str, int], accept: bool) -> dict[str, int]:
    # Tighten: caps only ever fall to the current value; entries back under the limit drop out.
    debt: dict[str, int] = {}
    for key, value in sorted(values.items()):
        if value <= limit:
            continue
        if key in caps:
            debt[key] = min(caps[key], value)
        elif accept:
            debt[key] = value
    return debt


def render_budget(budget: Budget, *, accept_new_debt: bool) -> str:
    modules = _debt(module_sizes(), budget.module_loc, budget.modules, accept_new_debt)
    functions = _debt(
        function_complexity(), budget.function_cognitive, budget.functions, accept_new_debt
    )
    tables = _debt(local_table_counts(), 0, budget.test_local_tables, accept_new_debt)
    lines = [
        "# Size & complexity ratchet, checked by tests/architecture/test_archmap.py.",
        "# `python tools/archmap update` only tightens caps; adding debt needs --accept-new-debt.",
        "",
        "[limits]",
        f"module_loc = {budget.module_loc}  # AGENTS.md: focused modules of ~150-350 lines",
        f"function_cognitive = {budget.function_cognitive}  # SonarSource default threshold",
        "",
        "# Grandfathered modules over `module_loc`: path = line cap.",
        "[modules]",
        *(f'"{k}" = {v}' for k, v in modules.items()),
        "",
        "# Grandfathered functions over `function_cognitive`: path::function = cap.",
        "[functions]",
        *(f'"{k}" = {v}' for k, v in functions.items()),
        "",
        "# Legacy test files declaring their own tables instead of using the Elephant Dormitory",
        "# (tests/test_support/dorm.py): path = count. Only shrinks; tables inside",
        "# `with pytest.raises(...)` (negative schema-rule tests) are not counted.",
        "[test_local_tables]",
        *(f'"{k}" = {v}' for k, v in tables.items()),
        "",
    ]
    return "\n".join(lines)
