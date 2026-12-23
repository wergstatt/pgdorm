"""Read-only integrity checks for root `README.md` (URLs, links, zero code blocks, copy)."""

import re
import sys
from pathlib import Path

import pytest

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

_FENCE_LINE_RE = re.compile(r"^[ \t]*(?:```|~~~)", re.MULTILINE)
_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\((?P<target>[^)\s]+)\)")
_HTML_LINK_RE = re.compile(r"""(?:href|src)=["'](?P<target>[^"']+)["']""")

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
    targets = [m.group("target") for m in _MD_LINK_RE.finditer(text)]
    targets.extend(m.group("target") for m in _HTML_LINK_RE.finditer(text))
    return targets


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


def test_readme_has_no_fenced_code_blocks() -> None:
    fences = _FENCE_LINE_RE.findall(_readme_text())
    assert not fences, (
        "README.md must remain code-block-free (runnable examples belong on the docs site)"
    )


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
