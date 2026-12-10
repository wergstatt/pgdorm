import ast
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

lazy import complexipy

from archmap.local_tables import local_table_counts
from archmap.paths import BENCH_DIR, BUDGET_TOML, CRATES_DIR, PKG_ROOT, TOOLS_DIR, rel
from docsgen.usage_index import UNREFERENCED_API_SECTIONS, collect_unreferenced_public_api


@dataclass(frozen=True, kw_only=True, slots=True)
class BudgetLimits:
    function_args: int
    function_cognitive: int
    ffi_call_arity: int = 8
    typing_casts: int = 18
    stub_objects: int = 4
    public_api_root: int = 196
    public_api_migrate: int = 165
    docs_branch_cov: float
    rust_diff_cov: float
    sql_branch_cov: float


@dataclass(frozen=True, kw_only=True, slots=True)
class Budget:
    limits: BudgetLimits
    function_args_caps: frozendict[str, int]
    test_local_tables: frozendict[str, int]
    unreferenced_public_api: frozendict[str, tuple[str, ...]]
    rust_coverage_lines: frozendict[str, float]
    rust_coverage_regions: frozendict[str, float]
    rust_coverage_combined_lines: frozendict[str, float]
    rust_coverage_combined_regions: frozendict[str, float]

    @property
    def function_args(self) -> int:
        return self.limits.function_args

    @property
    def function_cognitive(self) -> int:
        return self.limits.function_cognitive

    @property
    def docs_branch_cov(self) -> float:
        return self.limits.docs_branch_cov

    @property
    def rust_diff_cov(self) -> float:
        return self.limits.rust_diff_cov

    @property
    def sql_branch_cov(self) -> float:
        return self.limits.sql_branch_cov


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


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "overload":
            return True
        if isinstance(dec, ast.Attribute) and dec.attr == "overload":
            return True
    return False


