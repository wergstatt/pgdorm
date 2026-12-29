"""AST-backed tutorial usage index for reverse `"Used in:"` links and coverage reports."""

import ast
import re
from functools import cache
from pathlib import Path

from _compat import frozendict
from docsgen.examples import discover_examples
from docsgen.paths import DOCS_DIR, rel_link
from docsgen.reference_check import (
    EXPORT_MODULES,
    REFERENCE_DIR,
    collect_cli_surface,
    collect_public_exports,
    collect_reference_anchors,
)
from docsgen.regions import expand_build_time_regions
from docsgen.story import PAGES, Page, chapter_for_example

MAX_USED_IN_LINKS = 4

_SUBNS = frozenset({"enums", "errors", "fn", "types"})
# fmt: off
_BUILTIN_METHOD_NAMES = frozenset({
    "add", "clear", "close", "copy", "count", "delete", "format", "get", "index", "insert",
    "items", "join", "keys", "pop", "read", "remove", "replace", "select", "split", "union",
    "update", "values", "write",
})
# fmt: on
_CLI_INVOCATION_RE = re.compile(
    r"(?:^|[\s`\"'])(?:python\s+-m\s+)?pgdorm(?:\s+--[a-z0-9-]+(?:\s+[^\s`\"']+)?)*\s+"
    r"(?P<sub1>[a-z][a-z0-9-]+)(?:\s+(?P<sub2>[a-z][a-z0-9-]+))?"
)


def _page_label(page: Page) -> str:
    if page.chapter is None:
        if page.section == "Cookbook" and not page.path.endswith("index.md"):
            return f"Cookbook · {page.nav}"
        return page.nav
    prefix = "Renovations Ch." if page.path.startswith("migrations/") else "Ch."
    return f"{prefix} {page.chapter} — {page.nav}"


def _page_sort_key(page: Page) -> tuple[int, int, str]:
    if page.section == "The Story" and page.chapter is not None and page.path.startswith("story/"):
        return (0, page.chapter, page.path)
    if page.path.startswith("migrations/") and page.chapter is not None:
        return (1, page.chapter, page.path)
    if page.section == "Cookbook":
        return (2, 0, page.path)
    return (3 if page.section == "Get Started" else 4, 0, page.path)


def _sort_pages[K](mapping: dict[K, list[Page]]) -> frozendict[K, tuple[Page, ...]]:
    return frozendict(
        {k: tuple(sorted(dict.fromkeys(v), key=_page_sort_key)) for k, v in mapping.items()}
    )


def _record_import(stmt: ast.Import, aliases: dict[str, str]) -> None:
    for alias in stmt.names:
        if alias.name == "pgdorm" or alias.name.startswith("pgdorm."):
            aliases[alias.asname or alias.name] = alias.name


def _record_import_from(
    stmt: ast.ImportFrom, aliases: dict[str, str], direct: set[tuple[str, str]]
) -> None:
    mod = stmt.module or ""
    if mod != "pgdorm" and not mod.startswith("pgdorm."):
        return
    pkg = mod if mod in EXPORT_MODULES else "pgdorm"
    for alias in stmt.names:
        direct.add((pkg, alias.name))
        aliases[alias.asname or alias.name] = f"{pkg}:{alias.name}"


def _collect_import_aliases(tree: ast.Module) -> tuple[dict[str, str], set[tuple[str, str]]]:
    """Return `(alias -> pkg_name, direct (pkg_name, symbol) imports)`."""
    aliases: dict[str, str] = {}
    direct: set[tuple[str, str]] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            _record_import(stmt, aliases)
        elif isinstance(stmt, ast.ImportFrom):
            _record_import_from(stmt, aliases, direct)
    return aliases, direct


def _attr_chain(node: ast.Attribute) -> list[str] | None:
    parts = [node.attr]
    cur: ast.expr = node.value
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    return [cur.id, *reversed(parts)] if isinstance(cur, ast.Name) else None


def _record_attr_ref(
    node: ast.Attribute, aliases: dict[str, str], refs: set[tuple[str, str]]
) -> None:
    chain = _attr_chain(node)
    if not chain or chain[0] not in aliases:
        return
    target = aliases[chain[0]]
    if ":" in target:
        return
    pkg = target if target in EXPORT_MODULES else "pgdorm"
    refs.add((pkg, chain[1]))
    if len(chain) < 3 or chain[1] not in _SUBNS:
        return
    refs.add((pkg, chain[2]))
    if pkg == "pgdorm" and f"pgdorm.{chain[1]}" in EXPORT_MODULES:
        refs.add((f"pgdorm.{chain[1]}", chain[2]))
    if pkg == "pgdorm.migrate" and chain[1] == "enums":
        refs.add(("pgdorm.typing", chain[2]))


