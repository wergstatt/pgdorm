"""Machine-readable Markdown twins, `llms.txt`, `llms-full.txt`, and `robots.txt` builders."""

import posixpath
import re
from pathlib import Path

from docsgen import comics, components
from docsgen.paths import DOCS_DIR
from docsgen.story import PAGES, page_by_path

DEFAULT_REPO_URL = "https://gitlab.com/wergstatt/pgdorm"

_LEGACY_COMIC_BLOCK_RE = re.compile(r"<!-- dorm:comic\b.*?<!-- /dorm:comic -->\n?", re.DOTALL)
_SKIP_BLOCK_RE = re.compile(r"<!-- site:skip -->.*?<!-- /site:skip -->\n?", re.DOTALL)
_SKIP_MARKER_RE = re.compile(r"<!-- /?site:skip -->\n?")
_NAV_BLOCK_RE = re.compile(r"<!-- dorm:nav\b.*?<!-- /dorm:nav -->\n?", re.DOTALL)
_DORM_MARKER_RE = re.compile(r"<!-- /?dorm:[^>]*-->\n?")
_SVG_BLOCK_RE = re.compile(r"<svg\b[^>]*>.*?</svg>", re.DOTALL)
_CONTENDER_RE = re.compile(
    r'<details class="contender" data-label="(?P<label>[^"]+)"[^>]*>\s*'
    r"<summary>.*?</summary>\s*(?P<body>.*?)\s*</details>",
    re.DOTALL,
)
_WIRE_RE = re.compile(
    r'<details class="wire"[^>]*>\s*<summary>(?P<summary>.*?)</summary>\s*'
    r"(?P<body>.*?)\s*</details>",
    re.DOTALL,
)
_EMPTY_WIDGET_RE = re.compile(
    r'<div class="(?:dorm-progress|dorm-bbar-slot)"[^>]*>\s*</div>\n?',
    re.DOTALL,
)
_FLOW_OPEN_RE = re.compile(r'<div class="dorm-flow"(?:\s[^>]*)?>')
_DIV_TOKEN_RE = re.compile(r"<div\b|</div>")
_SPAN_ANCHOR_RE = re.compile(r'<span\s+id="[^"]*"></span>')
_ATTR_LIST_RE = re.compile(r"[ \t]*\{[ \t]*[.#][^\n{}]+\}")
_FENCED_SPLIT_RE = re.compile(r"(^```.*?^```)", re.DOTALL | re.MULTILINE)
_MD_HREF_RE = re.compile(r"\]\((?P<href>[^)\s]+)\)")
_MULTI_BLANK_RE = re.compile(r"\n{3,}")

LLMS_FULL_PATHS: tuple[str, ...] = (
    "guide/first-shift.md",
    "guide/house-rules-and-errors.md",
    "guide/when-not-to-use.md",
)

_LLMS_INDEX_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Get Started",
        (
            "guide/first-shift.md",
            "guide/why-pgdorm.md",
            "guide/when-not-to-use.md",
            "guide/house-rules-and-errors.md",
            "guide/production-apps.md",
            "guide/rbac-and-rls.md",
            "guide/extensions-and-jsonb.md",
            "guide/cloud-postgres.md",
            "guide/prepared-queries.md",
            "guide/library-authors.md",
            "guide/stability-and-semver.md",
        ),
    ),
    (
        "Feature Guides",
        (
            "guide/sql-branch-coverage.md",
            "guide/codegraph.md",
            "story/20_testing_your_app.md",
            "guide/migrations-quickstart.md",
            "migrations/cookbook.md",
            "migrations/index.md",
            "story/field_notes_type_tables_and_enums.md",
            "story/field_notes_schema_guardrails.md",
            "story/field_notes_nested_hydration.md",
            "story/field_notes_wire_and_json.md",
            "story/field_notes_search_json_and_dml.md",
            "story/field_notes_semi_and_anti_joins.md",
            "story/field_notes_asof_and_knn_joins.md",
        ),
    ),
    (
        "Adopt Existing Databases",
        (
            "assimilation/index.md",
            "guide/porting-existing-apps.md",
            "guide/coming-from-other-orms.md",
            "story/field_notes_uow_and_identity_map.md",
        ),
    ),
    (
        "Benchmarks",
        (
            "benchmarks/index.md",
            "benchmarks/trade-offs.md",
            "benchmarks/package-footprint.md",
        ),
    ),
)

_OPTIONAL_PATHS: tuple[str, ...] = (
    "story/index.md",
    "migrations/00_internship.md",
    "migrations/01_blueprints_and_sync.md",
    "migrations/02_online_ddl_and_hazards.md",
    "migrations/03_versioned_migrations.md",
    "migrations/04_backfills_expand_contract.md",
    "migrations/05_locks_pgbouncer_recovery.md",
    "migrations/06_advanced_pg_evolution.md",
    "migrations/07_cli_and_ci_gates.md",
    "backstage/index.md",
    "backstage/architecture.md",
)


