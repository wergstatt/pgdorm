import ast
import io
import re
import tokenize
from pathlib import Path

from docsgen import comics, wire
from docsgen.build_diagrams import (
    build_bench_diagrams,
    build_generated_diagrams,
    generated_diagram_names,
    generated_diagram_paths,
)
from docsgen.cast import CAST, character
from docsgen.code_fence_check import check_no_unlinked_python
from docsgen.examples import discover_examples
from docsgen.paths import (
    ART_DIR,
    ASSETS_DIR,
    BUILD_DIAGRAMS_DIR,
    DIAGRAMS_DIR,
    DOCS_DIR,
    MKDOCS_YML,
    REPO_ROOT,
)
from docsgen.prose_api_check import (
    check_hazard_suggestions,
    check_prose_api_names,
    check_readme_prose,
)
from docsgen.prose_positioning_check import check_competitor_positioning
from docsgen.prose_truth_check import (
    check_fenced_pgdorm_imports,
    check_stale_count_phrases,
    check_unreferenced_public_api,
)
from docsgen.reference_check import check_reference
from docsgen.regions import (
    REGION_KINDS,
    expand_build_time_regions,
    find_regions,
    strip_regions,
    unclosed_markers,
)
from docsgen.renovation_pages import RENOVATION_ACTS
from docsgen.story import ACTS, PAGES
from docsgen.sync import markdown_sources, planned_changes
from docsgen.timeless import timeless_errors

_LEGACY_RE = re.compile(r"\{\{\s*(code|schema|erd):")
_HARDCODED_EXAMPLE_RE = re.compile(r"\b\d{3}_[a-z][a-z0-9_]*\.py\b")
_EMPTY_ALT_MD_RE = re.compile(r"!\[\s*\]\(")
_IMG_TAG_RE = re.compile(r"<img\b[^>]*>")
_SVG_ROOT_RE = re.compile(r"<svg\b[^>]*>", re.DOTALL)
_SVG_ID_RE = re.compile(r'\bid="([^"]+)"')
_FENCED_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_MD_TARGET_RE = re.compile(r"\]\(([^)\s]+)\)")
_SRC_RE = re.compile(r'\ssrc="([^"]+)"')
_CSS_BLOCK_RE = re.compile(
    r'(?P<sel>\[data-md-color-scheme="(?P<scheme>default|slate)"\])\s*\{(?P<body>[^}]*)\}',
    re.DOTALL,
)
_CSS_HEX_VAR_RE = re.compile(r"(--[a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,6})\s*;")
_CONTRAST_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("default", "--dorm-ink", "--dorm-paper"),
    ("default", "--dorm-text", "--dorm-paper"),
    ("default", "--dorm-muted", "--dorm-paper"),
    ("default", "--dorm-primary", "--dorm-paper"),
    ("default", "--dorm-primary", "--dorm-primary-soft"),
    ("default", "--dorm-ok", "--dorm-ok-soft"),
    ("default", "--dorm-gerald", "--dorm-gerald-soft"),
    ("default", "--dorm-rust", "--dorm-rust-soft"),
    ("default", "--dorm-rose-ink", "--dorm-surface"),
    ("default", "--dorm-code-ink", "--dorm-code-chip"),
    ("slate", "--dorm-ink", "--dorm-paper"),
    ("slate", "--dorm-text", "--dorm-paper"),
    ("slate", "--dorm-muted", "--dorm-paper"),
    ("slate", "--dorm-primary", "--dorm-paper"),
    ("slate", "--dorm-ok", "--dorm-surface"),
    ("slate", "--dorm-gerald", "--dorm-surface"),
    ("slate", "--dorm-rust", "--dorm-surface"),
    ("slate", "--dorm-rose-ink", "--dorm-surface"),
    ("slate", "--dorm-code-ink", "--dorm-code-chip"),
)


def _srgb_channel(byte: int) -> float:
    c = byte / 255.0
    return c / 12.92 if c <= 0.04045 else float(((c + 0.055) / 1.055) ** 2.4)