def _param_count(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    positional = [*node.args.posonlyargs, *node.args.args]
    if positional and positional[0].arg in ("self", "cls"):
        positional = positional[1:]
    return len(positional) + len(node.args.kwonlyargs)


def _walk_fn_args(
    body: list[ast.stmt], prefix: str, scopes: tuple[str, ...], out: dict[str, int]
) -> None:
    for node in body:
        if isinstance(node, ast.ClassDef):
            _walk_fn_args(node.body, prefix, (*scopes, node.name), out)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if not _is_overload(node):
                key = f"{prefix}::{'::'.join((*scopes, node.name))}"
                out[key] = max(out.get(key, 0), _param_count(node))
            _walk_fn_args(node.body, prefix, (*scopes, node.name), out)


@cache
def function_arg_counts() -> dict[str, int]:
    """Non-self/cls parameter count per `path::function` (excluding `@overload` stubs)."""
    counts: dict[str, int] = {}
    for path in sorted(p for root in (PKG_ROOT, TOOLS_DIR, BENCH_DIR) for p in root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _walk_fn_args(tree.body, rel(path), (), counts)
    return counts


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
    if "functions" in data:
        raise ValueError(
            "Cognitive-complexity grandfathering (`[functions]`) is forbidden; "
            "every Python function must stay <= [limits].function_cognitive."
        )
    raw_limits = data["limits"]
    raw_unref = data.get("unreferenced_public_api", {})
    raw_rust_cov = data.get("rust_coverage", {})
    raw_rust_comb = data.get("rust_coverage_combined", {})
    return Budget(
        limits=BudgetLimits(
            function_args=int(raw_limits["function_args"]),
            function_cognitive=int(raw_limits["function_cognitive"]),
            ffi_call_arity=int(raw_limits.get("ffi_call_arity", 8)),
            typing_casts=int(raw_limits.get("typing_casts", 18)),
            stub_objects=int(raw_limits.get("stub_objects", 4)),
            public_api_root=int(raw_limits.get("public_api_root", 196)),
            public_api_migrate=int(raw_limits.get("public_api_migrate", 165)),
            docs_branch_cov=float(raw_limits.get("docs_branch_cov", 70.0)),
            rust_diff_cov=float(raw_limits.get("rust_diff_cov", 90.0)),
            sql_branch_cov=float(raw_limits.get("sql_branch_cov", 50.0)),
        ),
        function_args_caps=frozendict(
            {str(k): int(v) for k, v in data.get("function_args", {}).items()}
        ),
        test_local_tables=frozendict(
            {str(k): int(v) for k, v in data.get("test_local_tables", {}).items()}
        ),
        unreferenced_public_api=frozendict(
            {str(k): tuple(sorted(str(s) for s in v)) for k, v in raw_unref.items()}
        ),
        rust_coverage_lines=frozendict(
            {str(k): float(v) for k, v in raw_rust_cov.get("lines", {}).items()}
        ),
        rust_coverage_regions=frozendict(
            {str(k): float(v) for k, v in raw_rust_cov.get("regions", {}).items()}
        ),
        rust_coverage_combined_lines=frozendict(
            {str(k): float(v) for k, v in raw_rust_comb.get("lines", {}).items()}
        ),
        rust_coverage_combined_regions=frozendict(
            {str(k): float(v) for k, v in raw_rust_comb.get("regions", {}).items()}
        ),
    )


def _overruns(values: Mapping[str, int], limit: int, caps: Mapping[str, int]) -> list[Overrun]:
    out: list[Overrun] = []
    for key, value in sorted(values.items()):
        cap = caps.get(key)
        if value > max(limit, cap or 0):
            out.append(Overrun(key=key, value=value, limit=limit, cap=cap))
    return out


def unreferenced_api_violations(
    grandfathered: Mapping[str, tuple[str, ...]],
    current: Mapping[str, tuple[str, ...]] | None = None,
) -> list[str]:
    live = current if current is not None else collect_unreferenced_public_api()
    out: list[str] = []
    for section in UNREFERENCED_API_SECTIONS:
        allowed = set(grandfathered.get(section, ()))
        for sym in sorted(set(live.get(section, ())) - allowed):
            out.append(
                f"unreferenced public API `{section}:{sym}` has no live example "
                "(add an example or run `archmap update --accept-new-debt`)"
            )
    return out


def budget_violations(budget: Budget) -> list[str]:
    args_over = _overruns(function_arg_counts(), budget.function_args, budget.function_args_caps)
    cc_over = _overruns(function_complexity(), budget.function_cognitive, {})
    tables_over = _overruns(local_table_counts(), 0, budget.test_local_tables)
    return (
        [o.describe("parameters") for o in args_over]
        + [o.describe("cognitive complexity") for o in cc_over]
        + [o.describe("local tables (use the Dormitory)") for o in tables_over]
        + unreferenced_api_violations(budget.unreferenced_public_api)
    )


def _debt(
    values: Mapping[str, int], limit: int, caps: Mapping[str, int], accept: bool
) -> dict[str, int]:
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


def _tighten_unreferenced(
    current: Mapping[str, tuple[str, ...]],
    grandfathered: Mapping[str, tuple[str, ...]],
    accept: bool,
) -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for section in UNREFERENCED_API_SECTIONS:
        live = set(current.get(section, ()))
        if accept:
            out[section] = tuple(sorted(live))
        else:
            allowed = set(grandfathered.get(section, ()))
            out[section] = tuple(sorted(live & allowed))
    return out


def _format_toml_str_array(key: str, items: tuple[str, ...]) -> list[str]:
    if not items:
        return [f'"{key}" = []']
    return [f'"{key}" = [', *(f'  "{s}",' for s in items), "]"]


def render_budget(budget: Budget, *, accept_new_debt: bool) -> str:
    fn_args = _debt(
        function_arg_counts(), budget.function_args, budget.function_args_caps, accept_new_debt
    )
    tables = _debt(local_table_counts(), 0, budget.test_local_tables, accept_new_debt)
    unreferenced = _tighten_unreferenced(
        collect_unreferenced_public_api(), budget.unreferenced_public_api, accept_new_debt
    )
    unref_lines: list[str] = []
    for section in UNREFERENCED_API_SECTIONS:
        unref_lines.extend(_format_toml_str_array(section, unreferenced[section]))
    lim = budget.limits
    lines = [
        "# Complexity & parameter-count ratchet, checked by tests/architecture/test_archmap.py.",
        "# `python tools/archmap update` only tightens caps; adding debt needs --accept-new-debt.",
        "",
        "[limits]",
        f"function_args = {lim.function_args}  # Max non-self/cls parameters per function",
        (
            f"function_cognitive = {lim.function_cognitive}  "
            "# SonarSource hard ceiling (0 grandfathered exceptions)"
        ),
        (
            f"ffi_call_arity = {lim.ffi_call_arity}  "
            "# Max args+kwargs on `_pgdorm` / `Rust*` / `._rust.*` FFI calls"
        ),
        (
            f"typing_casts = {lim.typing_casts}  "
            "# Max `typing.cast(...)` calls in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"stub_objects = {lim.stub_objects}  "
            "# Max `object` annotations in `python/pgdorm/_pgdorm.pyi`"
        ),
        f"public_api_root = {lim.public_api_root}  # Max symbols in `pgdorm.__all__`",
        f"public_api_migrate = {lim.public_api_migrate}  # Max symbols in `pgdorm.migrate.__all__`",
        f"docs_branch_cov = {lim.docs_branch_cov}  # Docs example branch coverage floor (%)",
        (
            f"rust_diff_cov = {lim.rust_diff_cov}  "
            "# Added/modified Rust executable line coverage floor (%)"
        ),
        f"sql_branch_cov = {lim.sql_branch_cov}  # Combined SQL AST branch coverage floor (%)",
        "",
        "# Grandfathered public APIs over `function_args`: path::function = parameter cap.",
        "[function_args]",
        *(f'"{k}" = {v}' for k, v in fn_args.items()),
        "",
        "# Legacy test files declaring their own tables instead of using the Elephant Dormitory",
        "# (tests/test_support/dorm.py): path = count. Only shrinks; tables inside",
        "# `with pytest.raises(...)` (negative schema-rule tests) are not counted.",
        "[test_local_tables]",
        *(f'"{k}" = {v}' for k, v in tables.items()),
        "",
        "# Grandfathered public API symbols and CLI subcommands not yet used in live examples/",
        "# (excludes pgdorm.typing pure annotation aliases). Enforced by `docsgen check` and",
        "# automatically shrunk by `tools/archmap update` as tutorials cover more symbols.",
        "[unreferenced_public_api]",
        *unref_lines,
        "",
        "# Per-crate pure-Rust (`cargo test`) coverage floors (%). Only ratchets upward;",
        "# enforced by `tools/rust_cov_check.py` in pre-commit, pre-push, and CI.",
        "[rust_coverage.lines]",
        *(f'"{k}" = {v:.1f}' for k, v in sorted(budget.rust_coverage_lines.items())),
        "",
        "[rust_coverage.regions]",
        *(f'"{k}" = {v:.1f}' for k, v in sorted(budget.rust_coverage_regions.items())),
        "",
        "# Per-crate cross-FFI combined (`cargo test` + `pytest` PG 18) coverage floors (%).",
        "# Enforced by `tools/rust_cov_ffi.py` in `pre-push` and CI (`rust-coverage-combine`).",
        "[rust_coverage_combined.lines]",
        *(f'"{k}" = {v:.1f}' for k, v in sorted(budget.rust_coverage_combined_lines.items())),
        "",
        "[rust_coverage_combined.regions]",
        *(f'"{k}" = {v:.1f}' for k, v in sorted(budget.rust_coverage_combined_regions.items())),
        "",
    ]
    return "\n".join(lines)
