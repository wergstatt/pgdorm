import ast
import re
from html import escape
from pathlib import Path

import pytest

from pgdorm.testing import write_or_check_readme

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "python" / "pgdorm"
TESTS_ROOT = REPO_ROOT / "tests"
ALLOWED_TEST_PGDORM_IMPORTS = frozenset(
    {
        "pgdorm",
        "pgdorm.model",
        "pgdorm.query",
        "pgdorm.runtime",
        "pgdorm.migrate",
        "pgdorm.typing",
        "pgdorm.testing",
    }
)

# Strict bottom-up layer order for `python/pgdorm/`.
# Cross-package imports must only point strictly downward to a subpackage's `__init__` facade.
SUBPACKAGES = ("model", "query", "runtime", "migrate")
PKG_LAYERS = ("_pgdorm", *SUBPACKAGES, "typing", "pgdorm", "testing")
LAYER_RANK = {name: i for i, name in enumerate(PKG_LAYERS)}

_SVG_CSS = """\
      .bg { fill: #f8fafc; }
      .panel { fill: #ffffff; stroke: #cbd5e1; stroke-width: 1.25; }
      .panel-hdr { fill: #1e293b; }
      .panel-title { font: 600 13px -apple-system, BlinkMacSystemFont, sans-serif; fill: #f8fafc; }
      .panel-sub { font: 400 11px ui-monospace, Menlo, monospace; fill: #94a3b8; }
      .dag-node { fill: #f0f9ff; stroke: #0284c7; stroke-width: 1.2; }
      .dag-facade { fill: #eef2ff; stroke: #4f46e5; stroke-width: 1.5; }
      .dag-rust { fill: #fef3c7; stroke: #d97706; stroke-width: 1.4; }
      .dag-lbl { font: 500 11px ui-monospace, Menlo, monospace; fill: #0f172a; }
      .mod-node { fill: #ffffff; stroke: #94a3b8; stroke-width: 1.1; }
      .mod-lbl { font: 500 10px ui-monospace, Menlo, monospace; fill: #0f172a; }
      .edge { fill: none; stroke: #94a3b8; stroke-width: 1.2; }
      .edge-facade { fill: none; stroke: #a5b4fc; stroke-width: 1.1; stroke-dasharray: 4 3; }
      .edge-local { fill: none; stroke: #94a3b8; stroke-width: 1.1; }
      .tcard { fill: #f8fafc; stroke: #cbd5e1; stroke-width: 1; }
      .tcard-hdr { fill: #334155; }
      .tcard-title { font: 600 11.5px ui-monospace, Menlo, monospace; fill: #f8fafc; }
      .tcard-sub { font: 400 9.5px ui-monospace, Menlo, monospace; fill: #cbd5e1; }
      .tfile { font: 400 10.5px ui-monospace, Menlo, monospace; fill: #1e293b; }
      .tbadge { font: 700 8.5px -apple-system, BlinkMacSystemFont, sans-serif; }"""


def _module_name(path: Path, root: Path, prefix: str) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([prefix, *parts]) if parts else prefix


def _package_of(mod: str) -> str:
    return mod.rsplit(".", 1)[0] if "." in mod else mod


def _layer_of(mod: str) -> str:
    if mod == "pgdorm":
        return "pgdorm"
    parts = mod.split(".")
    if len(parts) >= 2 and parts[0] == "pgdorm":
        return parts[1]
    return mod


def _parse_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
    return sorted(found)


def _collect_pkg_dag() -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for p in sorted(PKG_ROOT.rglob("*.py")):
        mod = _module_name(p, PKG_ROOT, "pgdorm")
        imps = [m for m in _parse_imports(p) if m == "pgdorm" or m.startswith("pgdorm.")]
        graph[mod] = sorted(set(imps))
    return graph


