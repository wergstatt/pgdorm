import math
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from html import escape
from pathlib import Path

from _compat import frozendict
from archmap.paths import DIAGRAMS_DIR, REPO_ROOT

LOC_CHART_SVG = DIAGRAMS_DIR / "codebase_loc.svg"

_SKIP_DIRS = frozenset(
    {
        ".cache",
        ".codegraph",
        ".complexipy_cache",
        ".git",
        ".grimp_cache",
        ".hypothesis",
        ".idea",
        ".import_linter_cache",
        ".jj",
        ".mypy_cache",
        ".pytest_cache",
        ".research",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "htmlcov",
        "node_modules",
        "site",
        "site-check",
        "target",
        "upstream",
    }
)
_SCAN_TOP_DIRS = ("bench", "crates", "docs", "examples", "python", "tests", "tools")
_TEXT_SUFFIXES = frozenset(
    {".py", ".pyi", ".rs", ".md", ".sql", ".ambr", ".toml", ".txt", ".css", ".js", ".html"}
)
_CFG_TEST_RE = re.compile(r"#\[cfg\([^)]*\btest\b[^)]*\)\]")

_FONT_MONO = '"JetBrains Mono",ui-monospace,Menlo,monospace'
_FONT_SANS = '"Source Sans 3",system-ui,-apple-system,"Segoe UI",sans-serif'

