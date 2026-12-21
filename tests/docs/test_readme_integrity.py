"""Read-only integrity checks for root `README.md` (URLs, links, Python AST/signatures, copy)."""

import ast
import inspect
import re
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.testing as pgt
import pgdorm.typing as pg_typing

_TOOLS_DIR = str(Path(__file__).resolve().parents[2] / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from docsgen.prose_truth_check import check_stale_count_phrases  # noqa: E402

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
README_PATH = REPO_ROOT / "README.md"
URLS_MANIFEST_PATH = REPO_ROOT / "docs" / "urls.txt"
DOCS_SITE_ORIGIN = "https://pgdorm.wergstatt.eu"
_EXTRA_SITE_PATHS = frozenset({"/llms.txt", "/llms-full.txt", "/try.py", "/audit.py"})

_FENCED_RE = re.compile(r"^```[^\n]*\n.*?^```", re.DOTALL | re.MULTILINE)
_FENCED_PY_RE = re.compile(r"^```python[^\n]*\n(?P<code>.*?)^```", re.DOTALL | re.MULTILINE)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\((?P<target>[^)\s]+)\)")
_HTML_LINK_RE = re.compile(r"""(?:href|src)=["'](?P<target>[^"']+)["']""")

_MODULE_BY_IMPORT: frozendict[str, Any] = frozendict(
    {
        "pgdorm": pg,
        "pgdorm.migrate": pgm,
        "pgdorm.testing": pgt,
        "pgdorm.typing": pg_typing,
    }
)
_FORBIDDEN_EXACT_TOKENS: tuple[str, ...] = (
    "pk(manual=",
    "split_load",
    "Jsonb",
)
_FORBIDDEN_ICASE_TOKENS: tuple[str, ...] = (
    "Moby",
    "Ferris",
    "Panda",
    "assimilation framework",
)


def _readme_text() -> str:
    return README_PATH.read_text(encoding="utf-8")


def _extract_markdown_targets(text: str) -> list[str]:
    prose = _FENCED_RE.sub("", text)
    targets = [m.group("target") for m in _MD_LINK_RE.finditer(prose)]
    targets.extend(m.group("target") for m in _HTML_LINK_RE.finditer(prose))
    return targets


def _record_import(node: ast.Import, aliases: dict[str, Any]) -> None:
    for alias in node.names:
        if alias.name in _MODULE_BY_IMPORT:
            aliases[alias.asname or alias.name] = _MODULE_BY_IMPORT[alias.name]


def _record_import_from(node: ast.ImportFrom, aliases: dict[str, Any]) -> None:
    mod = _MODULE_BY_IMPORT.get(node.module or "")
    if mod is None:
        return
    for alias in node.names:
        if hasattr(mod, alias.name):
            aliases[alias.asname or alias.name] = getattr(mod, alias.name)


def _alias_modules(tree: ast.Module) -> dict[str, Any]:
    aliases: dict[str, Any] = {}
    for node in tree.body:
        if isinstance(node, ast.Import):
            _record_import(node, aliases)
        elif isinstance(node, ast.ImportFrom):
            _record_import_from(node, aliases)
    return aliases


def _resolve_attr_chain(node: ast.expr, aliases: dict[str, Any]) -> tuple[str, Any] | None:
    parts: list[str] = []
    cur: ast.expr = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name) or cur.id not in aliases:
        return None
    obj: Any = aliases[cur.id]
    chain = [cur.id, *reversed(parts)]
    for attr in chain[1:]:
        assert hasattr(obj, attr), f"README snippet references missing symbol `{'.'.join(chain)}`"
        obj = getattr(obj, attr)
    return ".".join(chain), obj


def _record_typed_annotation(
    name: str,
    annotation: ast.expr | None,
    aliases: dict[str, Any],
    typed: dict[str, Any],
) -> None:
    if annotation is None:
        return
    resolved = _resolve_attr_chain(annotation, aliases)
    if resolved is not None and isinstance(resolved[1], type):
        typed[name] = resolved[1]