def _scan_example_ast(path: Path) -> tuple[set[tuple[str, str]], set[str]]:
    """Return `((pkg, symbol) refs, method/attr names)` from a single example script."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    aliases, refs = _collect_import_aliases(tree)
    methods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            _record_attr_ref(node, aliases, refs)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            methods.add(node.func.attr)
    return refs, methods


def _record_refs_for_page(
    path: Path,
    page: Page,
    exports: dict[str, set[str]],
    by_symbol: dict[tuple[str, str], list[Page]],
) -> None:
    refs, methods = _scan_example_ast(path)
    orm_methods = methods - _BUILTIN_METHOD_NAMES
    for pkg, syms in exports.items():
        for sym in syms:
            if (pkg, sym) in refs or (pkg == "pgdorm" and sym in orm_methods):
                by_symbol.setdefault((pkg, sym), []).append(page)


@cache
def build_symbol_usage_index() -> frozendict[tuple[str, str], tuple[Page, ...]]:
    """Map `(pkg, symbol)` to sorted tutorial `Page`s whose example uses that symbol."""
    exports = collect_public_exports()
    by_symbol: dict[tuple[str, str], list[Page]] = {}
    for ex in discover_examples():
        page = chapter_for_example(ex.slug)
        if page is not None:
            _record_refs_for_page(ex.path, page, exports, by_symbol)
    schema_page = next((p for p in PAGES if p.path == "reference/dormitory-schema.md"), None)
    if schema_page is not None:
        schema_dir = DOCS_DIR.parent / "examples" / "schema"
        for schema_file in sorted(schema_dir.glob("*.py")):
            _record_refs_for_page(schema_file, schema_page, exports, by_symbol)
    return _sort_pages(by_symbol)


def _is_run_cli_call(node: ast.Call) -> bool:
    fn = node.func
    return (isinstance(fn, ast.Name) and fn.id == "run_cli") or (
        isinstance(fn, ast.Attribute) and fn.attr == "run_cli"
    )


def _scan_example_cli_subcommands(path: Path, known: set[str]) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_run_cli_call(node) or not node.args:
            continue
        arg0 = node.args[0]
        if not isinstance(arg0, ast.List | ast.Tuple):
            continue
        strs = [
            elt.value
            for elt in arg0.elts
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
        ]
        for idx, tok in enumerate(strs):
            if idx + 1 < len(strs) and (pair := f"{tok} {strs[idx + 1]}") in known:
                found.add(pair)
            elif tok in known:
                found.add(tok)
    return found


def _scan_doc_cli_subcommands(text: str, subcommands: set[str]) -> set[str]:
    found: set[str] = set()
    for m in _CLI_INVOCATION_RE.finditer(text):
        sub1, sub2 = m.group("sub1"), m.group("sub2")
        if sub2 and (pair := f"{sub1} {sub2}") in subcommands:
            found.add(pair)
        elif sub1 in subcommands:
            found.add(sub1)
    return found


@cache
def build_cli_usage_index() -> frozendict[str, tuple[Page, ...]]:
    """Map each CLI subcommand to sorted tutorial/guide `Page`s that invoke it."""
    subcommands, _ = collect_cli_surface()
    by_sub: dict[str, list[Page]] = {}
    for ex in discover_examples():
        if (page := chapter_for_example(ex.slug)) is not None:
            for sub in _scan_example_cli_subcommands(ex.path, subcommands):
                by_sub.setdefault(sub, []).append(page)
    for page in PAGES:
        doc_path = DOCS_DIR / page.path
        if page.path.startswith("reference/") or not doc_path.is_file():
            continue
        raw = doc_path.read_text(encoding="utf-8")
        expanded = expand_build_time_regions(doc_path, raw)
        for sub in _scan_doc_cli_subcommands(expanded, subcommands):
            by_sub.setdefault(sub, []).append(page)
    return _sort_pages(by_sub)


def format_used_in_links(pages: tuple[Page, ...], *, src: Path) -> str:
    """Format up to `MAX_USED_IN_LINKS` reverse tutorial links plus `+K more`."""
    if not pages:
        return ""
    shown = pages[:MAX_USED_IN_LINKS]
    parts = [f"[{_page_label(p)}]({rel_link(src, DOCS_DIR / p.path)})" for p in shown]
    extra = len(pages) - len(shown)
    return "Used in: " + " · ".join(parts) + (f" · +{extra} more" if extra > 0 else "")


def render_symbol_used_in(pkg: str, symbol: str, *, src: Path) -> str:
    return format_used_in_links(build_symbol_usage_index().get((pkg, symbol), ()), src=src)


def render_cli_usage_region(ctx: object, region: object) -> str:
    """Render a `<!-- dorm:cli-usage <subcommand> -->` region for `docs/reference/cli.md`."""
    pos = getattr(region, "positional", ())
    if not pos:
        raise ValueError("dorm:cli-usage requires `<subcommand>` argument")
    subcmd = " ".join(str(p) for p in pos)
    pages = build_cli_usage_index().get(subcmd, ())
    return format_used_in_links(pages, src=getattr(ctx, "src", REFERENCE_DIR / "cli.md"))


UNREFERENCED_API_SECTIONS: tuple[str, ...] = (
    "pgdorm",
    "pgdorm.migrate",
    "pgdorm.testing",
    "cli",
)


def _base_name(expr: ast.expr) -> str | None:
    target = expr.value if isinstance(expr, ast.Subscript) else expr
    if isinstance(target, ast.Name):
        return target.id
    return target.attr if isinstance(target, ast.Attribute) else None


def _is_exception_or_type_alias(mod: str, sym: str) -> bool:
    """Return True for pure `Exception` subclasses and `type X = ...` aliases."""
    from docsgen.sig_sync import resolve_symbol  # noqa: PLC0415

    try:
        _, _, defs = resolve_symbol(mod, sym)
    except ValueError:
        return False
    first = defs[0]
    if isinstance(first, ast.TypeAlias):
        return True
    if not isinstance(first, ast.ClassDef):
        return False
    bases = {name for b in first.bases if (name := _base_name(b)) is not None}
    return any(b.endswith(("Error", "Exception")) for b in bases)


def collect_unreferenced_public_api() -> dict[str, tuple[str, ...]]:
    """Return sorted unreferenced public symbols per package (excluding `pgdorm.typing`) + CLI."""
    exports = collect_public_exports()
    usage = build_symbol_usage_index()
    out: dict[str, tuple[str, ...]] = {}
    root_mods = ("pgdorm", "pgdorm.fn", "pgdorm.types")
    root_unref: list[str] = []
    for sub in root_mods:
        for s in sorted(exports.get(sub, ())):
            if not any(
                (cand, s) in usage for cand in (*root_mods, "pgdorm.typing", "pgdorm.testing")
            ) and not _is_exception_or_type_alias(sub, s):
                root_unref.append(s)
    out["pgdorm"] = tuple(sorted(set(root_unref)))
    for mod in ("pgdorm.migrate", "pgdorm.testing"):
        syms = sorted(exports.get(mod, ()))
        out[mod] = tuple(
            s
            for s in syms
            if not any((cand, s) in usage for cand in (mod, "pgdorm.typing", "pgdorm.testing"))
            and not _is_exception_or_type_alias(mod, s)
        )
    cli_subs, _ = collect_cli_surface()
    cli_usage = build_cli_usage_index()
    out["cli"] = tuple(sorted(s for s in cli_subs if s not in cli_usage))
    return out


def format_coverage_report() -> str:
    """Return a human-readable report of documented/used vs unreferenced public symbols."""
    exports, anchors = collect_public_exports(), collect_reference_anchors(REFERENCE_DIR)
    usage = build_symbol_usage_index()
    lines = ["Reference & Tutorial Coverage Report", "=" * 36]
    total_syms = total_doc = total_used = 0
    for mod in EXPORT_MODULES:
        syms = sorted(exports.get(mod, ()))
        doc_n = sum(1 for s in syms if s in anchors)
        used = [s for s in syms if (mod, s) in usage]
        unused = [s for s in syms if (mod, s) not in usage]
        total_syms, total_doc, total_used = (
            total_syms + len(syms),
            total_doc + doc_n,
            total_used + len(used),
        )
        pct = (100.0 * len(used) / len(syms)) if syms else 100.0
        lines.append(
            f"\n{mod}: {len(syms)} exported | {doc_n} documented | "
            f"{len(used)} used in tutorials ({pct:.1f}%)"
        )
        if unused:
            lines.append("  Unreferenced: " + ", ".join(unused))
    cli_subs, _ = collect_cli_surface()
    cli_unused = sorted(s for s in cli_subs if s not in build_cli_usage_index())
    lines.append(
        f"\nCLI subcommands: {len(cli_subs)} total | "
        f"{len(cli_subs) - len(cli_unused)} used in tutorials/guides"
    )
    if cli_unused:
        lines.append("  Unreferenced: " + ", ".join(cli_unused))
    overall = (100.0 * total_used / total_syms) if total_syms else 100.0
    lines.append(
        f"\nTotal: {total_syms} exported | {total_doc} documented | "
        f"{total_used} used in tutorials ({overall:.1f}%)"
    )
    return "\n".join(lines)