def _collect_tests_graph() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    internal: dict[str, list[str]] = {}
    pgdorm_refs: dict[str, list[str]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        mod = _module_name(p, TESTS_ROOT, "tests")
        imps = _parse_imports(p)
        internal[mod] = sorted({m for m in imps if m.startswith("tests")})
        pgdorm_refs[mod] = sorted({m for m in imps if m == "pgdorm" or m.startswith("pgdorm.")})
    return internal, pgdorm_refs


def _find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    visited: set[str] = set()
    active: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(node: str, trail: list[str]) -> None:
        visited.add(node)
        active.add(node)
        for dep in graph.get(node, ()):
            if dep in active:
                cycles.append([*trail[trail.index(dep) :], dep])
            elif dep in graph and dep not in visited:
                dfs(dep, [*trail, dep])
        active.remove(node)

    for node in sorted(graph):
        if node not in visited:
            dfs(node, [node])
    return cycles


def _compute_dag_layers(graph: dict[str, list[str]]) -> list[list[str]]:
    all_nodes = set(graph) | {d for deps in graph.values() for d in deps}
    memo: dict[str, int] = {}

    def depth(n: str) -> int:
        if n in memo:
            return memo[n]
        deps = [d for d in graph.get(n, ()) if d in all_nodes and d != n]
        memo[n] = 0 if not deps else 1 + max(depth(d) for d in deps)
        return memo[n]

    by_layer: dict[int, list[str]] = {}
    for n in sorted(all_nodes):
        by_layer.setdefault(depth(n), []).append(n)
    return [sorted(by_layer[k]) for k in sorted(by_layer)]


def _rounded_top_path(x: int, y: int, w: int, h: int, r: int) -> str:
    return (
        f"M {x + r} {y} h {w - 2 * r} a {r} {r} 0 0 1 {r} {r} "
        f"v {h - r} h {-w} v {-(h - r)} a {r} {r} 0 0 1 {r} {-r} z"
    )


def _package_edges(pkg_dag: dict[str, list[str]]) -> dict[str, list[str]]:
    edges: dict[str, set[str]] = {layer: set() for layer in PKG_LAYERS}
    for mod, deps in pkg_dag.items():
        src_layer = _layer_of(mod)
        for dep in deps:
            dst_layer = _layer_of(dep)
            if src_layer != dst_layer:
                edges.setdefault(src_layer, set()).add(dst_layer)
    return {k: sorted(v, key=lambda n: LAYER_RANK.get(n, 99)) for k, v in edges.items()}


def _subpackage_internal_dag(pkg_dag: dict[str, list[str]], subpkg: str) -> dict[str, list[str]]:
    prefix = f"pgdorm.{subpkg}."
    return {
        mod.removeprefix(prefix): [d.removeprefix(prefix) for d in deps if d.startswith(prefix)]
        for mod, deps in sorted(pkg_dag.items())
        if mod.startswith(prefix)
    }


def _render_imports_svg(
    pkg_dag: dict[str, list[str]],
    tests_internal: dict[str, list[str]],
) -> str:
    pad = 24
    groups: dict[str, list[str]] = {}
    for mod in sorted(tests_internal):
        groups.setdefault(_package_of(mod), []).append(mod)
    group_keys = sorted(groups)
    card_w, cols_per_row, card_gap_x, card_gap_y = 228, 4, 20, 18
    card_heights = [32 + len(groups[g]) * 22 + 10 for g in group_keys]
    row_hs = [
        max(card_heights[i : i + cols_per_row]) for i in range(0, len(group_keys), cols_per_row)
    ]
    total_w = pad * 2 + cols_per_row * card_w + (cols_per_row - 1) * card_gap_x
    pw = total_w - pad * 2

    # Compute Panel 1 geometry: top Package Spine + 3 side-by-side Subpackage Cards.
    sub_dags = {s: _subpackage_internal_dag(pkg_dag, s) for s in SUBPACKAGES}
    sub_layers = {s: _compute_dag_layers(sub_dags[s]) for s in SUBPACKAGES}
    max_sub_depth = max(len(ls) for ls in sub_layers.values())
    mod_h, mod_gap_y = 24, 16
    sub_card_h = 26 + 16 + max_sub_depth * mod_h + max(0, max_sub_depth - 1) * mod_gap_y + 16
    spine_h = 158
    p1_h = 32 + spine_h + sub_card_h + 20
    p2_h = 44 + sum(row_hs) + max(0, len(row_hs) - 1) * card_gap_y + 20
    total_h = pad + p1_h + 24 + p2_h + pad

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" '
        f'width="{total_w}" height="{total_h}" role="img" '
        'aria-label="pgdorm Import Architecture">',
        "  <defs>",
        '    <marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="6" markerHeight="6" orient="auto">',
        '      <path d="M 0 1 L 7 4 L 0 7 z" fill="#94a3b8"/>',
        "    </marker>",
        '    <marker id="arr-f" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="5.5" markerHeight="5.5" orient="auto">',
        '      <path d="M 0 1 L 7 4 L 0 7 z" fill="#a5b4fc"/>',
        "    </marker>",
        "    <style>",
        _SVG_CSS,
        "    </style>",
        "  </defs>",
        f'  <rect class="bg" x="0" y="0" width="{total_w}" height="{total_h}" rx="12"/>',
    ]

    # Panel 1: python/pgdorm Layered Subpackage Architecture
    y1 = pad
    p1_hdr = _rounded_top_path(pad, y1, pw, 32, 10)
    pkg_edges = _package_edges(pkg_dag)
    non_facade_edges = sum(len(v) for k, v in pkg_edges.items() if k != "pgdorm")
    lines.extend(
        [
            f'  <rect class="panel" x="{pad}" y="{y1}" width="{pw}" height="{p1_h}" rx="10"/>',
            f'  <path class="panel-hdr" d="{p1_hdr}"/>',
            f'  <text class="panel-title" x="{pad + 14}" y="{y1 + 17}" '
            'dominant-baseline="central">'
            "python/pgdorm — Layered Subpackages (facade-only · 0 cycles)</text>",
            f'  <text class="panel-sub" x="{pad + pw - 14}" y="{y1 + 17}" text-anchor="end" '
            f'dominant-baseline="central">'
            f"{len(SUBPACKAGES)} subpackages · {non_facade_edges} layer edges · "
            f"{len(pkg_dag)} modules</text>",
        ]
    )

    # Strip A: N-node Package Spine (left = leaf Rust core, right = public testing harness)
    spine_w, spine_bh, spine_gap = 92, 28, 22
    spine_total_w = len(PKG_LAYERS) * spine_w + (len(PKG_LAYERS) - 1) * spine_gap
    spine_x0 = pad + (pw - spine_total_w) // 2
    spine_y = y1 + 32 + 64
    spine_pos: dict[str, tuple[int, int]] = {}
    for idx, layer in enumerate(PKG_LAYERS):
        spine_pos[layer] = (spine_x0 + idx * (spine_w + spine_gap), spine_y)

    # Draw inter-package arrows: adjacent straight, core skips arc above, facade skips arc below
    for src, dsts in pkg_edges.items():
        si = LAYER_RANK[src]
        sx0, sy0 = spine_pos[src]
        for dst in dsts:
            di = LAYER_RANK[dst]
            dx0, _ = spine_pos[dst]
            span = abs(si - di)
            if span == 1:
                x1, y_mid = sx0, sy0 + spine_bh // 2
                x2 = dx0 + spine_w
                lines.append(
                    f'  <path class="edge" d="M {x1} {y_mid} L {x2} {y_mid}" '
                    'marker-end="url(#arr)"/>'
                )
            elif src in ("pgdorm", "typing"):
                # Public facade fan-out arches neatly below the spine.
                x1 = sx0 + spine_w // 2 - (span - 2) * 8
                x2 = dx0 + spine_w // 2 + 8
                y_bot = sy0 + spine_bh
                cy = y_bot + 16 + span * 10
                lines.append(
                    f'  <path class="edge-facade" d="M {x1} {y_bot} C {x1} {cy}, '
                    f'{x2} {cy}, {x2} {y_bot}" marker-end="url(#arr-f)"/>'
                )
            else:
                x1 = sx0 + spine_w // 2 - (span - 2) * 8
                x2 = dx0 + spine_w // 2 + (si - 1) * 6
                y_top = sy0
                cy = y_top - (16 + span * 10)
                lines.append(
                    f'  <path class="edge" d="M {x1} {y_top} C {x1} {cy}, '
                    f'{x2} {cy}, {x2} {y_top}" marker-end="url(#arr)"/>'
                )

    for layer in PKG_LAYERS:
        nx, ny = spine_pos[layer]
        cls_name = (
            "dag-rust"
            if layer == "_pgdorm"
            else ("dag-facade" if layer in ("typing", "pgdorm", "testing") else "dag-node")
        )
        lines.append(
            f'  <rect class="{cls_name}" x="{nx}" y="{ny}" '
            f'width="{spine_w}" height="{spine_bh}" rx="6"/>'
        )
        lines.append(
            f'  <text class="dag-lbl" x="{nx + spine_w // 2}" y="{ny + spine_bh // 2}" '
            f'text-anchor="middle" dominant-baseline="central">{escape(layer)}</text>'
        )

    # Strip B: 3 Subpackage Cards showing internal `_*.py` sibling DAGs (top = high, bottom = leaf)
    sub_gap = 18
    sub_card_w = (pw - 32 - sub_gap * (len(SUBPACKAGES) - 1)) // len(SUBPACKAGES)
    sub_x0 = pad + 16
    sub_y0 = y1 + 32 + spine_h
    for si, subpkg in enumerate(SUBPACKAGES):
        cx = sub_x0 + si * (sub_card_w + sub_gap)
        cy = sub_y0
        sd = sub_dags[subpkg]
        layers = list(reversed(sub_layers[subpkg]))  # high at top -> leaf at bottom
        n_edges = sum(len(v) for v in sd.values())
        hdr = _rounded_top_path(cx, cy, sub_card_w, 26, 7)
        lines.extend(
            [
                f'  <rect class="tcard" x="{cx}" y="{cy}" '
                f'width="{sub_card_w}" height="{sub_card_h}" rx="7"/>',
                f'  <path class="tcard-hdr" d="{hdr}"/>',
                f'  <text class="tcard-title" x="{cx + 10}" y="{cy + 14}" '
                f'dominant-baseline="central">pgdorm.{escape(subpkg)}/</text>',
                f'  <text class="tcard-sub" x="{cx + sub_card_w - 10}" y="{cy + 14}" '
                f'text-anchor="end" dominant-baseline="central">'
                f"{len(sd)} files · {n_edges} edges</text>",
            ]
        )

        mod_w = min(104, max(72, (sub_card_w - 28) // max(1, max(len(r) for r in layers)) - 10))
        mod_gap_x = 10
        inner_h = len(layers) * mod_h + max(0, len(layers) - 1) * mod_gap_y
        start_y = cy + 26 + ((sub_card_h - 26) - inner_h) // 2
        mpos: dict[str, tuple[int, int]] = {}
        mlayer: dict[str, int] = {}
        for li, row in enumerate(layers):
            row_w = len(row) * mod_w + max(0, len(row) - 1) * mod_gap_x
            rx0 = cx + (sub_card_w - row_w) // 2
            ry = start_y + li * (mod_h + mod_gap_y)
            for ri, m in enumerate(row):
                mpos[m] = (rx0 + ri * (mod_w + mod_gap_x), ry)
                mlayer[m] = li

        skip_idx = 0
        for src, dsts in sorted(sd.items()):
            sx, sy = mpos[src]
            for dst in dsts:
                if dst not in mpos:
                    continue
                dx, dy = mpos[dst]
                row_span = mlayer[dst] - mlayer[src]
                if row_span == 1:
                    x1, y_s = sx + mod_w // 2, sy + mod_h
                    x2, y_d = dx + mod_w // 2, dy
                    ym = (y_s + y_d) // 2
                    lines.append(
                        f'  <path class="edge-local" d="M {x1} {y_s} C {x1} {ym}, '
                        f'{x2} {ym}, {x2} {y_d}" marker-end="url(#arr)"/>'
                    )
                else:
                    # Route multi-row internal edges along the side nearest the target box
                    # so curves never cross behind sibling boxes on the same row.
                    card_mid = cx + sub_card_w // 2
                    dst_mid = dx + mod_w // 2
                    if dst_mid < card_mid - 10:
                        side = -1
                    elif dst_mid > card_mid + 10:
                        side = 1
                    else:
                        side = -1 if skip_idx % 2 == 0 else 1
                    gutter_off = 12 + (skip_idx // 2) * 8
                    skip_idx += 1
                    x1 = sx if side < 0 else sx + mod_w
                    x2 = dx if side < 0 else dx + mod_w
                    gx = (cx + 28 - gutter_off) if side < 0 else (cx + sub_card_w - 28 + gutter_off)
                    gx = max(cx + 8, min(cx + sub_card_w - 8, gx))
                    lines.append(
                        f'  <path class="edge-local" d="M {x1} {sy + mod_h // 2} '
                        f"C {gx} {sy + mod_h // 2}, {gx} {dy + mod_h // 2}, "
                        f'{x2} {dy + mod_h // 2}" marker-end="url(#arr)"/>'
                    )

        for m, (mx, my) in sorted(mpos.items()):
            lines.append(
                f'  <rect class="mod-node" x="{mx}" y="{my}" '
                f'width="{mod_w}" height="{mod_h}" rx="5"/>'
            )
            lines.append(
                f'  <text class="mod-lbl" x="{mx + mod_w // 2}" y="{my + mod_h // 2}" '
                f'text-anchor="middle" dominant-baseline="central">{escape(m)}</text>'
            )

    # Panel 2: tests/ strict directory tree
    y2 = y1 + p1_h + 24
    p2_hdr = _rounded_top_path(pad, y2, pw, 32, 10)
    p2_sub = f"{len(group_keys)} scopes · {len(tests_internal)} modules · 0 cross-branch edges"
    lines.extend(
        [
            f'  <rect class="panel" x="{pad}" y="{y2}" width="{pw}" height="{p2_h}" rx="10"/>',
            f'  <path class="panel-hdr" d="{p2_hdr}"/>',
            f'  <text class="panel-title" x="{pad + 14}" y="{y2 + 17}" '
            'dominant-baseline="central">'
            "tests/ — Strict Import Tree (public API + local/ancestor only)</text>",
            f'  <text class="panel-sub" x="{pad + pw - 14}" y="{y2 + 17}" text-anchor="end" '
            f'dominant-baseline="central">{p2_sub}</text>',
        ]
    )

    grid_w = cols_per_row * card_w + (cols_per_row - 1) * card_gap_x
    gx0 = pad + (pw - grid_w) // 2
    cur_y = y2 + 44
    for row_idx, rh in enumerate(row_hs):
        start = row_idx * cols_per_row
        for col_idx, gkey in enumerate(group_keys[start : start + cols_per_row]):
            cx = gx0 + col_idx * (card_w + card_gap_x)
            ch = card_heights[start + col_idx]
            title = gkey.removeprefix("tests.") if gkey != "tests" else "tests (root)"
            card_hdr = _rounded_top_path(cx, cur_y, card_w, 26, 7)
            lines.extend(
                [
                    f'  <rect class="tcard" x="{cx}" y="{cur_y}" '
                    f'width="{card_w}" height="{ch}" rx="7"/>',
                    f'  <path class="tcard-hdr" d="{card_hdr}"/>',
                    f'  <text class="tcard-title" x="{cx + 10}" y="{cur_y + 14}" '
                    f'dominant-baseline="central">{escape(title)}</text>',
                ]
            )
            for fi, mod in enumerate(groups[gkey]):
                fy = cur_y + 32 + fi * 22 + 9
                fname = mod.rsplit(".", 1)[-1]
                deps = [d.rsplit(".", 1)[-1] for d in tests_internal[mod]]
                label = f"{fname} → {', '.join(deps)}" if deps else fname
                if fname == "schema":
                    bg, fg, tag = "#fef3c7", "#b45309", "SCH"
                elif fname == "typecheck":
                    bg, fg, tag = "#e0e7ff", "#4338ca", "TYP"
                elif fname.startswith("test_"):
                    bg, fg, tag = "#dcfce7", "#15803d", "TST"
                else:
                    bg, fg, tag = "#f1f5f9", "#475569", "CFG"
                lines.extend(
                    [
                        f'  <rect x="{cx + 8}" y="{fy - 7}" width="26" height="14" '
                        f'rx="3" fill="{bg}"/>',
                        f'  <text class="tbadge" x="{cx + 21}" y="{fy}" text-anchor="middle" '
                        f'dominant-baseline="central" fill="{fg}">{tag}</text>',
                        f'  <text class="tfile" x="{cx + 40}" y="{fy}" '
                        f'dominant-baseline="central">{escape(label)}</text>',
                    ]
                )
        cur_y += rh + card_gap_y

    lines.append("</svg>\n")
    return "\n".join(lines)


def _render_tests_readme(tests_internal: dict[str, list[str]]) -> str:
    tiers = (
        ("`tests/unit/`", "unit", "Fast pure-Python unit tests (0 Docker, 100% pure-layer gate)"),
        (
            "`tests/integration/`",
            "integration",
            "Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas)",
        ),
        (
            "`tests/docs/`",
            "docs",
            "Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks",
        ),
        (
            "`tests/typing/`",
            "typing",
            "Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`)",
        ),
        (
            "`tests/architecture/`",
            "architecture",
            "AST layering, zero-raw-SQL, zero-mocking, and immutable dataclass invariants",
        ),
        (
            "`tests/test_support/`",
            "—",
            "Shared Elephant Dormitory re-exports, seed factories, markers & 3-tier DB fixtures",
        ),
    )
    lines = [
        "# `pgdorm` Test Suite & Import Architecture",
        "",
        "User-facing executable tutorials live in "
        "[The Elephant Dormitory](../docs/index.md) (`examples/` + `docs/`). "
        "`tests/` focuses on a clean **4-tier test pyramid** with zero mocking.",
        "",
        "## Import Hierarchy",
        "",
        "![Import Architecture](./imports.svg)",
        "",
        "### Enforced AST Invariants ([test_layers.py](./architecture/test_layers.py))",
        "",
        "1. **Acyclic core (`python/pgdorm/`)**: Zero circular imports and zero "
        "`if TYPE_CHECKING:` escape hatches anywhere in `python/pgdorm/`.",
        "2. **Strict layered subpackages (`_pgdorm` ← `model` ← `query` ← `runtime` ← `migrate` ← "
        "`typing` ← `pgdorm` ← `testing`)**: Cross-package imports must flow strictly downward "
        "through each subpackage's `__init__.py` facade; internal implementation files are "
        "`_`-prefixed and private to their own subpackage.",
        "3. **Public API boundary (`tests/`)**: Tests import only public facades (`pgdorm`, "
        "`pgdorm.model`, `pgdorm.query`, `pgdorm.runtime`, `pgdorm.migrate`, `pgdorm.typing`, "
        "`pgdorm.testing`) — never private `pgdorm.*._*` internals.",
        "4. **Strict test tree (`tests/`)**: A module under `tests/<branch>/` may only import "
        "siblings in its own directory, strict ancestor helpers, or shared `tests.test_support.*` "
        "— never sideways across unrelated test branches.",
        "5. **Zero mocking (`tests/`)**: `unittest.mock`, `mock`, and `pytest_mock` are forbidden; "
        "pure logic is tested directly in `tests/unit/`, and workflows run against live PG 18/19.",
        "6. **Immutable slotted records**: Every `@dataclass` in `python/pgdorm/` enforces "
        "`frozen=True, kw_only=True, slots=True`.",
        "",
        "## Test Pyramid",
        "",
        "| Tier | Marker | Scope |",
        "| :--- | :--- | :--- |",
    ]
    for path_col, marker, desc in tiers:
        lines.append(f"| {path_col} | `{marker}` | {desc} |")
    lines.extend(
        [
            "",
            f"> Verified automatically by `pytest --check-readmes` ({len(tests_internal)} test "
            "modules checked). Regenerate with `uv run --no-sync pytest --update-readmes`.",
            "",
        ]
    )
    return "\n".join(lines)


def test_pgdorm_imports_are_acyclic_and_have_no_type_checking_blocks() -> None:
    dag = _collect_pkg_dag()
    cycles = _find_cycles(dag)
    assert not cycles, f"Circular imports detected in python/pgdorm: {cycles}"

    tc_hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and (
                (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
                or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
            ):
                tc_hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno}")
    assert not tc_hits, f"`if TYPE_CHECKING:` blocks are forbidden in python/pgdorm/: {tc_hits}"


def test_pgdorm_stub_has_no_any() -> None:
    stub_path = PKG_ROOT / "_pgdorm.pyi"
    tree = ast.parse(stub_path.read_text(encoding="utf-8"), filename=str(stub_path))
    any_hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "Any":
                    any_hits.append(f"_pgdorm.pyi:{node.lineno} (import Any)")
        elif isinstance(node, ast.Name) and node.id == "Any":
            any_hits.append(f"_pgdorm.pyi:{node.lineno} (Any)")
        elif isinstance(node, ast.Attribute) and node.attr == "Any":
            any_hits.append(f"_pgdorm.pyi:{node.lineno} (.Any)")
    assert not any_hits, f"python/pgdorm/_pgdorm.pyi must never use `Any`: {any_hits}"
    assert (PKG_ROOT / "py.typed").is_file(), "PEP 561 python/pgdorm/py.typed marker must exist"


_TYPING_BOUNDARY_RE = re.compile(r"#\s*typing-boundary:\s*\S+")
_MAX_TYPING_CASTS = 15


def test_pgdorm_casts_require_typing_boundary_comment() -> None:
    """Every `typing.cast(...)` in `python/pgdorm/` must carry `# typing-boundary: <reason>`."""
    total_casts = 0
    unannotated: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        src = p.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(p))

        cast_aliases: set[str] = set()
        typing_aliases: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "typing":
                for alias in node.names:
                    if alias.name == "cast":
                        cast_aliases.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "typing":
                        typing_aliases.add(alias.asname or alias.name)

        if not cast_aliases and not typing_aliases:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            is_typing_cast = (isinstance(node.func, ast.Name) and node.func.id in cast_aliases) or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "cast"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in typing_aliases
            )
            if not is_typing_cast:
                continue
            total_casts += 1
            lineno = node.lineno
            window = [lines[lineno - 1]]
            prev = lineno - 2
            while prev >= 0 and not lines[prev].strip():
                prev -= 1
            if prev >= 0:
                window.append(lines[prev])
            if not any(_TYPING_BOUNDARY_RE.search(line) for line in window):
                unannotated.append(f"{p.relative_to(PKG_ROOT)}:{lineno}")

    assert not unannotated, (
        "Every typing.cast(...) in python/pgdorm/ must be documented with "
        "`# typing-boundary: <reason>` on the call line or preceding line:\n  "
        + "\n  ".join(unannotated)
    )
    assert total_casts <= _MAX_TYPING_CASTS, (
        f"typing.cast(...) count in python/pgdorm/ regressed to {total_casts} "
        f"(budget: <= {_MAX_TYPING_CASTS}); prefer narrower types or runtime validation."
    )


def test_pgdorm_layered_subpackage_boundaries() -> None:
    dag = _collect_pkg_dag()
    violations: list[str] = []

    for p in sorted(PKG_ROOT.rglob("*.py")):
        rel = p.relative_to(PKG_ROOT)
        if (
            len(rel.parts) == 2
            and rel.parts[0] in SUBPACKAGES
            and rel.name != "__init__.py"
            and not rel.stem.startswith("_")
        ):
            violations.append(
                f"{rel}: internal subpackage modules must be `_`-prefixed "
                f"(use `_{rel.name}` and re-export via `{rel.parts[0]}/__init__.py`)"
            )

    for mod, deps in sorted(dag.items()):
        src_layer = _layer_of(mod)
        if src_layer not in LAYER_RANK:
            violations.append(f"Unexpected top-level module/layer: {mod}")
            continue
        for dep in deps:
            dst_layer = _layer_of(dep)
            if dst_layer not in LAYER_RANK:
                violations.append(f"{mod} -> {dep}: unknown target layer {dst_layer!r}")
                continue

            if src_layer == "testing":
                if dep != "pgdorm":
                    violations.append(f"{mod} -> {dep}: pgdorm.testing may only import `pgdorm`")
                continue

            if src_layer in ("pgdorm", "typing"):
                allowed_facades = {f"pgdorm.{x}" for x in ("_pgdorm", *SUBPACKAGES)}
                if dep not in allowed_facades:
                    violations.append(
                        f"{mod} -> {dep}: public facade may only import subpackage facades"
                    )
                continue

            if src_layer == dst_layer:
                # Siblings inside the same subpackage may import each other directly;
                # never import own `__init__` from a private sibling (avoids cycles).
                if mod != f"pgdorm.{src_layer}" and dep == f"pgdorm.{src_layer}":
                    violations.append(
                        f"{mod} -> {dep}: internal module must not import its own package facade"
                    )
                continue

            if LAYER_RANK[dst_layer] >= LAYER_RANK[src_layer]:
                violations.append(
                    f"{mod} -> {dep}: upward/sideways layer import "
                    f"({src_layer} -> {dst_layer}; order is {' < '.join(PKG_LAYERS)})"
                )
            elif dep != f"pgdorm.{dst_layer}":
                violations.append(
                    f"{mod} -> {dep}: cross-package import must use facade `pgdorm.{dst_layer}`"
                )

    assert not violations, "Subpackage boundary violations in python/pgdorm:\n  " + "\n  ".join(
        violations
    )


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            for dec in node.decorator_list:
                is_dc = (isinstance(dec, ast.Name) and dec.id == "dataclass") or (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Name)
                    and dec.func.id == "dataclass"
                )
                if not is_dc:
                    continue
                kws = (
                    {
                        kw.arg: isinstance(kw.value, ast.Constant) and kw.value.value is True
                        for kw in dec.keywords
                    }
                    if isinstance(dec, ast.Call)
                    else {}
                )
                missing = [k for k in ("frozen", "kw_only", "slots") if not kws.get(k, False)]
                if missing:
                    violations.append(f"{p.relative_to(PKG_ROOT)}:{node.name} missing {missing}")
    assert not violations, (
        "All pgdorm dataclasses must set frozen=True, kw_only=True, slots=True:\n"
        + "\n".join(violations)
    )