def _collect_typed_vars(tree: ast.Module, aliases: dict[str, Any]) -> dict[str, Any]:
    """Map annotated function params and variables (e.g. `pool: pg.Pool`) to live classes."""
    typed: dict[str, Any] = {"pool": pg.Pool, "tx": pg.Transaction, "pipe": pg_typing.Pipeline}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                _record_typed_annotation(arg.arg, arg.annotation, aliases, typed)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            _record_typed_annotation(node.target.id, node.annotation, aliases, typed)
    return typed


def _validate_call_kwargs(
    label: str, target: Any, call: ast.Call, errors: list[str], *, skip_self: bool = False
) -> None:
    if not callable(target):
        return
    try:
        sig = inspect.signature(target)
    except ValueError, TypeError:
        return
    params = list(sig.parameters.values())
    if skip_self and params and params[0].name in {"self", "cls"}:
        params = params[1:]
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return
    accepted = {
        p.name
        for p in params
        if p.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
    }
    for kw in call.keywords:
        if kw.arg is not None and kw.arg not in accepted:
            errors.append(
                f"README call `{label}(..., {kw.arg}=...)` uses unknown kwarg "
                f"(accepted: {sorted(accepted)})"
            )


def _check_snippet_node(
    node: ast.AST,
    aliases: dict[str, Any],
    typed_vars: dict[str, Any],
    errors: list[str],
) -> None:
    if isinstance(node, ast.Attribute):
        _resolve_attr_chain(node, aliases)
    elif isinstance(node, ast.Call):
        resolved = _resolve_attr_chain(node.func, aliases)
        if resolved is not None:
            _validate_call_kwargs(resolved[0], resolved[1], node, errors)
        elif (
            isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in typed_vars
        ):
            var_name = node.func.value.id
            cls = typed_vars[var_name]
            attr = node.func.attr
            if not hasattr(cls, attr):
                errors.append(f"README call `{var_name}.{attr}(...)` missing on `{cls.__name__}`")
            else:
                _validate_call_kwargs(
                    f"{var_name}.{attr}", getattr(cls, attr), node, errors, skip_self=True
                )


def test_readme_docs_urls_resolve_in_manifest() -> None:
    manifest = set(URLS_MANIFEST_PATH.read_text(encoding="utf-8").splitlines()) | _EXTRA_SITE_PATHS
    targets = _extract_markdown_targets(_readme_text())
    docs_urls = [t for t in targets if t.startswith(DOCS_SITE_ORIGIN)]
    assert docs_urls, "README.md must link to documentation URLs"
    missing = [
        url for url in docs_urls if (url.removeprefix(DOCS_SITE_ORIGIN) or "/") not in manifest
    ]
    assert not missing, f"README.md docs URL(s) missing from docs/urls.txt: {missing}"


def test_readme_has_no_relative_links_or_images() -> None:
    targets = _extract_markdown_targets(_readme_text())
    assert targets, "README.md should contain absolute links"
    relative = [t for t in targets if not t.startswith(("https://", "http://"))]
    assert not relative, f"README.md must not contain relative links or images: {relative}"


def test_readme_python_snippets_parse_and_match_live_signatures() -> None:
    snippets = [m.group("code") for m in _FENCED_PY_RE.finditer(_readme_text())]
    assert len(snippets) >= 2, "README.md must include at least two fenced Python examples"
    errors: list[str] = []
    for idx, code in enumerate(snippets, start=1):
        tree = ast.parse(code, filename=f"README.md#snippet-{idx}")
        aliases = _alias_modules(tree)
        typed_vars = _collect_typed_vars(tree, aliases)
        for node in ast.walk(tree):
            _check_snippet_node(node, aliases, typed_vars, errors)
    assert not errors, "\n".join(errors)


def test_readme_has_no_stale_counts() -> None:
    errors = check_stale_count_phrases(README_PATH, _readme_text())
    assert not errors, "\n".join(errors)


def test_readme_forbids_removed_features_and_retired_mascots() -> None:
    text = _readme_text()
    exact_hits = [token for token in _FORBIDDEN_EXACT_TOKENS if token in text]
    icase_hits = [
        token
        for token in _FORBIDDEN_ICASE_TOKENS
        if re.search(re.escape(token), text, flags=re.IGNORECASE)
    ]
    hits = [*exact_hits, *icase_hits]
    assert not hits, f"README.md contains forbidden removed-feature/mascot token(s): {hits}"