def _contrast_ratio(fg_hex: str, bg_hex: str) -> float:
    def _lum(h: str) -> float:
        raw = h.lstrip("#")
        if len(raw) == 3:
            raw = "".join(ch * 2 for ch in raw)
        r, g, b = (int(raw[i : i + 2], 16) for i in (0, 2, 4))
        return 0.2126 * _srgb_channel(r) + 0.7152 * _srgb_channel(g) + 0.0722 * _srgb_channel(b)

    l1, l2 = _lum(fg_hex), _lum(bg_hex)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def check_token_contrast(tokens_path: Path | None = None) -> list[str]:
    """Verify every documented `--dorm-*` fg/bg pair passes WCAG AA (>= 4.5:1) in both schemes."""
    path = tokens_path or (DOCS_DIR / "stylesheets" / "tokens.css")
    if not path.is_file():
        return []
    css = path.read_text(encoding="utf-8")
    tokens: dict[str, dict[str, str]] = {"default": {}, "slate": {}}
    for m in _CSS_BLOCK_RE.finditer(css):
        scheme = m.group("scheme")
        for var, color in _CSS_HEX_VAR_RE.findall(m.group("body")):
            tokens[scheme][var] = color
    errors: list[str] = []
    for scheme, fg_var, bg_var in _CONTRAST_PAIRS:
        fg = tokens[scheme].get(fg_var)
        bg = tokens[scheme].get(bg_var)
        if not fg or not bg:
            errors.append(f"{_rel(path)}: missing {fg_var} or {bg_var} in scheme {scheme!r}")
            continue
        ratio = _contrast_ratio(fg, bg)
        if ratio < 4.5:
            errors.append(
                f"{_rel(path)} [{scheme}]: {fg_var} ({fg}) on {bg_var} ({bg}) "
                f"is {ratio:.2f}:1 (< 4.5:1 WCAG AA)"
            )
    return errors


def _rel(p: Path) -> str:
    return p.relative_to(REPO_ROOT).as_posix() if p.is_relative_to(REPO_ROOT) else p.name


def check_freshness() -> list[str]:
    return [
        f"{_rel(c.path)} is out of date (run `uv run --no-sync python tools/docsgen sync`)"
        for c in planned_changes()
    ]


def _check_page_assets() -> list[str]:
    errors: list[str] = []
    for page in PAGES:
        for dive in page.deep_dives:
            if not (REPO_ROOT / dive).is_file():
                errors.append(f"docs/{page.path}: deep dive {dive} does not exist")
        if page.example and page.wire and not wire.wire_path(page.example).is_file():
            errors.append(f"missing wire snapshot examples/__wire__/{page.example}.sql")
    return errors


def check_registry() -> list[str]:
    errors: list[str] = []
    registered = {p.path for p in PAGES}
    for page in PAGES:
        if not (DOCS_DIR / page.path).is_file():
            errors.append(f"registry page docs/{page.path} does not exist")
    for src in markdown_sources():
        if src.is_relative_to(DOCS_DIR) and src.relative_to(DOCS_DIR).as_posix() not in registered:
            errors.append(f"{_rel(src)} is not registered in tools/docsgen/story.py")
    slugs = {ex.slug for ex in discover_examples()}
    chapter_slugs = {p.example for p in PAGES if p.example}
    errors += [
        f"example {s!r} has no chapter in the registry" for s in sorted(slugs - chapter_slugs)
    ]
    errors += [f"chapter example {s!r} does not exist" for s in sorted(chapter_slugs - slugs)]
    errors += _check_page_assets()
    return errors