def test_suite_imports_respect_public_api_and_strict_tree() -> None:
    internal, pgdorm_refs = _collect_tests_graph()

    bad_api = {
        mod: [m for m in refs if m not in ALLOWED_TEST_PGDORM_IMPORTS]
        for mod, refs in pgdorm_refs.items()
        if any(m not in ALLOWED_TEST_PGDORM_IMPORTS for m in refs)
    }
    assert not bad_api, (
        "Tests must only import public `pgdorm` facades "
        "(pgdorm, pgdorm.model/query/runtime/migrate/typing/testing), "
        f"found internal imports: {bad_api}"
    )

    violations: list[str] = []
    for mod, deps in internal.items():
        mod_pkg = _package_of(mod)
        for dep in deps:
            dep_pkg = _package_of(dep)
            is_same_scope = dep_pkg == mod_pkg
            is_ancestor = mod_pkg.startswith(dep_pkg + ".")
            is_test_support = dep == "tests.test_support" or dep.startswith("tests.test_support.")
            if not (is_same_scope or is_ancestor or is_test_support):
                violations.append(f"{mod} -> {dep} (cross-branch import)")
    assert not violations, "Tests import graph must be a strict tree:\n  " + "\n  ".join(violations)

    cycles = _find_cycles(internal)
    assert not cycles, f"Circular imports detected in tests/: {cycles}"


