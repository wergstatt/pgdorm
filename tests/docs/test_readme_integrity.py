"""Read-only integrity checks for root `README.md` (URLs, links, Python AST/signatures, copy)."""

import ast
import inspect
import re
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
import pgdorm.testing as pgt

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
README_PATH = REPO_ROOT / "README.md"
URLS_MANIFEST_PATH = REPO_ROOT / "docs" / "urls.txt"
DOCS_SITE_ORIGIN = "https://pgdorm.wergstatt.eu"
_EXTRA_SITE_PATHS = frozenset({"/llms.txt", "/llms-full.txt"})

_FENCED_RE = re.compile(r"^```[^\n]*\n.*?^```", re.DOTALL | re.MULTILINE)
_FENCED_PY_RE = re.compile(r"^```python[^\n]*\n(?P<code>.*?)^```", re.DOTALL | re.MULTILINE)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\((?P<target>[^)\s]+)\)")
_HTML_LINK_RE = re.compile(r"""(?:href|src)=["'](?P<target>[^"']+)["']""")

_MODULE_BY_IMPORT: frozendict[str, Any] = frozendict(
    {
        "pgdorm": pg,
        "pgdorm.migrate": pgm,
        "pgdorm.testing": pgt,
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


def _validate_call_kwargs(label: str, target: Any, call: ast.Call) -> None:
    if not callable(target):
        return
    try:
        sig = inspect.signature(target)
    except ValueError, TypeError:
        return
    params = sig.parameters
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return
    accepted = {
        name
        for name, p in params.items()
        if p.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
    }
    for kw in call.keywords:
        if kw.arg is not None:
            assert kw.arg in accepted, (
                f"README call `{label}(..., {kw.arg}=...)` uses unknown kwarg "
                f"(accepted: {sorted(accepted)})"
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
    for idx, code in enumerate(snippets, start=1):
        tree = ast.parse(code, filename=f"README.md#snippet-{idx}")
        aliases = _alias_modules(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                _resolve_attr_chain(node, aliases)
            elif isinstance(node, ast.Call):
                resolved = _resolve_attr_chain(node.func, aliases)
                if resolved is not None:
                    _validate_call_kwargs(resolved[0], resolved[1], node)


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