def _check_comics(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    for comic in comics.find_comics(text):
        errors += [f"{rel}: {p}" for p in comics.problems(comic)]
        if comic.scene and not (ART_DIR / "scenes" / f"{comic.scene}.svg").is_file():
            errors.append(f"{rel}: comic scene {comic.scene!r} has no art/scenes/{comic.scene}.svg")
        for line in comic.lines:
            c = character(line.speaker)
            if c is not None and not (ASSETS_DIR / c.avatar(line.expression)).is_file():
                errors.append(f"{rel}: missing avatar docs/assets/{c.avatar(line.expression)}")
    return errors


def check_markdown(src: Path, text: str) -> list[str]:
    rel = _rel(src)
    errors: list[str] = []
    if _LEGACY_RE.search(text):
        errors.append(
            f"{rel}: legacy {{{{code|schema|erd: ...}}}} directive (use <!-- dorm:... --> regions)"
        )
    errors += [f"{rel}: unclosed region marker {m}" for m in unclosed_markers(text)]
    errors += [
        f"{rel}: unknown region kind {r.kind!r}"
        for r in find_regions(text)
        if r.kind not in REGION_KINDS
    ]
    outside_regions = strip_regions(text, REGION_KINDS)
    for hit in sorted(set(_HARDCODED_EXAMPLE_RE.findall(outside_regions))):
        errors.append(
            f"{rel}: hardcoded numbered example filename {hit} (use a region or the slug)"
        )
    if _EMPTY_ALT_MD_RE.search(text):
        errors.append(f"{rel}: image without alt text")
    for tag in _IMG_TAG_RE.findall(text):
        if "alt=" not in tag:
            errors.append(f"{rel}: <img> without alt attribute: {tag[:60]}")
    errors += _check_comics(rel, text)
    errors += check_links(src, text)
    return errors


def check_links(src: Path, text: str) -> list[str]:
    errors: list[str] = []
    stripped = _FENCED_RE.sub("", text)
    targets = _MD_TARGET_RE.findall(stripped) + _SRC_RE.findall(stripped)
    gen_names = frozenset(generated_diagram_names()) if targets else frozenset()
    for target in targets:
        if "://" in target or target.startswith(("#", "mailto:", "{")):
            continue
        path = (src.parent / target.split("#")[0]).resolve()
        if not path.exists() and not (
            path.parent == DIAGRAMS_DIR.resolve()
            and ((BUILD_DIAGRAMS_DIR / path.name).is_file() or path.name in gen_names)
        ):
            errors.append(f"{_rel(src)}: broken link {target}")
    return errors


def check_svg(path: Path) -> list[str]:
    rel = _rel(path)
    text = path.read_text(encoding="utf-8")
    root = _SVG_ROOT_RE.search(text)
    if root is None:
        return [f"{rel}: no <svg> root element"]
    tag = root.group(0)
    errors: list[str] = []
    if "viewBox=" not in tag:
        errors.append(f"{rel}: missing viewBox")
    if re.search(r'\s(width|height)="', tag):
        errors.append(f"{rel}: fixed width/height on <svg> root (keep it responsive)")
    if 'role="img"' not in tag or "aria-label=" not in tag:
        errors.append(f'{rel}: needs role="img" and aria-label')
    for ident in _SVG_ID_RE.findall(text):
        if not ident.startswith(f"{path.stem}-"):
            errors.append(f"{rel}: id {ident!r} must be prefixed with {path.stem!r}-")
    if "@import" in text or "fonts.googleapis" in text:
        errors.append(f"{rel}: external font import")
    return errors


def _asset_rel_and_kind(svg: Path) -> tuple[str, str]:
    if svg.is_relative_to(BUILD_DIAGRAMS_DIR):
        return f"art/diagrams/{svg.name}", "diagrams"
    return svg.relative_to(ASSETS_DIR).as_posix(), svg.parent.name


def _collect_asset_corpus(texts: dict[Path, str]) -> str:
    corpus = "\n".join(texts.values()) + "\n" + MKDOCS_YML.read_text(encoding="utf-8")
    for folder in (REPO_ROOT / "tools/docsgen/overrides", DOCS_DIR / "stylesheets"):
        if folder.exists():
            corpus += "\n".join(
                p.read_text(encoding="utf-8") for p in folder.rglob("*") if p.is_file()
            )
    return corpus


def check_assets(texts: dict[Path, str], *, build_diagrams: bool = True) -> list[str]:
    errors: list[str] = []
    if build_diagrams:
        build_generated_diagrams(BUILD_DIAGRAMS_DIR)
    else:
        build_bench_diagrams(BUILD_DIAGRAMS_DIR)
    committed_art = sorted(ART_DIR.rglob("*.svg")) if ART_DIR.exists() else []
    built_art = [p for p in generated_diagram_paths(BUILD_DIAGRAMS_DIR) if p.is_file()]
    art = [*committed_art, *built_art]
    for svg in art:
        errors += check_svg(svg)
    used_scenes = (
        {p.scene for p in PAGES if p.scene}
        | {a.scene for a in ACTS}
        | {a.scene for a in RENOVATION_ACTS}
    )
    used_avatars = {f"{c.key}-{e}.svg" for c in CAST for e in c.expressions}
    corpus = _collect_asset_corpus(texts)
    for svg in art:
        rel_asset, kind = _asset_rel_and_kind(svg)
        if kind == "cast" and svg.name in used_avatars:
            continue
        if kind == "scenes" and svg.stem in used_scenes:
            continue
        if f"assets/{rel_asset}" in corpus or svg.name in corpus:
            continue
        errors.append(f"{_rel(svg)} is not referenced anywhere")
    return errors


_RASTER_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico"})
_ALLOWED_RASTERS = frozenset({"assets/art/brand/social-card.png"})
_STEP_COMMENT_SKIP = frozenset({"setup", "main", "run"})
_NON_INTENT_PREFIXES = ("# =>", "# ruff:", "# ty:", "# noqa")


def _intent_comment_lines(src: str) -> set[int]:
    lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            text = tok.string.strip()
            if text.startswith("#") and not text.startswith(_NON_INTENT_PREFIXES):
                lines.add(tok.start[0])
    return lines


def check_example_intent_comments(examples_dir: Path | None = None) -> list[str]:
    """Ensure every exported Cookbook/Story step function has at least one `# <intent>` comment."""
    errors: list[str] = []
    examples = discover_examples(examples_dir) if examples_dir is not None else discover_examples()
    for ex in examples:
        src = ex.path.read_text(encoding="utf-8")
        comment_lines = _intent_comment_lines(src)
        tree = ast.parse(src, filename=str(ex.path))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_") or node.name in _STEP_COMMENT_SKIP:
                continue
            end = node.end_lineno or node.lineno
            if not any(node.lineno <= ln <= end for ln in comment_lines):
                errors.append(
                    f"{_rel(ex.path)}:{node.lineno}: step function {node.name!r} "
                    "must include at least one `# <intent>` comment"
                )
    return errors


def check_no_rasters(docs_dir: Path = DOCS_DIR, site_dir: Path | None = None) -> list[str]:
    """Fail if any raster image (.png/.jpg/.jpeg/.webp/.gif/.ico) exists in docs/ or site/."""
    errors: list[str] = []
    roots = [docs_dir]
    if site_dir is not None and site_dir.is_dir():
        roots.append(site_dir)
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*")):
            if (
                p.is_file()
                and p.suffix.lower() in _RASTER_EXTS
                and p.relative_to(root).as_posix() not in _ALLOWED_RASTERS
            ):
                errors.append(f"{_rel(p)}: raster asset forbidden (use SVG instead)")
    return errors


def check_act_chapter_markers(texts: dict[Path, str]) -> list[str]:
    """Verify every `docs/story/act<N>/index.md` chapter marker matches `story_acts.ACTS`."""
    errors: list[str] = []
    for act in ACTS:
        act_path = DOCS_DIR / "story" / f"act{act.number}" / "index.md"
        text = texts.get(act_path)
        if text is None:
            continue
        chapter_args = [r.arg for r in find_regions(text) if r.kind == "chapters"]
        expected = str(act.number)
        if chapter_args != [expected]:
            errors.append(
                f"{_rel(act_path)}: expected `<!-- dorm:chapters {expected} -->`, "
                f"found {chapter_args!r}"
            )
    return errors


def _check_prose_truth(src: Path, text: str) -> list[str]:
    rel = _rel(src)
    errors = check_stale_count_phrases(src, text)
    if rel.startswith(("docs/guide/", "docs/story/", "docs/migrations/", "docs/assimilation/")):
        errors += check_fenced_pgdorm_imports(src, text)
    return errors


def check_all(*, build_diagrams: bool = True) -> list[str]:
    if build_diagrams:
        build_generated_diagrams(BUILD_DIAGRAMS_DIR)
    else:
        build_bench_diagrams(BUILD_DIAGRAMS_DIR)
    errors = check_registry()
    texts = {
        src: expand_build_time_regions(src, src.read_text(encoding="utf-8"))
        for src in markdown_sources()
    }
    for src, text in texts.items():
        errors += check_markdown(src, text)
        errors += timeless_errors(src, text)
        errors += check_no_unlinked_python(src, text)
        errors += check_prose_api_names(src, text)
        errors += _check_prose_truth(src, text)
    errors += check_act_chapter_markers(texts)
    errors += check_assets(texts, build_diagrams=build_diagrams)
    errors += check_no_rasters()
    errors += check_token_contrast()
    errors += check_hazard_suggestions()
    errors += check_readme_prose()
    errors += check_competitor_positioning()
    errors += check_reference()
    errors += check_example_intent_comments()
    errors += check_unreferenced_public_api()
    if not errors:
        errors += check_freshness()
    return errors