def _strip_dorm_flows(text: str) -> str:
    """Remove balanced `<div class="dorm-flow">...</div>` HTML diagram wrappers."""
    out: list[str] = []
    pos = 0
    while (m := _FLOW_OPEN_RE.search(text, pos)) is not None:
        out.append(text[pos : m.start()])
        depth = 0
        end = m.end()
        for tok in _DIV_TOKEN_RE.finditer(text, m.start()):
            depth += 1 if tok.group(0).startswith("<div") else -1
            if depth == 0:
                end = tok.end()
                break
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _rewrite_relative_doc_links(text: str, src_path: str, site_url: str) -> str:
    """Resolve relative intra-docs links and image paths to absolute URLs outside code fences."""
    page_dir = posixpath.dirname(src_path)
    prefix = site_url.rstrip("/")

    def _sub_href(m: re.Match[str]) -> str:
        href = m.group("href")
        if "://" in href or href.startswith(("#", "mailto:", "/")):
            return m.group(0)
        path_part, sep, frag = href.partition("#")
        if not path_part:
            return m.group(0)
        target = posixpath.normpath(posixpath.join(page_dir, path_part))
        if target.startswith(".."):
            return m.group(0)
        abs_url = f"{prefix}/{target}" if prefix else f"/{target}"
        return f"]({abs_url}{sep}{frag})"

    chunks = _FENCED_SPLIT_RE.split(text)
    for idx in range(0, len(chunks), 2):
        chunks[idx] = _MD_HREF_RE.sub(_sub_href, chunks[idx])
    return "".join(chunks)


def _rewrite_repo_links_outside_fences(text: str, src_path: str, repo_url: str) -> str:
    chunks = _FENCED_SPLIT_RE.split(text)
    for idx in range(0, len(chunks), 2):
        chunks[idx] = components.rewrite_repo_links(chunks[idx], src_path, repo_url)
    return "".join(chunks)


def strip_markdown_twin(
    text: str,
    *,
    src_path: str | None = None,
    repo_url: str | None = None,
    site_url: str = "",
    keep_site_skip: bool = False,
) -> str:
    """Clean Markdown for agent consumption: strip comics, HTML widgets, markers, and fix links."""
    out = _LEGACY_COMIC_BLOCK_RE.sub("", text)
    out = comics.COMIC_RE.sub("", out)
    out = _SKIP_MARKER_RE.sub("", out) if keep_site_skip else _SKIP_BLOCK_RE.sub("", out)
    out = _NAV_BLOCK_RE.sub("", out)
    out = _DORM_MARKER_RE.sub("", out)
    out = _SVG_BLOCK_RE.sub("", out)
    out = _EMPTY_WIDGET_RE.sub("", out)
    out = _strip_dorm_flows(out)
    out = _SPAN_ANCHOR_RE.sub("", out)
    out = _CONTENDER_RE.sub(
        lambda m: f"### {m.group('label').strip()}\n\n{m.group('body').strip()}", out
    )
    out = _WIRE_RE.sub(
        lambda m: f"### {m.group('summary').strip()}\n\n{m.group('body').strip()}", out
    )
    out = _ATTR_LIST_RE.sub("", out)
    if src_path is not None and repo_url:
        out = _rewrite_repo_links_outside_fences(out, src_path, repo_url)
    if src_path is not None and site_url:
        out = _rewrite_relative_doc_links(out, src_path, site_url)
    return _MULTI_BLANK_RE.sub("\n\n", out).strip()


def _page_title(doc_path: str) -> str:
    page = page_by_path(doc_path)
    if page is not None:
        return page.title
    src = DOCS_DIR / doc_path
    if src.is_file():
        for line in src.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                return line.removeprefix("# ").strip()
    return doc_path


def _page_blurb(doc_path: str) -> str:
    page = page_by_path(doc_path)
    if page is None:
        return ""
    raw = page.description or page.pitch or page.tech_nav
    return " ".join(raw.split())


def _llms_link(base_url: str, doc_path: str) -> str:
    prefix = base_url.rstrip("/")
    return f"{prefix}/{doc_path}" if prefix else f"/{doc_path}"


def _format_entry(base_url: str, doc_path: str) -> str:
    title = _page_title(doc_path)
    url = _llms_link(base_url, doc_path)
    blurb = _page_blurb(doc_path)
    return f"- [{title}]({url}): {blurb}" if blurb else f"- [{title}]({url})"


def _reference_paths() -> list[str]:
    return [
        p.path
        for p in PAGES
        if p.section == "Reference" and p.group is None and (DOCS_DIR / p.path).is_file()
    ]


def _cookbook_paths() -> list[str]:
    return [p.path for p in PAGES if p.section == "Cookbook" and (DOCS_DIR / p.path).is_file()]


def _full_size_hint(full_text: str | None) -> str:
    if not full_text:
        return ""
    kb = max(1, round(len(full_text.encode("utf-8")) / 1024))
    tokens = max(1, round(len(full_text) / 4 / 1000))
    return f" (~{kb} KB, ~{tokens}k tokens)"


def _append_section(lines: list[str], heading: str, paths: list[str], site_url: str) -> None:
    entries = [p for p in paths if (DOCS_DIR / p).is_file()]
    if not entries:
        return
    lines.append(f"## {heading}")
    lines.append("")
    for rel in entries:
        lines.append(_format_entry(site_url, rel))
    lines.append("")


