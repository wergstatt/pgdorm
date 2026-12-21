"""URL & heading-anchor manifest (`docs/urls.txt`) and `docs/redirects.toml` emitter."""

import html
import re
import tomllib
from pathlib import Path

from docsgen.paths import DOCS_DIR
from docsgen.story import PAGES

URLS_TXT_PATH = DOCS_DIR / "urls.txt"
REDIRECTS_TOML_PATH = DOCS_DIR / "redirects.toml"

_FENCED_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*$", re.MULTILINE)
_NON_SLUG_RE = re.compile(r"[^\w\s-]")
_SPACE_RE = re.compile(r"[-\s]+")
_ATTR_LIST_RE = re.compile(r"\s*\{[^{}]*\}\s*$")


def site_url_for_page(doc_path: str) -> str:
    if doc_path == "index.md":
        return "/"
    if doc_path.endswith("/index.md"):
        return "/" + doc_path.removesuffix("index.md")
    return "/" + doc_path.removesuffix(".md") + "/"


def slugify_heading(text: str) -> str:
    cleaned = _ATTR_LIST_RE.sub("", text)
    cleaned = re.sub(r"`([^`]*)`", r"\1", cleaned)
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    cleaned = _NON_SLUG_RE.sub("", cleaned.lower()).strip()
    return _SPACE_RE.sub("-", cleaned).strip("-")


def extract_headings(markdown_text: str) -> list[str]:
    stripped = _FENCED_RE.sub("", markdown_text)
    seen: dict[str, int] = {}
    anchors: list[str] = []
    for raw in _HEADING_RE.findall(stripped):
        base = slugify_heading(raw)
        if not base:
            continue
        count = seen.get(base, 0)
        seen[base] = count + 1
        anchors.append(base if count == 0 else f"{base}_{count}")
    return anchors


def render_urls_manifest(docs_dir: Path = DOCS_DIR) -> str:
    entries: list[str] = []
    for p in PAGES:
        url = site_url_for_page(p.path)
        entries.append(url)
        src = docs_dir / p.path
        if src.is_file():
            for anchor in extract_headings(src.read_text(encoding="utf-8")):
                entries.append(f"{url}#{anchor}")
    return "\n".join(entries) + "\n"


def sync_urls(docs_dir: Path = DOCS_DIR) -> bool:
    manifest_path = docs_dir / "urls.txt"
    expected = render_urls_manifest(docs_dir)
    if manifest_path.is_file() and manifest_path.read_text(encoding="utf-8") == expected:
        return False
    manifest_path.write_text(expected, encoding="utf-8")
    return True


def check_urls(docs_dir: Path = DOCS_DIR) -> list[str]:
    manifest_path = docs_dir / "urls.txt"
    expected = render_urls_manifest(docs_dir)
    if not manifest_path.is_file() or manifest_path.read_text(encoding="utf-8") != expected:
        return ["docs/urls.txt is out of date (run `uv run --no-sync python tools/docsgen sync`)"]
    return []


def load_redirects(redirects_path: Path = REDIRECTS_TOML_PATH) -> dict[str, str]:
    if not redirects_path.is_file():
        return {}
    data = tomllib.loads(redirects_path.read_text(encoding="utf-8"))
    raw = data.get("redirects", {})
    return {str(k): str(v) for k, v in raw.items()}


def emit_redirects(site_dir: Path, redirects_path: Path = REDIRECTS_TOML_PATH) -> list[Path]:
    """Emit static HTML redirect stubs for every `[redirects]` entry in `docs/redirects.toml`."""
    emitted: list[Path] = []
    for src_url, dst_url in load_redirects(redirects_path).items():
        rel = src_url.strip("/")
        target_file = (site_dir / rel / "index.html") if rel else (site_dir / "index.html")
        target_file.parent.mkdir(parents=True, exist_ok=True)
        escaped_dst = html.escape(dst_url, quote=True)
        body = (
            "<!doctype html>\n"
            '<html lang="en"><head><meta charset="utf-8">\n'
            f'<meta http-equiv="refresh" content="0; url={escaped_dst}">\n'
            f'<link rel="canonical" href="{escaped_dst}">\n'
            f"<title>Redirecting to {escaped_dst}</title></head>\n"
            f'<body><p>Redirecting to <a href="{escaped_dst}">'
            f"{escaped_dst}</a>…</p></body></html>\n"
        )
        target_file.write_text(body, encoding="utf-8")
        emitted.append(target_file)
    return emitted
