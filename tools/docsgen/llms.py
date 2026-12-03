"""Generate `docs/llms.txt` (<10 KB quick-pack) and `docs/llms-full.txt` for AI agents."""

import re
from pathlib import Path

from docsgen.paths import DOCS_DIR, REPO_ROOT
from docsgen.story import PAGES, Page

LLMS_TXT_PATH = DOCS_DIR / "llms.txt"
LLMS_FULL_TXT_PATH = DOCS_DIR / "llms-full.txt"
SITE_URL = "https://pgdorm.wergstatt.eu"

_COMIC_BLOCK_RE = re.compile(r"<!-- dorm:comic\b.*?<!-- /dorm:comic -->\n?", re.DOTALL)
_SKIP_BLOCK_RE = re.compile(r"<!-- site:skip -->.*?<!-- /site:skip -->\n?", re.DOTALL)
_NAV_BLOCK_RE = re.compile(r"<!-- dorm:nav\b.*?<!-- /dorm:nav -->\n?", re.DOTALL)
_DORM_MARKER_RE = re.compile(r"<!-- /?dorm:[^>]*-->\n?")
_SVG_BLOCK_RE = re.compile(r"<svg\b[^>]*>.*?</svg>", re.DOTALL)
_MULTI_BLANK_RE = re.compile(r"\n{3,}")

_ASCII_PUNCT_TABLE = str.maketrans(
    {
        "\u2014": "--",
        "\u2013": "-",
        "\u00b7": "|",
        "\u2192": "->",
        "\u2194": "<->",
        "\u2264": "<=",
        "\u2265": ">=",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2026": "...",
        "\u00d7": "x",
        "\u2212": "-",
        "\u00a0": " ",
    }
)


def _normalize_ascii(text: str) -> str:
    """Normalize non-ASCII punctuation and strip remaining non-ASCII chars for `.txt` outputs."""
    return text.translate(_ASCII_PUNCT_TABLE).encode("ascii", "ignore").decode("ascii")


def _page_url(doc_path: str) -> str:
    if doc_path == "index.md":
        return f"{SITE_URL}/"
    if doc_path.endswith("/index.md"):
        return f"{SITE_URL}/{doc_path.removesuffix('index.md')}"
    return f"{SITE_URL}/{doc_path.removesuffix('.md')}/"


def strip_for_llm(text: str) -> str:
    """Remove comic strips, nav pagers, dorm markers, site-skip blocks, and SVGs for clean tokens."""
    out = _COMIC_BLOCK_RE.sub("", text)
    out = _SKIP_BLOCK_RE.sub("", out)
    out = _NAV_BLOCK_RE.sub("", out)
    out = _DORM_MARKER_RE.sub("", out)
    out = _SVG_BLOCK_RE.sub("", out)
    return _MULTI_BLANK_RE.sub("\n\n", out).strip()


def _format_page_bullet(p: Page) -> str:
    url = _page_url(p.path)
    if p.kind == "chapter" and p.chapter is not None:
        desc = p.tech_nav or p.pitch or p.nav
        return f"- [Ch. {p.chapter} — {p.nav}]({url}): {desc}"
    if p.tech_nav:
        return f"- [{p.nav}]({url}): {p.tech_nav}"
    return f"- [{p.nav}]({url})"