# Fixed slice order and distinct shades per category highlight the Rust vs Python split
# and surface SQL branch coverage across both languages and the test suite.
_COLORS: frozendict[str, str] = frozendict(
    {
        "Rust": "#a93f26",
        "Python": "#1e508c",
        "Tests": "#146352",
        "Docs & Examples": "#c88a1e",
        "Tools & Bench": "#61564c",
    }
)
_SLICES: frozendict[str, tuple[tuple[str, str], ...]] = frozendict(
    {
        "Rust": (
            ("SQL & DDL compiler", "#9a3412"),
            ("Wire protocol & Arrow", "#c2410c"),
            ("SQL branch coverage", "#ea580c"),
            ("Schema IR & ERD", "#f97316"),
            ("PyO3 FFI bridge", "#fb923c"),
        ),
        "Python": (
            ("Schema migrations & assimilation", "#28339e"),
            ("Models, types & routines", "#3b4bdb"),
            ("Typed query builder", "#5b6cf0"),
            ("Pools, pipelines & runtime", "#7c3aed"),
            ("SQL coverage & testing", "#a855f7"),
        ),
        "Tests": (
            ("ORM & runtime tests", "#0a7562"),
            ("Migration tests", "#0f9d84"),
            ("SQL branch coverage tests", "#14b8a6"),
            ("Rust crate tests", "#065f46"),
            ("Architecture & support", "#5eead4"),
            ("Real-app cases", "#2dd4bf"),
        ),
        "Docs & Examples": (
            ("Documentation", "#d97706"),
            ("Executable examples & wire SQL", "#f59e0b"),
        ),
        "Tools & Bench": (
            ("Docsgen, archmap & CI tools", "#64748b"),
            ("ORM benchmark suite", "#94a3b8"),
        ),
    }
)
_MIGRATION_TEST_DIRS = frozenset({"migrate", "migrations"})
_PROD_CATEGORIES = frozenset({"Rust", "Python"})
_RUST_CRATE_LABELS: frozendict[str, str] = frozendict(
    {
        "pgdorm-compiler": "SQL & DDL compiler",
        "pgdorm-erd": "Schema IR & ERD",
        "pgdorm-wire": "Wire protocol & Arrow",
        "pgdorm-ir": "Schema IR & ERD",
        "pgdorm-py": "PyO3 FFI bridge",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class Slice:
    label: str
    sloc: int
    color: str


@dataclass(frozen=True, kw_only=True, slots=True)
class Category:
    name: str
    color: str
    slices: tuple[Slice, ...]

    @property
    def sloc(self) -> int:
        return sum(s.sloc for s in self.slices)


def _step_rust_line(
    line: str, in_test: bool, pending_cfg: bool, depth: int
) -> tuple[bool, bool, bool, int]:
    """Return `(is_test_line, in_test, pending_cfg, depth)` for a non-blank Rust line."""
    if in_test:
        depth += line.count("{") - line.count("}")
        return True, depth > 0, False, depth
    if _CFG_TEST_RE.search(line):
        if "{" in line:
            depth = line.count("{") - line.count("}")
            return True, depth > 0, False, depth
        return True, False, True, depth
    if pending_cfg:
        if "{" in line:
            depth = line.count("{") - line.count("}")
            return True, depth > 0, False, depth
        return True, False, ";" not in line, depth
    return False, False, False, depth


def split_rust_sloc(text: str) -> tuple[int, int]:
    """Split a Rust source file into `(prod_sloc, test_sloc)` by tracking `#[cfg(test)]` blocks."""
    prod = 0
    test = 0
    in_test = False
    pending_cfg = False
    depth = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        is_test, in_test, pending_cfg, depth = _step_rust_line(line, in_test, pending_cfg, depth)
        if is_test:
            test += 1
        else:
            prod += 1
    return prod, test


def _count_sloc(path: Path) -> int:
    text = path.read_text(encoding="utf-8", errors="ignore")
    suffix = path.suffix
    total = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if suffix in {".py", ".pyi", ".toml"} and line.startswith("#"):
            continue
        if suffix == ".rs" and line.startswith("//"):
            continue
        if suffix == ".sql" and line.startswith("--"):
            continue
        total += 1
    return total


def _add(buckets: dict[tuple[str, str], int], cat: str, label: str, n: int) -> None:
    if n > 0:
        buckets[(cat, label)] = buckets.get((cat, label), 0) + n


_SIMPLE_TOP_BUCKETS: frozendict[str, tuple[str, str]] = frozendict(
    {
        "docs": ("Docs & Examples", "Documentation"),
        "examples": ("Docs & Examples", "Executable examples & wire SQL"),
        "tools": ("Tools & Bench", "Docsgen, archmap & CI tools"),
        "bench": ("Tools & Bench", "ORM benchmark suite"),
    }
)


def _is_sql_cov_test_path(rel_parts: tuple[str, ...]) -> bool:
    return any("sql_coverage" in part or "sql_branch_coverage" in part for part in rel_parts)


def rust_label(rel_parts: tuple[str, ...]) -> str:
    """Bucket a Rust `crates/<crate>/src/...` file into its functional slice."""
    crate = rel_parts[1] if len(rel_parts) > 1 else ""
    sub = rel_parts[3:] if len(rel_parts) > 3 else ()
    if (
        (crate == "pgdorm-compiler" and "coverage" in sub)
        or (crate == "pgdorm-wire" and sub == ("conn", "probe.rs"))
        or (crate == "pgdorm-py" and sub == ("query", "coverage.rs"))
    ):
        return "SQL branch coverage"
    return _RUST_CRATE_LABELS.get(crate, "SQL & DDL compiler")


def _classify_rust(
    path: Path, rel_parts: tuple[str, ...], buckets: dict[tuple[str, str], int]
) -> None:
    if "tests" in rel_parts:
        label = (
            "SQL branch coverage tests" if _is_sql_cov_test_path(rel_parts) else "Rust crate tests"
        )
        _add(buckets, "Tests", label, _count_sloc(path))
        return
    prod, tst = split_rust_sloc(path.read_text(encoding="utf-8", errors="ignore"))
    _add(buckets, "Rust", rust_label(rel_parts), prod)
    _add(buckets, "Tests", "Rust crate tests", tst)


_PYTHON_SUB_LABELS: frozendict[str, str] = frozendict(
    {
        "migrate": "Schema migrations & assimilation",
        "query": "Typed query builder",
        "testing": "SQL coverage & testing",
    }
)


def python_label(rel_parts: tuple[str, ...]) -> str:
    """Bucket a `python/...` file into migrations, query, runtime, coverage/testing, or models."""
    if len(rel_parts) >= 2 and rel_parts[1] == "_pgdorm_pytest":
        return "SQL coverage & testing"
    sub = rel_parts[2] if len(rel_parts) >= 3 and rel_parts[1] == "pgdorm" else ""
    if sub == "runtime":
        if "_sql_cov" in rel_parts or rel_parts[-1].startswith(("_sql_cov", "_wire_proxy")):
            return "SQL coverage & testing"
        return "Pools, pipelines & runtime"
    return _PYTHON_SUB_LABELS.get(sub, "Models, types & routines")


def tests_label(rel_parts: tuple[str, ...]) -> str:
    """Bucket a `tests/...` path into ORM, migration, SQL coverage, case, or support tests."""
    if _is_sql_cov_test_path(rel_parts):
        return "SQL branch coverage tests"
    sub = rel_parts[1] if len(rel_parts) > 2 else ""
    if sub == "cases":
        return "Real-app cases"
    if sub in {"unit", "integration"}:
        area = rel_parts[2] if len(rel_parts) > 3 else ""
        return "Migration tests" if area in _MIGRATION_TEST_DIRS else "ORM & runtime tests"
    return "Architecture & support"


def _classify_path(
    path: Path, rel_parts: tuple[str, ...], buckets: dict[tuple[str, str], int]
) -> None:
    top = rel_parts[0]
    if top == "crates" and path.suffix == ".rs":
        _classify_rust(path, rel_parts, buckets)
        return
    sloc = _count_sloc(path)
    if top == "python":
        _add(buckets, "Python", python_label(rel_parts), sloc)
    elif top == "tests":
        _add(buckets, "Tests", tests_label(rel_parts), sloc)
    elif top in _SIMPLE_TOP_BUCKETS:
        cat, label = _SIMPLE_TOP_BUCKETS[top]
        _add(buckets, cat, label, sloc)


def _walk_top_dir(root: Path, top_dir: Path) -> Iterator[tuple[Path, tuple[str, ...]]]:
    for dirpath, dirnames, filenames in os.walk(top_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        rel_dir = Path(dirpath).relative_to(root).parts
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix in _TEXT_SUFFIXES and path.is_file():
                yield path, (*rel_dir, name)


def _iter_source_files(root: Path) -> Iterator[tuple[Path, tuple[str, ...]]]:
    for top in _SCAN_TOP_DIRS:
        top_dir = root / top
        if top_dir.is_dir():
            yield from _walk_top_dir(root, top_dir)


def collect_categories(root: Path = REPO_ROOT) -> tuple[Category, ...]:
    buckets: dict[tuple[str, str], int] = {}
    for path, rel_parts in _iter_source_files(root):
        _classify_path(path, rel_parts, buckets)

    categories: list[Category] = []
    for name, slice_specs in _SLICES.items():
        slices = tuple(
            Slice(label=label, sloc=buckets[(name, label)], color=color)
            for label, color in slice_specs
            if buckets.get((name, label), 0) > 0
        )
        if slices:
            categories.append(Category(name=name, color=_COLORS[name], slices=slices))
    return tuple(categories)


def _arc_path(cx: float, cy: float, r_in: float, r_out: float, a0: float, a1: float) -> str:
    # Clamp near-full circles to avoid degenerate SVG arcs.
    span = min(a1 - a0, 2 * math.pi - 1e-4)
    a1 = a0 + span
    large = 1 if span > math.pi else 0
    x0_out, y0_out = cx + r_out * math.cos(a0), cy + r_out * math.sin(a0)
    x1_out, y1_out = cx + r_out * math.cos(a1), cy + r_out * math.sin(a1)
    x1_in, y1_in = cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)
    x0_in, y0_in = cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)
    return (
        f"M {x0_out:.2f} {y0_out:.2f} "
        f"A {r_out:.2f} {r_out:.2f} 0 {large} 1 {x1_out:.2f} {y1_out:.2f} "
        f"L {x1_in:.2f} {y1_in:.2f} "
        f"A {r_in:.2f} {r_in:.2f} 0 {large} 0 {x0_in:.2f} {y0_in:.2f} Z"
    )


def _fmt_k(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _render_rings(categories: tuple[Category, ...], total: int, cx: float, cy: float) -> list[str]:
    out: list[str] = []
    angle = -math.pi / 2
    for cat in categories:
        cat_span = 2 * math.pi * (cat.sloc / total)
        cat_end = angle + cat_span
        d_in = _arc_path(cx, cy, 74, 128, angle, cat_end)
        pct = 100.0 * cat.sloc / total
        out.append(
            f'<path d="{d_in}" fill="{cat.color}" class="ring">'
            f"<title>{escape(cat.name)}: {cat.sloc:,} SLOC ({pct:.1f}%)</title></path>"
        )
        if cat_span > 0.35:
            mid = (angle + cat_end) / 2
            lx, ly = cx + 101 * math.cos(mid), cy + 101 * math.sin(mid)
            out.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" '
                f'dominant-baseline="central" class="ring-lbl">{pct:.0f}%</text>'
            )
        sub_angle = angle
        for sl in cat.slices:
            sub_span = 2 * math.pi * (sl.sloc / total)
            sub_end = sub_angle + sub_span
            d_out = _arc_path(cx, cy, 132, 186, sub_angle, sub_end)
            spct = 100.0 * sl.sloc / total
            out.append(
                f'<path d="{d_out}" fill="{sl.color}" class="ring">'
                f"<title>{escape(sl.label)}: {sl.sloc:,} SLOC ({spct:.1f}%)</title></path>"
            )
            sub_angle = sub_end
        angle = cat_end
    return out


def _render_legend(
    categories: tuple[Category, ...], total: int, x0: float
) -> tuple[list[str], float]:
    out: list[str] = []
    y = 44.0
    last_text_y = y
    for cat in categories:
        pct = 100.0 * cat.sloc / total
        out.append(
            f'<rect x="{x0:.0f}" y="{y - 10:.1f}" width="12" height="12" '
            f'rx="3" fill="{cat.color}"/>'
        )
        out.append(
            f'<text x="{x0 + 18:.0f}" y="{y:.1f}" class="cat-lbl">'
            f"{escape(cat.name)} — {_fmt_k(cat.sloc)} ({pct:.1f}%)</text>"
        )
        last_text_y = y
        y += 20.0
        for sl in cat.slices:
            spct = 100.0 * sl.sloc / total
            out.append(
                f'<rect x="{x0 + 18:.0f}" y="{y - 8:.1f}" width="8" height="8" '
                f'rx="2" fill="{sl.color}"/>'
            )
            out.append(
                f'<text x="{x0 + 32:.0f}" y="{y:.1f}" class="sub-lbl">{escape(sl.label)}</text>'
            )
            out.append(
                f'<text x="{x0 + 395:.0f}" y="{y:.1f}" text-anchor="end" class="sub-num">'
                f"{sl.sloc:,} ({spct:.1f}%)</text>"
            )
            last_text_y = y
            y += 16.5
        y += 8.0
    return out, last_text_y


def render_svg(categories: tuple[Category, ...]) -> str:
    total = sum(c.sloc for c in categories)
    prod_sloc = sum(c.sloc for c in categories if c.name in _PROD_CATEGORIES)
    non_prod_pct = 100.0 * (total - prod_sloc) / total if total else 0.0
    legend_lines, legend_bottom = _render_legend(categories, total, 435.0)
    height = max(430, math.ceil(legend_bottom + 24))
    cx, cy = 210.0, height / 2
    css = (
        f".loc-bg{{fill:var(--dorm-d-bg,#fffdf8)}}"
        f".ring{{stroke:var(--dorm-d-bg,#fffdf8);stroke-width:1.5}}"
        f".ring-lbl{{font-family:{_FONT_SANS};font-size:12px;font-weight:700;fill:#fffdf8}}"
        f".kpi-big{{font-family:{_FONT_MONO};font-size:22px;font-weight:700;fill:var(--dorm-d-ink,#1e1915)}}"
        f".kpi-sub{{font-family:{_FONT_SANS};font-size:11px;fill:var(--dorm-d-muted,#61564c)}}"
        f".cat-lbl{{font-family:{_FONT_SANS};font-size:13px;font-weight:700;fill:var(--dorm-d-ink,#1e1915)}}"
        f".sub-lbl{{font-family:{_FONT_MONO};font-size:11px;fill:var(--dorm-d-muted,#61564c)}}"
        f".sub-num{{font-family:{_FONT_MONO};font-size:11px;fill:var(--dorm-d-ink,#1e1915)}}"
        "@media (prefers-color-scheme: dark){svg{"
        "--dorm-d-bg:#1f1b18;--dorm-d-ink:#f5efe4;--dorm-d-muted:#a69b8d}}"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 860 {height}" role="img" '
        'aria-label="pgdorm codebase SLOC breakdown" style="max-width:860px;margin-inline:auto">',
        f"<style>{css}</style>",
        f'<rect width="860" height="{height}" rx="12" class="loc-bg"/>',
        *_render_rings(categories, total, cx, cy),
        f'<text x="{cx:.0f}" y="{cy - 8:.0f}" text-anchor="middle" '
        f'class="kpi-big">{_fmt_k(total)}</text>',
        f'<text x="{cx:.0f}" y="{cy + 12:.0f}" text-anchor="middle" '
        'class="kpi-sub">SLOC total</text>',
        f'<text x="{cx:.0f}" y="{cy + 28:.0f}" text-anchor="middle" class="kpi-sub">'
        f"{non_prod_pct:.0f}% tests, docs &amp; tools</text>",
        *legend_lines,
        "</svg>\n",
    ]
    return "\n".join(parts)


def write_loc_chart(root: Path = REPO_ROOT, dest: Path = LOC_CHART_SVG) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(render_svg(collect_categories(root)), encoding="utf-8")
    return dest