def render_llms_txt(site_url: str = "", *, full_text: str | None = None) -> str:
    """Render an llmstxt.org-compatible map linking to clean Markdown twins."""
    full_url = _llms_link(site_url, "llms-full.txt")
    try_url = _llms_link(site_url, "try.py")
    audit_url = _llms_link(site_url, "audit.py")
    lines = [
        "# pgdorm",
        "",
        "> 100%-PostgreSQL pure-Python typed ORM built on `psycopg`, `pydantic`, and `typer` "
        "with 1-RTT binary pipelining, constant SQL shapes, and structural SQL AST branch "
        "coverage proven directly inside live PostgreSQL.",
        "",
        "## Quick Orientation",
        "",
        "- Install: `uv add pgdorm` (Python 3.14+, PostgreSQL 18+; includes `psycopg`, "
        "`pydantic`, and `typer` CLIs; optional extras: `[binary]`, `[testing]`, `[all]`).",
        f"- Zero-install sandboxes: `uv run {try_url}` (1-RTT + SQL coverage demo) "
        f"and `uv run {audit_url}` (read-only schema audit).",
        "- MCP code graph: `pgdorm-codegraph serve --mcp` "
        "(PostgreSQL-backed `_pgdc` symbol, call, and schema graph).",
        '- Core idioms: explicit `schema="..."` on every `pgd.Table`, `<table_name>_id` '
        "identity PK, zero raw SQL (typed AST + `Select.include()` + "
        "`tx.pipeline(commit=True)`), and `.md` twins on every page.",
        f"- Full concatenated reference: [{full_url}]({full_url}){_full_size_hint(full_text)}",
        "",
    ]
    for heading, doc_paths in _LLMS_INDEX_SECTIONS:
        _append_section(lines, heading, list(doc_paths), site_url)
    _append_section(lines, "Cookbook", _cookbook_paths(), site_url)
    _append_section(lines, "Reference", _reference_paths(), site_url)
    _append_section(lines, "Optional", list(_OPTIONAL_PATHS), site_url)
    return "\n".join(lines)


def render_llms_full_txt(
    site_url: str = "",
    *,
    repo_url: str | None = DEFAULT_REPO_URL,
) -> str:
    """Concatenate Quickstart, House Rules, When NOT to Use, and Reference with a TOC."""
    ordered = list(dict.fromkeys([*LLMS_FULL_PATHS, *_reference_paths()]))
    sections: list[tuple[str, str, int]] = []
    for rel in ordered:
        src = DOCS_DIR / rel
        if not src.is_file():
            continue
        cleaned = strip_markdown_twin(
            src.read_text(encoding="utf-8"),
            src_path=rel,
            repo_url=repo_url,
            site_url=site_url,
        )
        sections.append((rel, cleaned, len(cleaned.splitlines())))

    toc_lines = [
        "# pgdorm — Full Markdown Reference",
        "",
        "## Contents",
        "",
        *(f"- `{rel}` — {_page_title(rel)} ({n_lines} lines)" for rel, _, n_lines in sections),
    ]
    chunks = [
        "\n".join(toc_lines),
        *(f"<!-- source: {rel} -->\n\n{body}" for rel, body, _ in sections),
    ]
    return "\n\n---\n\n".join(chunks) + "\n"


def render_robots_txt(site_url: str = "") -> str:
    """Render a polite crawler policy pointing at sitemap.xml and llmstxt indexes."""
    sitemap = _llms_link(site_url, "sitemap.xml")
    llms_url = _llms_link(site_url, "llms.txt")
    full_url = _llms_link(site_url, "llms-full.txt")
    return (
        "# pgdorm documentation\n"
        f"# Machine-readable indexes: {llms_url} | {full_url}\n"
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {sitemap}\n"
    )


def write_agent_outputs(site_dir: Path, *, site_url: str, repo_url: str | None) -> None:
    """Emit cleaned `.md` twins, `llms.txt`, `llms-full.txt`, and `robots.txt` into `site_dir`."""
    twin_paths = list(dict.fromkeys([*(p.path for p in PAGES), *LLMS_FULL_PATHS]))
    for rel in twin_paths:
        src = DOCS_DIR / rel
        if not src.is_file():
            continue
        twin = site_dir / rel
        twin.parent.mkdir(parents=True, exist_ok=True)
        cleaned = strip_markdown_twin(
            src.read_text(encoding="utf-8"),
            src_path=rel,
            repo_url=repo_url,
            keep_site_skip=(rel == "index.md"),
        )
        twin.write_text(cleaned + "\n", encoding="utf-8")
    full_txt = render_llms_full_txt(site_url, repo_url=repo_url)
    (site_dir / "llms-full.txt").write_text(full_txt, encoding="utf-8")
    (site_dir / "llms.txt").write_text(
        render_llms_txt(site_url, full_text=full_txt),
        encoding="utf-8",
    )
    (site_dir / "robots.txt").write_text(render_robots_txt(site_url), encoding="utf-8")