def render_llms_txt() -> str:
    """Render a curated <10 KB `llms.txt` quick-pack for AI coding agents."""
    lines: list[str] = [
        "# pgdorm",
        "",
        "> Typed Python 3.15+ ORM with a compiled Rust core targeting PostgreSQL 18+. "
        "Zero raw SQL execution, 1-RTT pipelined wire protocol, and constant SQL shapes.",
        "",
        "## Quick Start",
        "",
        "- Install: `uv add pgdorm` (requires Python 3.15+ and PostgreSQL 18+).",
        "- Connect: `async with await pg.Pool.connect(dsn) as pool:`",
        "- Define tables: subclass `pg.Table` (or `pg.TypeTable` for `*Type` lookup enums).",
        "- Raw Markdown twins: append `.md` to any page URL or read `llms-full.txt`.",
        "",
        "## The 5 House Rules",
        "",
        "1. **100% PostgreSQL 18+**: Baseline is `server_version_num >= 180_000`; "
        "newer-server features are capability-gated.",
        "2. **Zero raw SQL execution**: `query_raw`, `execute_raw`, `pg.sql`, `pg.raw`, "
        "`pg.RunSql` do not exist. Use typed ORM primitives (`pg.select`, `pg.insert`, "
        "`pg.update`, `pg.delete`, `pg.merge`, `pg.func`, `pg.cast`, `pg.lit`, `pg.select_expr`).",
        "3. **1-RTT & constant SQL shape**: Use `col.in_any(vals)` (`= ANY($1)`), "
        "`pg.insert_many()` (`UNNEST WITH ORDINALITY`), and `pool.pipeline()` so PostgreSQL "
        "caches one prepared statement per shape.",
        "4. **Strict 1-to-1 naming**: Class `OrderItem` maps to `order_item` (no `name=` "
        "overrides). Permanent tables declare `<table_name>_id` (`Col[int]` -> `BIGINT`; "
        "`TypeTable` -> `INTEGER` + unique `code`).",
        "5. **FK & Join hygiene**: `auto_index_fk = True` by default; symmetric FKs emit "
        "`JOIN ... USING (...)`; ambiguous or unindexed joins fail fast with `JoinLintError`.",
        "",
        "## Error -> Fix",
        "",
        "- `QueryBuildError`: Invalid query/DML AST -> fix builder arguments or types.",
        "- `SchemaLintError`: Table/PK/TypeTable naming violation -> use singular `snake_case`, "
        "`<table_name>_id`, and `*Type` suffix.",
        "- `JoinLintError`: Ambiguous or unindexed FK join -> specify explicit `on=`, add index, "
        "or `.allow_seq_scan(reason=...)`.",
        "- `UnsafeDmlError`: `UPDATE`/`DELETE` without `WHERE` -> add `.where(...)` or "
        '`.allow_full_table(reason="...")`.',
        "- `NoResultError` / `MultipleResultsError`: `.one()` cardinality mismatch -> use "
        "`.one_or_none()` or `.all()`.",
        "- `UniqueViolationError` / `ExclusionViolationError`: Constraint conflict -> handle "
        "or use `.on_conflict_do_update()`.",
        "",
    ]
    sections_order = (
        "Get Started",
        "The Story",
        "Renovations",
        "Reference",
        "Assimilation",
        "Benchmarks",
        "Proving Grounds",
    )
    for section in sections_order:
        if section in {"Benchmarks", "Proving Grounds"}:
            sec_pages = [p for p in PAGES if p.section == section and p.path.endswith("/index.md")]
        elif section == "Assimilation":
            sec_pages = [
                p
                for p in PAGES
                if p.section == section
                and (
                    p.path in {"assimilation/index.md", "assimilation/deal-breakers.md"}
                    or p.path.startswith("assimilation/frameworks/")
                )
            ]
        else:
            sec_pages = [p for p in PAGES if p.section == section and p.kind != "act"]
        if not sec_pages:
            continue
        lines.append(f"## {section}")
        lines.append("")
        for p in sec_pages:
            lines.append(_format_page_bullet(p))
        lines.append("")
    return _normalize_ascii("\n".join(lines).rstrip() + "\n")


def render_llms_full_txt(docs_dir: Path = DOCS_DIR) -> str:
    """Concatenate token-clean Markdown of Guides, Reference, and Assimilation pages."""
    chunks: list[str] = [
        "# pgdorm -- Full Guides, Reference & Assimilation (LLM Edition)",
        "",
        f"Canonical site: {SITE_URL}/",
        "",
    ]
    selected = [
        p
        for p in PAGES
        if p.section in {"Get Started", "Reference"}
        or p.path in {"story/schema_reference.md", "story/hall_of_shame.md"}
        or p.path in {"assimilation/index.md", "assimilation/deal-breakers.md"}
        or p.path.startswith("assimilation/patterns/")
    ]
    for p in selected:
        src = docs_dir / p.path
        if not src.is_file():
            continue
        cleaned = strip_for_llm(src.read_text(encoding="utf-8"))
        chunks.append(f"---\n\n<!-- source: {p.path} | url: {_page_url(p.path)} -->\n\n{cleaned}")
    return _normalize_ascii("\n\n".join(chunks).rstrip() + "\n")


def llms_files(docs_dir: Path = DOCS_DIR) -> dict[Path, str]:
    return {
        docs_dir / "llms.txt": render_llms_txt(),
        docs_dir / "llms-full.txt": render_llms_full_txt(docs_dir),
    }


def sync_llms_files(docs_dir: Path = DOCS_DIR) -> list[Path]:
    changed: list[Path] = []
    for path, expected in llms_files(docs_dir).items():
        if not path.is_file() or path.read_text(encoding="utf-8") != expected:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(expected, encoding="utf-8")
            changed.append(path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path)
    return changed
