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
    typing_casts: int = 16
    typing_any: int | None = None
    stub_objects: int = 4
    public_api_root: int = 196
    public_api_migrate: int = 165
    docs_branch_cov: float
    rust_diff_cov: float
    sql_branch_cov: float


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarMetrics:
    """Live counts for ratcheted scalar `[limits]` entries."""

    typing_casts: int
    typing_any: int
    stub_objects: int
    public_api_root: int
    public_api_migrate: int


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


def _record_typing_from(
    node: ast.ImportFrom, cast_aliases: set[str], any_aliases: set[str]
) -> None:
    for alias in node.names:
        bound = alias.asname or alias.name
        if alias.name == "cast":
            cast_aliases.add(bound)
        elif alias.name == "Any":
            any_aliases.add(bound)


def _typing_aliases(tree: ast.AST) -> tuple[set[str], set[str], set[str]]:
    cast_aliases: set[str] = set()
    any_aliases: set[str] = set()
    typing_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "typing":
            _record_typing_from(node, cast_aliases, any_aliases)
        elif isinstance(node, ast.Import):
            typing_aliases.update(a.asname or a.name for a in node.names if a.name == "typing")
    return cast_aliases, any_aliases, typing_aliases


def _is_typing_cast(node: ast.Call, cast_aliases: set[str], typing_aliases: set[str]) -> bool:
    if isinstance(node.func, ast.Name) and node.func.id in cast_aliases:
        return True
    return (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "cast"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id in typing_aliases
    )


def _is_typing_any(
    node: ast.Name | ast.Attribute, any_aliases: set[str], typing_aliases: set[str]
) -> bool:
    if isinstance(node, ast.Name) and node.id in any_aliases:
        return True
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "Any"
        and isinstance(node.value, ast.Name)
        and node.value.id in typing_aliases
    )


def _count_typing_refs(pkg_root: Path) -> tuple[int, int]:
    casts = 0
    anys = 0
    for path in sorted(pkg_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        cast_aliases, any_aliases, typing_aliases = _typing_aliases(tree)
        if not (cast_aliases or any_aliases or typing_aliases):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_typing_cast(node, cast_aliases, typing_aliases):
                casts += 1
            elif isinstance(node, (ast.Name, ast.Attribute)) and _is_typing_any(
                node, any_aliases, typing_aliases
            ):
                anys += 1
    return casts, anys


def _count_stub_objects(pkg_root: Path) -> int:
    stub = pkg_root / "_pgdorm.pyi"
    if not stub.is_file():
        return 0
    tree = ast.parse(stub.read_text(encoding="utf-8"), filename=str(stub))
    return sum(1 for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "object")


def _dunder_all_value(stmt: ast.stmt) -> ast.expr | None:
    if isinstance(stmt, ast.Assign):
        if any(isinstance(t, ast.Name) and t.id == "__all__" for t in stmt.targets):
            return stmt.value
    elif (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.target.id == "__all__"
    ):
        return stmt.value
    return None


def _count_dunder_all(path: Path) -> int:
    if not path.is_file():
        return 0
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for stmt in tree.body:
        val = _dunder_all_value(stmt)
        if isinstance(val, (ast.List, ast.Tuple)):
            return len(
                {
                    elt.value
                    for elt in val.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                }
            )
    return 0


def collect_scalar_limits(pkg_root: Path = PKG_ROOT) -> ScalarMetrics:
    """Collect live counts for ratcheted scalar `[limits]` caps."""
    typing_casts, typing_any = _count_typing_refs(pkg_root)
    return ScalarMetrics(
        typing_casts=typing_casts,
        typing_any=typing_any,
        stub_objects=_count_stub_objects(pkg_root),
        public_api_root=_count_dunder_all(pkg_root / "__init__.py"),
        public_api_migrate=_count_dunder_all(pkg_root / "migrate" / "__init__.py"),
    )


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
    raw_typing_any = raw_limits.get("typing_any")
    return Budget(
        limits=BudgetLimits(
            function_args=int(raw_limits["function_args"]),
            function_cognitive=int(raw_limits["function_cognitive"]),
            ffi_call_arity=int(raw_limits.get("ffi_call_arity", 8)),
            typing_casts=int(raw_limits.get("typing_casts", 16)),
            typing_any=int(raw_typing_any) if raw_typing_any is not None else None,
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


def scalar_limit_violations(
    limits: BudgetLimits, current: ScalarMetrics | None = None
) -> list[str]:
    live = current if current is not None else collect_scalar_limits()
    checks: tuple[tuple[str, int, int | None], ...] = (
        ("typing_casts", live.typing_casts, limits.typing_casts),
        ("typing_any", live.typing_any, limits.typing_any),
        ("stub_objects", live.stub_objects, limits.stub_objects),
        ("public_api_root", live.public_api_root, limits.public_api_root),
        ("public_api_migrate", live.public_api_migrate, limits.public_api_migrate),
    )
    return [
        f"[limits].{name}: {value} > cap {cap} (reduce or run `archmap update --accept-new-debt`)"
        for name, value, cap in checks
        if cap is not None and value > cap
    ]


def budget_violations(budget: Budget) -> list[str]:
    args_over = _overruns(function_arg_counts(), budget.function_args, budget.function_args_caps)
    cc_over = _overruns(function_complexity(), budget.function_cognitive, {})
    tables_over = _overruns(local_table_counts(), 0, budget.test_local_tables)
    return (
        [o.describe("parameters") for o in args_over]
        + [o.describe("cognitive complexity") for o in cc_over]
        + [o.describe("local tables (use the Dormitory)") for o in tables_over]
        + scalar_limit_violations(budget.limits)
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


def _tighten_scalar(current: int, cap: int | None, accept: bool) -> int:
    if cap is None or accept:
        return current
    return min(cap, current)


def render_budget(
    budget: Budget, *, accept_new_debt: bool, scalar_metrics: ScalarMetrics | None = None
) -> str:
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
    live = scalar_metrics if scalar_metrics is not None else collect_scalar_limits()
    typing_casts = _tighten_scalar(live.typing_casts, lim.typing_casts, accept_new_debt)
    typing_any = _tighten_scalar(live.typing_any, lim.typing_any, accept_new_debt)
    stub_objects = _tighten_scalar(live.stub_objects, lim.stub_objects, accept_new_debt)
    public_api_root = _tighten_scalar(live.public_api_root, lim.public_api_root, accept_new_debt)
    public_api_migrate = _tighten_scalar(
        live.public_api_migrate, lim.public_api_migrate, accept_new_debt
    )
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
            f"typing_casts = {typing_casts}  "
            "# Max `typing.cast(...)` calls in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"typing_any = {typing_any}  "
            "# Max `typing.Any` references in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"stub_objects = {stub_objects}  "
            "# Max `object` annotations in `python/pgdorm/_pgdorm.pyi`"
        ),
        f"public_api_root = {public_api_root}  # Max symbols in `pgdorm.__all__`",
        f"public_api_migrate = {public_api_migrate}  # Max symbols in `pgdorm.migrate.__all__`",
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
