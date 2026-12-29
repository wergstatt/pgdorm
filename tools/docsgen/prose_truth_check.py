"""Wheel-free AST prose truthfulness checks and `[unreferenced_public_api]` ratchet."""

import ast
import re
import tomllib
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path

from _compat import frozendict
from docsgen.paths import REPO_ROOT
from docsgen.reference_check import EXPORT_MODULES, collect_public_exports
from docsgen.regions import REGION_KINDS, strip_regions
from docsgen.usage_index import UNREFERENCED_API_SECTIONS, collect_unreferenced_public_api

_BENCH_ADAPTERS_INIT = REPO_ROOT / "bench" / "adapters" / "__init__.py"
_BUDGET_TOML = REPO_ROOT / "tools" / "archmap" / "budget.toml"

_FENCED_PY_RE = re.compile(r"^```python[^\n]*\n(?P<code>.*?)^```", re.DOTALL | re.MULTILINE)
_FROM_PGDORM_RE = re.compile(
    r"^\s*from\s+(?P<mod>pgdorm(?:\.[a-z_]+)?)\s+import\s+(?P<names>[^#\n]+)",
    re.MULTILINE,
)
_MINUTE_READ_RE = re.compile(r"\b\d+-minute read\b", re.IGNORECASE)
_ORM_COUNT_RE = re.compile(r"\b(\d+)(?:\s+ORMs|-ORM)\b")

_SUBPACKAGES: frozendict[str, frozenset[str]] = frozendict(
    {
        "pgdorm": frozenset({"enums", "errors", "fn", "types", "migrate", "testing", "typing"}),
        "pgdorm.errors": frozenset(),
        "pgdorm.fn": frozenset(),
        "pgdorm.types": frozenset(),
        "pgdorm.migrate": frozenset({"enums"}),
        "pgdorm.typing": frozenset(),
        "pgdorm.testing": frozenset(),
    }
)


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix() if path.is_relative_to(REPO_ROOT) else path.name


@cache
def load_live_orm_count(adapters_init: Path = _BENCH_ADAPTERS_INIT) -> int:
    """Count benchmarked ORMs from `ADAPTER_ORDER` in `bench/adapters/__init__.py`."""
    tree = ast.parse(adapters_init.read_text(encoding="utf-8"), filename=str(adapters_init))
    for stmt in tree.body:
        val: ast.expr | None = None
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            if stmt.target.id == "ADAPTER_ORDER":
                val = stmt.value
        elif isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "ADAPTER_ORDER" for t in stmt.targets
        ):
            val = stmt.value
        if isinstance(val, (ast.Tuple, ast.List)):
            return sum(
                1
                for elt in val.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            )
    return 0


def _extract_imports_regex(code: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for m in _FROM_PGDORM_RE.finditer(code):
        mod = m.group("mod")
        names = (
            raw.strip().split(" as ")[0].strip() for raw in m.group("names").strip("() ").split(",")
        )
        pairs.extend((mod, name) for name in names if name and name != "*")
    return pairs


def _extract_imports_from_code(code: str) -> list[tuple[str, str]]:
    """Return `(module, symbol)` pairs from `from pgdorm... import ...` statements."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return _extract_imports_regex(code)
    return [
        (node.module, alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in EXPORT_MODULES
        for alias in node.names
        if alias.name != "*"
    ]


def check_fenced_pgdorm_imports(
    src: Path,
    text: str,
    *,
    exports: dict[str, set[str]] | None = None,
) -> list[str]:
    """Verify fenced Python `from pgdorm... import ...` blocks import live `__all__` symbols."""
    exp = exports if exports is not None else collect_public_exports()
    rel = _rel(src)
    errors: list[str] = []
    seen: set[str] = set()
    for match in _FENCED_PY_RE.finditer(text):
        for mod, name in _extract_imports_from_code(match.group("code")):
            if mod not in EXPORT_MODULES:
                continue
            valid = exp.get(mod, set()) | _SUBPACKAGES.get(mod, frozenset())
            if name not in valid:
                err = f"{rel}: fenced python block imports unknown symbol `{name}` from `{mod}`"
                if err not in seen:
                    seen.add(err)
                    errors.append(err)
    return errors


def check_stale_count_phrases(
    src: Path,
    text: str,
    *,
    live_orm_count: int | None = None,
) -> list[str]:
    """Ban hardcoded reading-time phrases and stale ORM counts outside `dorm:` sync regions."""
    rel = _rel(src)
    outside = strip_regions(text, REGION_KINDS)
    errors: list[str] = []
    for m in _MINUTE_READ_RE.finditer(outside):
        errors.append(f"{rel}: hardcoded count phrase {m.group(0)!r} outside dorm: sync region")
    expected_orms = live_orm_count if live_orm_count is not None else load_live_orm_count()
    if expected_orms > 0:
        for m in _ORM_COUNT_RE.finditer(outside):
            found = int(m.group(1))
            if found != expected_orms:
                errors.append(
                    f"{rel}: stale ORM count {m.group(0)!r} outside dorm: sync region "
                    f"(live bench has {expected_orms} ORMs)"
                )
    return errors


def check_unreferenced_public_api(
    budget_path: Path = _BUDGET_TOML,
    *,
    current: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Enforce `[unreferenced_public_api]` ratchet from `tools/archmap/budget.toml` (<0.2s)."""
    if not budget_path.is_file():
        return []
    data = tomllib.loads(budget_path.read_text(encoding="utf-8"))
    raw = data.get("unreferenced_public_api")
    if not isinstance(raw, dict):
        return [f"{_rel(budget_path)}: missing `[unreferenced_public_api]` section"]
    live = current if current is not None else collect_unreferenced_public_api()
    errors: list[str] = []
    for section in UNREFERENCED_API_SECTIONS:
        allowed = {str(s) for s in raw.get(section, ())}
        for sym in sorted(set(live.get(section, ())) - allowed):
            errors.append(
                f"unreferenced public API `{section}:{sym}` has no live example "
                "(add an example in examples/ or run `archmap update --accept-new-debt`)"
            )
    return errors
