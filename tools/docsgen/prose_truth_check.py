"""Wheel-free AST prose truthfulness checks and `[unreferenced_public_api]` ratchet."""

import ast
import re
import tomllib
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path

from docsgen.paths import REPO_ROOT
from docsgen.reference_check import EXPORT_MODULES, collect_public_exports
from docsgen.regions import REGION_KINDS, strip_regions
from docsgen.usage_index import UNREFERENCED_API_SECTIONS, collect_unreferenced_public_api

_RULES_PATH = REPO_ROOT / "python" / "pgdorm" / "migrate" / "_assimilate" / "_rules.py"
_BENCH_ADAPTERS_INIT = REPO_ROOT / "bench" / "adapters" / "__init__.py"
_BUDGET_TOML = REPO_ROOT / "tools" / "archmap" / "budget.toml"

_FENCED_PY_RE = re.compile(r"^```python[^\n]*\n(?P<code>.*?)^```", re.DOTALL | re.MULTILINE)
_FROM_PGDORM_RE = re.compile(
    r"^\s*from\s+(?P<mod>pgdorm(?:\.[a-z_]+)?)\s+import\s+(?P<names>[^#\n]+)",
    re.MULTILINE,
)
_MINUTE_READ_RE = re.compile(r"\b\d+-minute read\b", re.IGNORECASE)
_ORM_COUNT_RE = re.compile(r"\b(\d+)\s+ORMs\b")

_SEVERITY_CLAIM_RE = re.compile(
    r"(?P<neg>\bnot\s+(?:a\s+)?)?"
    r"(?:`(?P<bt>blocker|migration_required|unmanaged|info)`"
    r"|\b(?P<up>BLOCKER|MIGRATION_REQUIRED|UNMANAGED)\b)"
)
_STATUS_CLAIM_RE = re.compile(
    r"(?P<neg>\bnot\s+(?:a\s+)?)?"
    r"(?:`(?P<bt>supported|migratable|unsupported)`"
    r"|\b(?P<up>SUPPORTED|MIGRATABLE|UNSUPPORTED)\b)"
)

_SUBPACKAGES: frozendict[str, frozenset[str]] = frozendict(
    {
        "pgdorm": frozenset(
            {"enums", "migrate", "plpgsql", "routine", "testing", "trigger", "typing", "view"}
        ),
        "pgdorm.migrate": frozenset({"enums"}),
        "pgdorm.typing": frozenset(),
        "pgdorm.testing": frozenset(),
    }
)


def _rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix() if path.is_relative_to(REPO_ROOT) else path.name


def _attr_leaf(node: ast.expr) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr.upper()
    return None


def _extract_rule_entry(call: ast.Call) -> tuple[str, str, str] | None:
    if not (isinstance(call.func, ast.Name) and call.func.id == "OnboardingRule"):
        return None
    code: str | None = None
    severity: str | None = None
    status: str | None = None
    for kw in call.keywords:
        if (
            kw.arg == "code"
            and isinstance(kw.value, ast.Constant)
            and isinstance(kw.value.value, str)
        ):
            code = kw.value.value
        elif kw.arg == "severity":
            severity = _attr_leaf(kw.value)
        elif kw.arg == "support_status":
            status = _attr_leaf(kw.value)
    if code and severity and status:
        return code, severity, status
    return None


@cache
def load_onboarding_rules(
    rules_path: Path = _RULES_PATH,
) -> frozendict[str, tuple[str, str]]:
    """Parse `ONBOARDING_RULES` from `_rules.py` as `code -> (SEVERITY, SUPPORT_STATUS)`."""
    tree = ast.parse(rules_path.read_text(encoding="utf-8"), filename=str(rules_path))
    rules: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            entry = _extract_rule_entry(node)
            if entry is not None:
                rules[entry[0]] = (entry[1], entry[2])
    return frozendict(rules)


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


def _strip_fenced_lines(text: str) -> list[tuple[int, str]]:
    """Return `(1-based lineno, line)` for lines outside markdown code fences."""
    out: list[tuple[int, str]] = []
    in_fence = False
    for lineno, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append((lineno, line))
    return out


def _claim_errors(
    rel: str,
    lineno: int,
    line: str,
    code: str,
    pattern: re.Pattern[str],
    live_value: str,
    field: str,
) -> list[str]:
    errors: list[str] = []
    for m in pattern.finditer(line):
        if m.group("neg"):
            continue
        claimed = (m.group("bt") or m.group("up") or "").upper()
        if claimed and claimed != live_value:
            errors.append(
                f"{rel}:{lineno}: `{code}` has {field} `{live_value}` in ONBOARDING_RULES, "
                f"not `{claimed}`"
            )
    return errors


def check_onboarding_rule_claims(
    src: Path,
    text: str,
    *,
    rules: frozendict[str, tuple[str, str]] | None = None,
) -> list[str]:
    """Verify every `ONBOARDING_RULES` code mentioned in assimilation prose matches live status."""
    rule_map = rules if rules is not None else load_onboarding_rules()
    if not rule_map:
        return []
    code_re = re.compile(r"\b(" + "|".join(re.escape(c) for c in sorted(rule_map)) + r")\b")
    rel = _rel(src)
    errors: list[str] = []
    for lineno, line in _strip_fenced_lines(text):
        codes = tuple(dict.fromkeys(code_re.findall(line)))
        if len(codes) != 1:
            continue
        code = codes[0]
        live_sev, live_status = rule_map[code]
        errors += _claim_errors(rel, lineno, line, code, _SEVERITY_CLAIM_RE, live_sev, "severity")
        errors += _claim_errors(
            rel, lineno, line, code, _STATUS_CLAIM_RE, live_status, "support_status"
        )
    return errors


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
