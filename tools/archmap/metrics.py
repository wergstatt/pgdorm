import ast
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from _compat import frozendict
from api_index import module_exports
from archmap.local_tables import local_table_counts
from archmap.paths import BENCH_DIR, BUDGET_TOML, PKG_ROOT, TOOLS_DIR, rel
from docsgen.usage_index import UNREFERENCED_API_SECTIONS, collect_unreferenced_public_api
from repo_lint_rules import (
    collect_typing_aliases,
    count_ast_object_params,
    count_coverage_pragmas,
    count_public_objects,
    count_ty_ignores,
    is_getattr_call,
    is_typing_any_ref,
    is_typing_cast_call,
)

# Non-punitive floor so `archmap update` never ratchets `typing_casts` to 0/1 and pushes
# legitimate typed boundary casts into `object` + ty-ignore suppressions.
MIN_TYPING_CASTS_CAP = 12
PACKAGE_LINES_STEP = 250
PACKAGE_LAYERS: tuple[str, ...] = ("migrate", "query", "runtime", "model", "testing", "root")


@dataclass(frozen=True, kw_only=True, slots=True)
class BudgetLimits:
    function_args: int
    function_cognitive: int
    typing_casts: int = 16
    typing_any: int | None = None
    ty_ignores: int | None = None
    coverage_pragmas: int | None = None
    typing_public_objects: int | None = None
    typing_ast_objects: int | None = None
    getattr_calls: int | None = None
    public_api_root: int = 196
    public_api_migrate: int = 165
    docs_branch_cov: float = 70.0
    sql_branch_cov: float = 50.0


@dataclass(frozen=True, kw_only=True, slots=True)
class ScalarMetrics:
    """Live counts for ratcheted scalar `[limits]` entries."""

    typing_casts: int
    typing_any: int
    public_api_root: int
    public_api_migrate: int
    ty_ignores: int = 0
    coverage_pragmas: int = 0
    typing_public_objects: int = 0
    typing_ast_objects: int = 0
    getattr_calls: int = 0


@dataclass(frozen=True, kw_only=True, slots=True)
class Budget:
    limits: BudgetLimits
    function_args_caps: frozendict[str, int]
    test_local_tables: frozendict[str, int]
    unreferenced_public_api: frozendict[str, tuple[str, ...]]
    package_lines: frozendict[str, int] = frozendict()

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


@cache
def _python_source_files() -> tuple[Path, ...]:
    return tuple(sorted(p for root in (PKG_ROOT, TOOLS_DIR, BENCH_DIR) for p in root.rglob("*.py")))


def source_files() -> list[Path]:
    return list(_python_source_files())


def loc(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


@cache
def module_sizes() -> dict[str, int]:
    return {rel(p): loc(p) for p in source_files()}


def package_line_counts(sizes: Mapping[str, int] | None = None) -> dict[str, int]:
    """Total formatted Python lines per `python/pgdorm/<layer>` (and top-level `root`)."""
    src = sizes if sizes is not None else module_sizes()
    totals: dict[str, int] = dict.fromkeys(PACKAGE_LAYERS, 0)
    prefix = "python/pgdorm/"
    for path_str, lines in src.items():
        if not path_str.startswith(prefix):
            continue
        rest = path_str.removeprefix(prefix)
        layer = rest.split("/", 1)[0] if "/" in rest else "root"
        totals[layer] = totals.get(layer, 0) + lines
    return totals


def round_package_cap(lines: int) -> int:
    """Round a layer line count up to the next multiple of `PACKAGE_LINES_STEP`."""
    if lines <= 0:
        return 0
    return ((lines + PACKAGE_LINES_STEP - 1) // PACKAGE_LINES_STEP) * PACKAGE_LINES_STEP


_TYPER_CLI_PREFIXES: tuple[str, ...] = (
    "python/pgdorm/migrate/_cli/",
    "tools/",
    "bench/",
)
_TYPER_ENDPOINT_ATTRS: frozenset[str] = frozenset({"command", "callback"})


def _is_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Name) and dec.id == "overload":
            return True
        if isinstance(dec, ast.Attribute) and dec.attr == "overload":
            return True
    return False


def _is_typer_cli_endpoint(prefix: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if not prefix.startswith(_TYPER_CLI_PREFIXES):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr in _TYPER_ENDPOINT_ATTRS:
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
            if not _is_overload(node) and not _is_typer_cli_endpoint(prefix, node):
                key = f"{prefix}::{'::'.join((*scopes, node.name))}"
                out[key] = max(out.get(key, 0), _param_count(node))
            _walk_fn_args(node.body, prefix, (*scopes, node.name), out)


@cache
def function_arg_counts() -> dict[str, int]:
    """Non-self/cls parameter count per `path::function` (excluding `@overload` stubs)."""
    counts: dict[str, int] = {}
    for path in _python_source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _walk_fn_args(tree.body, rel(path), (), counts)
    return counts


@cache
def function_complexity() -> dict[str, int]:
    """Cognitive complexity (SonarSource rules, via complexipy) per `path::function`."""
    import complexipy  # noqa: PLC0415

    scores: dict[str, int] = {}
    for path in _python_source_files():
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


def _count_file_typing_refs(tree: ast.AST) -> tuple[int, int, int]:
    cast_aliases, any_aliases, typing_aliases = collect_typing_aliases(tree)
    has_typing = bool(cast_aliases or any_aliases or typing_aliases)
    casts = anys = getattrs = 0
    for node in ast.walk(tree):
        if is_getattr_call(node):
            getattrs += 1
        elif has_typing and isinstance(node, ast.Call):
            if is_typing_cast_call(node, cast_aliases, typing_aliases):
                casts += 1
        elif (
            has_typing
            and isinstance(node, (ast.Name, ast.Attribute))
            and is_typing_any_ref(node, any_aliases, typing_aliases)
        ):
            anys += 1
    return casts, anys, getattrs


def _count_typing_refs(pkg_root: Path) -> tuple[int, int, int]:
    casts = anys = getattrs = 0
    for path in sorted(pkg_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        c, a, g = _count_file_typing_refs(tree)
        casts += c
        anys += a
        getattrs += g
    return casts, anys, getattrs


def _count_dunder_all(sub_mod: str, pkg_root: Path) -> int:
    if not (pkg_root / "__init__.py").is_file():
        return 0
    mod_name = f"{pkg_root.name}.{sub_mod}" if sub_mod else pkg_root.name
    try:
        return len(module_exports(mod_name, search_root=pkg_root.parent))
    except ValueError:
        return 0


def collect_scalar_limits(pkg_root: Path = PKG_ROOT) -> ScalarMetrics:
    """Collect live counts for ratcheted scalar `[limits]` caps."""
    typing_casts, typing_any, getattr_calls = _count_typing_refs(pkg_root)
    return ScalarMetrics(
        typing_casts=typing_casts,
        typing_any=typing_any,
        ty_ignores=count_ty_ignores(pkg_root),
        coverage_pragmas=count_coverage_pragmas(pkg_root),
        typing_public_objects=count_public_objects(pkg_root),
        typing_ast_objects=count_ast_object_params(pkg_root),
        getattr_calls=getattr_calls,
        public_api_root=_count_dunder_all("", pkg_root),
        public_api_migrate=_count_dunder_all("migrate", pkg_root),
    )


def _opt_int(raw: Mapping[str, object], key: str) -> int | None:
    val = raw.get(key)
    return int(val) if isinstance(val, (int, str)) else None


def load_budget(path: Path = BUDGET_TOML) -> Budget:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if "functions" in data:
        raise ValueError(
            "Cognitive-complexity grandfathering (`[functions]`) is forbidden; "
            "every Python function must stay <= [limits].function_cognitive."
        )
    raw_limits = data["limits"]
    raw_unref = data.get("unreferenced_public_api", {})
    return Budget(
        limits=BudgetLimits(
            function_args=int(raw_limits["function_args"]),
            function_cognitive=int(raw_limits["function_cognitive"]),
            typing_casts=int(raw_limits.get("typing_casts", 16)),
            typing_any=_opt_int(raw_limits, "typing_any"),
            ty_ignores=_opt_int(raw_limits, "ty_ignores"),
            coverage_pragmas=_opt_int(raw_limits, "coverage_pragmas"),
            typing_public_objects=_opt_int(raw_limits, "typing_public_objects"),
            typing_ast_objects=_opt_int(raw_limits, "typing_ast_objects"),
            getattr_calls=_opt_int(raw_limits, "getattr_calls"),
            public_api_root=int(raw_limits.get("public_api_root", 196)),
            public_api_migrate=int(raw_limits.get("public_api_migrate", 165)),
            docs_branch_cov=float(raw_limits.get("docs_branch_cov", 70.0)),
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
        package_lines=frozendict(
            {str(k): int(v) for k, v in data.get("package_lines", {}).items()}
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
        ("ty_ignores", live.ty_ignores, limits.ty_ignores),
        ("coverage_pragmas", live.coverage_pragmas, limits.coverage_pragmas),
        ("typing_public_objects", live.typing_public_objects, limits.typing_public_objects),
        ("typing_ast_objects", live.typing_ast_objects, limits.typing_ast_objects),
        ("getattr_calls", live.getattr_calls, limits.getattr_calls),
        ("public_api_root", live.public_api_root, limits.public_api_root),
        ("public_api_migrate", live.public_api_migrate, limits.public_api_migrate),
    )
    return [
        f"[limits].{name}: {value} > cap {cap} (reduce or run `archmap update --accept-new-debt`)"
        for name, value, cap in checks
        if cap is not None and value > cap
    ]


def package_line_violations(
    caps: Mapping[str, int],
    current: Mapping[str, int] | None = None,
) -> list[str]:
    live = current if current is not None else package_line_counts()
    return [
        f"[package_lines].{layer}: {live[layer]:,} lines > cap {cap:,} "
        "(reduce or run `archmap update --accept-new-debt`)"
        for layer, cap in sorted(caps.items())
        if live.get(layer, 0) > cap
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
        + package_line_violations(budget.package_lines)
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


def _tighten_package_lines(
    current: Mapping[str, int],
    caps: Mapping[str, int],
    accept: bool,
) -> dict[str, int]:
    out: dict[str, int] = {}
    ordered = (*PACKAGE_LAYERS, *(k for k in sorted(current) if k not in PACKAGE_LAYERS))
    for layer in ordered:
        if layer not in current:
            continue
        rounded = round_package_cap(current[layer])
        old_cap = caps.get(layer)
        out[layer] = rounded if (old_cap is None or accept) else min(old_cap, rounded)
    return out


def render_budget(
    budget: Budget,
    *,
    accept_new_debt: bool,
    scalar_metrics: ScalarMetrics | None = None,
    layer_lines: Mapping[str, int] | None = None,
) -> str:
    fn_args = _debt(
        function_arg_counts(), budget.function_args, budget.function_args_caps, accept_new_debt
    )
    tables = _debt(local_table_counts(), 0, budget.test_local_tables, accept_new_debt)
    pkg_lines = _tighten_package_lines(
        layer_lines if layer_lines is not None else package_line_counts(),
        budget.package_lines,
        accept_new_debt,
    )
    unreferenced = _tighten_unreferenced(
        collect_unreferenced_public_api(), budget.unreferenced_public_api, accept_new_debt
    )
    unref_lines: list[str] = []
    for section in UNREFERENCED_API_SECTIONS:
        unref_lines.extend(_format_toml_str_array(section, unreferenced[section]))
    lim = budget.limits
    live = scalar_metrics if scalar_metrics is not None else collect_scalar_limits()
    typing_casts = max(
        _tighten_scalar(live.typing_casts, lim.typing_casts, accept_new_debt),
        MIN_TYPING_CASTS_CAP,
    )
    typing_any = _tighten_scalar(live.typing_any, lim.typing_any, accept_new_debt)
    ty_ignores = _tighten_scalar(live.ty_ignores, lim.ty_ignores, accept_new_debt)
    coverage_pragmas = _tighten_scalar(live.coverage_pragmas, lim.coverage_pragmas, accept_new_debt)
    public_objects = _tighten_scalar(
        live.typing_public_objects, lim.typing_public_objects, accept_new_debt
    )
    ast_objects = _tighten_scalar(live.typing_ast_objects, lim.typing_ast_objects, accept_new_debt)
    getattr_calls = _tighten_scalar(live.getattr_calls, lim.getattr_calls, accept_new_debt)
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
            f"typing_casts = {typing_casts}  "
            "# Max `typing.cast(...)` calls in `python/pgdorm/` (floor >= 12)"
        ),
        (
            f"typing_any = {typing_any}  "
            "# Max `typing.Any` references in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"ty_ignores = {ty_ignores}  "
            "# Max `# ty: ignore[...]` directives in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"coverage_pragmas = {coverage_pragmas}  "
            "# Max `# pragma: no cover` directives in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"typing_public_objects = {public_objects}  "
            "# Max non-exempt public-API `object` annotations in `python/pgdorm/` (ratcheted)"
        ),
        (
            f"typing_ast_objects = {ast_objects}  "
            "# Max `stmt`/`query`/`source`/`target` parameters annotated `object` (ratcheted)"
        ),
        (
            f"getattr_calls = {getattr_calls}  "
            "# Max `getattr(...)` calls in `python/pgdorm/` (ratcheted)"
        ),
        f"public_api_root = {public_api_root}  # Max symbols in `pgdorm.__all__`",
        f"public_api_migrate = {public_api_migrate}  # Max symbols in `pgdorm.migrate.__all__`",
        f"docs_branch_cov = {lim.docs_branch_cov}  # Docs example branch coverage floor (%)",
        f"sql_branch_cov = {lim.sql_branch_cov}  # Combined SQL AST branch coverage floor (%)",
        "",
        "# Formatted lines per `python/pgdorm/<layer>` (rounded up to 250; only shrinks).",
        "[package_lines]",
        *(f"{layer} = {cap}" for layer, cap in pkg_lines.items()),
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
    ]
    return "\n".join(lines)