def test_no_mocking_in_test_suite() -> None:
    """Enforce zero mocking in `tests/`: pure logic in `tests/unit/`, real PG in integration."""
    forbidden_modules = frozenset({"unittest.mock", "mock", "pytest_mock"})
    hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_modules or node.module.startswith("unittest.mock."):
                    hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from {node.module})")
                elif node.module == "unittest" and any(a.name == "mock" for a in node.names):
                    hits.append(
                        f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from unittest import mock)"
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_modules or alias.name.startswith("unittest.mock."):
                        hits.append(
                            f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (import {alias.name})"
                        )
    assert not hits, (
        "Mocking libraries are forbidden in tests/ (use real unit tests or live PG 18):\n  "
        + "\n  ".join(hits)
    )


def test_zero_raw_sql_api_and_internal_discipline() -> None:
    """Enforce zero public raw SQL execution API across `pgdorm` and zero `query_raw` in code."""
    import importlib

    import pgdorm as pg

    rust_mod = importlib.import_module("pgdorm._pgdorm")

    forbidden_public = frozenset(
        {"query_raw", "execute_raw", "sql", "raw", "ident", "Sql", "RawFragment", "Ident", "RunSql"}
    )
    leaked_exports = sorted(set(pg.__all__) & forbidden_public)
    assert not leaked_exports, f"Public raw SQL exports are forbidden: {leaked_exports}"

    for cls in (
        pg.Pool,
        pg.ReadPool,
        pg.Transaction,
        pg.ReadTransaction,
        rust_mod.RustPool,
        rust_mod.RustTx,
    ):
        leaked_attrs = sorted(a for a in forbidden_public if hasattr(cls, a))
        assert not leaked_attrs, f"{cls.__name__} must not expose raw SQL methods: {leaked_attrs}"

    forbidden_anywhere = frozenset({"query_raw", "execute_raw"})
    hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in forbidden_anywhere:
                hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.{node.attr})")
    assert not hits, "python/pgdorm/ must never reference query_raw/execute_raw:\n  " + "\n  ".join(
        hits
    )

    assert not hasattr(rust_mod.RustCompiledQuery, "compile_raw"), (
        "RustCompiledQuery must not expose compile_raw to Python (M1)"
    )

    raw_compile_hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "compile_raw":
                raw_compile_hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.compile_raw)")
    assert not raw_compile_hits, (
        "python/pgdorm/ must use typed Rust ASTs (zero compile_raw anywhere):\n  "
        + "\n  ".join(raw_compile_hits)
    )

    # Verify sealed FFI: `RustCompiledDdl` cannot be constructed directly from a raw string!
    from typing import Any

    ddl_cls: Any = rust_mod.RustCompiledDdl
    with pytest.raises(TypeError):
        ddl_cls("SELECT 1")

    # Verify ZERO DDL SQL string building in `python/pgdorm/migrate/` or `python/pgdorm/runtime/`!
    ddl_prefixes = ("CREATE ", "ALTER ", "DROP ", "GRANT ", "ANALYZE ")
    ddl_str_hits: list[str] = []
    for subpkg in ("migrate", "runtime"):
        for p in sorted((PKG_ROOT / subpkg).rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    val = node.value.lstrip()
                    if any(val.startswith(pref) for pref in ddl_prefixes):
                        ddl_str_hits.append(
                            f"{p.relative_to(PKG_ROOT)}:{node.lineno} ({val[:32]!r})"
                        )
    assert not ddl_str_hits, (
        "All DDL SQL emission must live in Rust (`crates/pgdorm-compiler/src/ddl_ops.rs`), "
        "not Python strings:\n  " + "\n  ".join(ddl_str_hits)
    )

    # Verify ZERO tests call private `_execute_ddl(...)` directly!
    test_ddl_hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "_execute_ddl":
                test_ddl_hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno}")
    assert not test_ddl_hits, (
        "Tests must use typed `pg.apply_ddl(...)` / `pg.execute_step(...)` "
        "(zero `_execute_ddl` calls):\n  " + "\n  ".join(test_ddl_hits)
    )


def test_architecture_readme_and_svg_up_to_date(request: pytest.FixtureRequest) -> None:
    pkg_dag = _collect_pkg_dag()
    tests_internal, _ = _collect_tests_graph()
    svg = _render_imports_svg(pkg_dag, tests_internal)
    readme = _render_tests_readme(tests_internal)
    write_or_check_readme(
        TESTS_ROOT / "README.md",
        readme,
        svg_content=svg,
        svg_name="imports.svg",
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )
