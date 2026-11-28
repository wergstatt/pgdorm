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
CORE_SUBPACKAGES = ("model", "query", "runtime")
MIGRATE_LAYERS = ("_catalog", "_plan", "_exec", "_assimilate", "_cli")
NESTED_SUBPACKAGES: dict[str, tuple[str, ...]] = {"migrate": MIGRATE_LAYERS}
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
      .dag-pure { fill: #ecfdf5; stroke: #059669; stroke-width: 1.2; }
      .dag-lbl { font: 500 11px ui-monospace, Menlo, monospace; fill: #0f172a; }
      .mod-node { fill: #ffffff; stroke: #94a3b8; stroke-width: 1.1; }
      .mod-lbl { font: 500 10px ui-monospace, Menlo, monospace; fill: #0f172a; }
      .edge { fill: none; stroke: #64748b; stroke-width: 1.25; }
      .edge-facade { fill: none; stroke: #a5b4fc; stroke-width: 1.1; stroke-dasharray: 4 3; }
      .edge-local { fill: none; stroke: #64748b; stroke-width: 1.2; }
      .edge-trans {
        fill: none; stroke: #cbd5e1; stroke-width: 0.9; stroke-dasharray: 3 3; opacity: 0.7;
      }
      .legend-bar { fill: #ffffff; stroke: #cbd5e1; stroke-width: 1; }
      .legend-lbl { font: 400 10.5px -apple-system, BlinkMacSystemFont, sans-serif; fill: #475569; }
      .tcard { fill: #f8fafc; stroke: #cbd5e1; stroke-width: 1; }
      .tcard-hdr { fill: #334155; }
      .tcard-title { font: 600 11.5px ui-monospace, Menlo, monospace; fill: #f8fafc; }
      .tcard-sub { font: 400 9.5px ui-monospace, Menlo, monospace; fill: #cbd5e1; }"""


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


def _subpackage_internal_dag(
    pkg_dag: dict[str, list[str]],
    prefix_pkg: str,
) -> dict[str, list[str]]:
    prefix = f"pgdorm.{prefix_pkg}."
    return {
        mod.removeprefix(prefix): [d.removeprefix(prefix) for d in deps if d.startswith(prefix)]
        for mod, deps in sorted(pkg_dag.items())
        if mod.startswith(prefix) and "." not in mod.removeprefix(prefix)
    }


def _nested_layer_edges(
    pkg_dag: dict[str, list[str]],
    parent: str,
    nested_layers: tuple[str, ...],
) -> dict[str, list[str]]:
    rank = {name: i for i, name in enumerate((*nested_layers, parent))}
    edges: dict[str, set[str]] = {layer: set() for layer in (*nested_layers, parent)}
    prefix = f"pgdorm.{parent}."
    for mod, deps in pkg_dag.items():
        if mod == f"pgdorm.{parent}":
            src = parent
        elif mod.startswith(prefix):
            seg = mod.removeprefix(prefix).split(".", 1)[0]
            if seg not in rank:
                continue
            src = seg
        else:
            continue
        for dep in deps:
            if not dep.startswith(prefix):
                continue
            dst_seg = dep.removeprefix(prefix).split(".", 1)[0]
            if dst_seg in rank and dst_seg != src:
                edges[src].add(dst_seg)
    return {k: sorted(v, key=lambda n: rank[n]) for k, v in edges.items()}


def _split_transitive_edges(
    dag: dict[str, list[str]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Partition edges into essential (Hasse diagram) edges and transitive shortcuts."""
    reach_memo: dict[str, set[str]] = {}

    def reachable(node: str) -> set[str]:
        if node in reach_memo:
            return reach_memo[node]
        seen: set[str] = set()
        for nxt in dag.get(node, ()):
            if nxt in dag and nxt not in seen:
                seen.add(nxt)
                seen.update(reachable(nxt))
        reach_memo[node] = seen
        return seen

    essential: set[tuple[str, str]] = set()
    transitive: set[tuple[str, str]] = set()
    for u, deps in dag.items():
        for v in deps:
            if v not in dag:
                continue
            if any(v in reachable(w) for w in deps if w != v and w in dag):
                transitive.add((u, v))
            else:
                essential.add((u, v))
    return essential, transitive


def _draw_spine(
    lines: list[str],
    *,
    layers: tuple[str, ...],
    edges: dict[str, list[str]],
    x_center: int,
    y: int,
    node_w: int = 100,
    node_h: int = 28,
    gap: int = 24,
    facade_nodes: frozenset[str] = frozenset(),
    rust_nodes: frozenset[str] = frozenset(),
    pure_nodes: frozenset[str] = frozenset(),
) -> None:
    rank = {name: i for i, name in enumerate(layers)}
    total_w = len(layers) * node_w + (len(layers) - 1) * gap
    x0 = x_center - total_w // 2
    pos = {layer: (x0 + idx * (node_w + gap), y) for idx, layer in enumerate(layers)}

    for src, dsts in edges.items():
        if src not in rank:
            continue
        si = rank[src]
        sx0, sy0 = pos[src]
        for dst in dsts:
            if dst not in rank:
                continue
            di = rank[dst]
            dx0, _ = pos[dst]
            span = abs(si - di)
            if span == 1:
                x1, y_mid = sx0, sy0 + node_h // 2
                x2 = dx0 + node_w
                lines.append(
                    f'  <path class="edge" d="M {x1} {y_mid} L {x2} {y_mid}" '
                    'marker-end="url(#arr)"/>'
                )
            elif src in facade_nodes:
                x1 = sx0 + node_w // 2 - (span - 2) * 7
                x2 = dx0 + node_w // 2 + 8
                y_bot = sy0 + node_h
                cy = y_bot + 16 + span * 10
                lines.append(
                    f'  <path class="edge-facade" d="M {x1} {y_bot} C {x1} {cy}, '
                    f'{x2} {cy}, {x2} {y_bot}" marker-end="url(#arr-f)"/>'
                )
            else:
                x1 = sx0 + node_w // 2 - (span - 2) * 7
                x2 = dx0 + node_w // 2 + (si - 1) * 5
                y_top = sy0
                cy = y_top - (16 + span * 10)
                lines.append(
                    f'  <path class="edge" d="M {x1} {y_top} C {x1} {cy}, '
                    f'{x2} {cy}, {x2} {y_top}" marker-end="url(#arr)"/>'
                )

    for layer in layers:
        nx, ny = pos[layer]
        if layer in rust_nodes:
            cls_name = "dag-rust"
        elif layer in facade_nodes:
            cls_name = "dag-facade"
        elif layer in pure_nodes:
            cls_name = "dag-pure"
        else:
            cls_name = "dag-node"
        lines.append(
            f'  <rect class="{cls_name}" x="{nx}" y="{ny}" '
            f'width="{node_w}" height="{node_h}" rx="6"/>'
        )
        lines.append(
            f'  <text class="dag-lbl" x="{nx + node_w // 2}" y="{ny + node_h // 2}" '
            f'text-anchor="middle" dominant-baseline="central">{escape(layer)}</text>'
        )


def _draw_dag_card(
    lines: list[str],
    *,
    title: str,
    dag: dict[str, list[str]],
    cx: int,
    cy: int,
    card_w: int,
    card_h: int,
    subtitle_tag: str = "",
) -> None:
    layers = list(reversed(_compute_dag_layers(dag)))  # high at top -> leaf at bottom
    essential, transitive = _split_transitive_edges(dag)
    sub_parts = [f"{len(dag)} files", f"{len(essential)} direct"]
    if transitive:
        sub_parts[-1] += f" (+{len(transitive)}t)"
    if subtitle_tag:
        sub_parts.append(subtitle_tag)
    hdr = _rounded_top_path(cx, cy, card_w, 26, 7)
    lines.extend(
        [
            f'  <rect class="tcard" x="{cx}" y="{cy}" width="{card_w}" height="{card_h}" rx="7"/>',
            f'  <path class="tcard-hdr" d="{hdr}"/>',
            f'  <text class="tcard-title" x="{cx + 10}" y="{cy + 14}" '
            f'dominant-baseline="central">{escape(title)}</text>',
            f'  <text class="tcard-sub" x="{cx + card_w - 10}" y="{cy + 14}" '
            f'text-anchor="end" dominant-baseline="central">{escape(" · ".join(sub_parts))}</text>',
        ]
    )

    mod_h, mod_gap_y, mod_gap_x = 24, 16, 8
    inner_h = len(layers) * mod_h + max(0, len(layers) - 1) * mod_gap_y
    start_y = cy + 26 + ((card_h - 26) - inner_h) // 2
    usable_w = card_w - 36

    # Size each box to its label width (minimum 54px), scaling a row proportionally only if needed.
    mpos: dict[str, tuple[int, int]] = {}
    mw_map: dict[str, int] = {}
    mlayer: dict[str, int] = {}
    for li, row in enumerate(layers):
        raw_ws = [max(54, int(len(m) * 6.2 + 16)) for m in row]
        gaps_w = max(0, len(row) - 1) * mod_gap_x
        total_raw = sum(raw_ws)
        if total_raw + gaps_w > usable_w and total_raw > 0:
            scale = (usable_w - gaps_w) / total_raw
            row_ws = [max(44, int(w * scale)) for w in raw_ws]
        else:
            row_ws = raw_ws
        row_w = sum(row_ws) + gaps_w
        rx = cx + (card_w - row_w) // 2
        ry = start_y + li * (mod_h + mod_gap_y)
        for m, w in zip(row, row_ws, strict=True):
            mpos[m] = (rx, ry)
            mw_map[m] = w
            mlayer[m] = li
            rx += w + mod_gap_x

    # Draw transitive shortcuts first (behind), then essential Hasse edges on top.
    skip_idx = 0
    for is_essential, edge_cls, marker in (
        (False, "edge-trans", "url(#arr-t)"),
        (True, "edge-local", "url(#arr)"),
    ):
        for src, dsts in sorted(dag.items()):
            sx, sy = mpos[src]
            sw = mw_map[src]
            for dst in dsts:
                if dst not in mpos:
                    continue
                if ((src, dst) in essential) != is_essential:
                    continue
                dx, dy = mpos[dst]
                dw = mw_map[dst]
                row_span = mlayer[dst] - mlayer[src]
                if row_span == 1:
                    x1, y_s = sx + sw // 2, sy + mod_h
                    x2, y_d = dx + dw // 2, dy
                    ym = (y_s + y_d) // 2
                    lines.append(
                        f'  <path class="{edge_cls}" d="M {x1} {y_s} C {x1} {ym}, '
                        f'{x2} {ym}, {x2} {y_d}" marker-end="{marker}"/>'
                    )
                else:
                    card_mid = cx + card_w // 2
                    dst_mid = dx + dw // 2
                    if dst_mid < card_mid - 10:
                        side = -1
                    elif dst_mid > card_mid + 10:
                        side = 1
                    else:
                        side = -1 if skip_idx % 2 == 0 else 1
                    gutter_off = 10 + (skip_idx // 2) * 6
                    skip_idx += 1
                    x1 = sx if side < 0 else sx + sw
                    x2 = dx if side < 0 else dx + dw
                    gx = (cx + 20 - gutter_off) if side < 0 else (cx + card_w - 20 + gutter_off)
                    gx = max(cx + 6, min(cx + card_w - 6, gx))
                    lines.append(
                        f'  <path class="{edge_cls}" d="M {x1} {sy + mod_h // 2} '
                        f"C {gx} {sy + mod_h // 2}, {gx} {dy + mod_h // 2}, "
                        f'{x2} {dy + mod_h // 2}" marker-end="{marker}"/>'
                    )

    for m, (mx, my) in sorted(mpos.items()):
        mw = mw_map[m]
        lines.append(
            f'  <rect class="mod-node" x="{mx}" y="{my}" width="{mw}" height="{mod_h}" rx="5"/>'
        )
        lines.append(
            f'  <text class="mod-lbl" x="{mx + mw // 2}" y="{my + mod_h // 2}" '
            f'text-anchor="middle" dominant-baseline="central">{escape(m)}</text>'
        )


def _card_height_for_depth(depth: int) -> int:
    mod_h, mod_gap_y = 24, 16
    return 26 + 16 + depth * mod_h + max(0, depth - 1) * mod_gap_y + 16


def _render_imports_svg(pkg_dag: dict[str, list[str]]) -> str:
    pad = 24
    pw = 1100
    total_w = pw + pad * 2
    sub_gap = 18
    sub_x0 = pad + 16

    # Panel 1 geometry: Top-level Package Spine + 3 Core ORM Subpackage Cards.
    core_dags = {s: _subpackage_internal_dag(pkg_dag, s) for s in CORE_SUBPACKAGES}
    core_max_depth = max(len(_compute_dag_layers(d)) for d in core_dags.values())
    core_card_h = _card_height_for_depth(core_max_depth)
    p1_spine_h = 166
    p1_h = 32 + p1_spine_h + core_card_h + 20

    # Panel 2 geometry: pgdorm.migrate/ Internal Spine + 5 Nested Subpackage Cards (3 + 2 rows).
    mig_dags = {n: _subpackage_internal_dag(pkg_dag, f"migrate.{n}") for n in MIGRATE_LAYERS}
    mig_row1 = MIGRATE_LAYERS[:3]  # _catalog, _plan, _exec
    mig_row2 = MIGRATE_LAYERS[3:]  # _assimilate, _cli
    mig_r1_h = _card_height_for_depth(max(len(_compute_dag_layers(mig_dags[n])) for n in mig_row1))
    mig_r2_h = _card_height_for_depth(max(len(_compute_dag_layers(mig_dags[n])) for n in mig_row2))
    p2_spine_h = 152
    p2_h = 32 + p2_spine_h + mig_r1_h + 16 + mig_r2_h + 20

    # Unified self-contained legend bar below Panel 2.
    leg_h = 34
    y1 = pad
    y2 = y1 + p1_h + 22
    y_leg = y2 + p2_h + 16
    total_h = y_leg + leg_h + pad

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total_w} {total_h}" '
        f'width="{total_w}" height="{total_h}" role="img" '
        'aria-label="pgdorm Module Import Architecture">',
        "  <defs>",
        '    <marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="5.5" markerHeight="5.5" orient="auto">',
        '      <path d="M 0 1 L 7 4 L 0 7 z" fill="#64748b"/>',
        "    </marker>",
        '    <marker id="arr-f" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="5.5" markerHeight="5.5" orient="auto">',
        '      <path d="M 0 1 L 7 4 L 0 7 z" fill="#a5b4fc"/>',
        "    </marker>",
        '    <marker id="arr-t" viewBox="0 0 8 8" refX="7" refY="4" '
        'markerWidth="4.5" markerHeight="4.5" orient="auto">',
        '      <path d="M 0 1 L 7 4 L 0 7 z" fill="#cbd5e1"/>',
        "    </marker>",
        "    <style>",
        _SVG_CSS,
        "    </style>",
        "  </defs>",
        f'  <rect class="bg" x="0" y="0" width="{total_w}" height="{total_h}" rx="12"/>',
    ]

    # Panel 1: python/pgdorm Core Layered Architecture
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
            'dominant-baseline="central">'
            f"{len(SUBPACKAGES)} subpackages · {non_facade_edges} layer edges · "
            f"{len(pkg_dag)} modules</text>",
        ]
    )

    _draw_spine(
        lines,
        layers=PKG_LAYERS,
        edges=pkg_edges,
        x_center=pad + pw // 2,
        y=y1 + 32 + 64,
        node_w=104,
        node_h=28,
        gap=26,
        facade_nodes=frozenset({"typing", "pgdorm", "testing"}),
        rust_nodes=frozenset({"_pgdorm"}),
    )

    sub_card_w = (pw - 32 - sub_gap * (len(CORE_SUBPACKAGES) - 1)) // len(CORE_SUBPACKAGES)
    sub_y0 = y1 + 32 + p1_spine_h
    for si, subpkg in enumerate(CORE_SUBPACKAGES):
        _draw_dag_card(
            lines,
            title=f"pgdorm.{subpkg}/",
            dag=core_dags[subpkg],
            cx=sub_x0 + si * (sub_card_w + sub_gap),
            cy=sub_y0,
            card_w=sub_card_w,
            card_h=core_card_h,
        )

    # Panel 2: pgdorm.migrate/ Nested Layered Subsystems
    p2_hdr = _rounded_top_path(pad, y2, pw, 32, 10)
    mig_spine_edges = _nested_layer_edges(pkg_dag, "migrate", MIGRATE_LAYERS)
    mig_layer_edges = sum(len(v) for k, v in mig_spine_edges.items() if k != "migrate")
    mig_mod_count = sum(len(d) for d in mig_dags.values())
    lines.extend(
        [
            f'  <rect class="panel" x="{pad}" y="{y2}" width="{pw}" height="{p2_h}" rx="10"/>',
            f'  <path class="panel-hdr" d="{p2_hdr}"/>',
            f'  <text class="panel-title" x="{pad + 14}" y="{y2 + 17}" '
            'dominant-baseline="central">'
            "pgdorm.migrate/ — Nested Subpackage Layers (facade-only · 0 cycles)</text>",
            f'  <text class="panel-sub" x="{pad + pw - 14}" y="{y2 + 17}" text-anchor="end" '
            'dominant-baseline="central">'
            f"{len(MIGRATE_LAYERS)} layers · {mig_layer_edges} layer edges · "
            f"{mig_mod_count} internal modules</text>",
        ]
    )

    _draw_spine(
        lines,
        layers=(*MIGRATE_LAYERS, "migrate"),
        edges=mig_spine_edges,
        x_center=pad + pw // 2,
        y=y2 + 32 + 58,
        node_w=122,
        node_h=28,
        gap=36,
        facade_nodes=frozenset({"migrate"}),
        pure_nodes=frozenset({"_plan"}),
    )

    mig_r1_w = (pw - 32 - sub_gap * 2) // 3
    mig_r1_y = y2 + 32 + p2_spine_h
    tags = {"_plan": "pure"}
    for idx, n in enumerate(mig_row1):
        _draw_dag_card(
            lines,
            title=f"migrate.{n}/",
            dag=mig_dags[n],
            cx=sub_x0 + idx * (mig_r1_w + sub_gap),
            cy=mig_r1_y,
            card_w=mig_r1_w,
            card_h=mig_r1_h,
            subtitle_tag=tags.get(n, ""),
        )

    mig_r2_w = (pw - 32 - sub_gap) // 2
    mig_r2_y = mig_r1_y + mig_r1_h + 16
    for idx, n in enumerate(mig_row2):
        _draw_dag_card(
            lines,
            title=f"migrate.{n}/",
            dag=mig_dags[n],
            cx=sub_x0 + idx * (mig_r2_w + sub_gap),
            cy=mig_r2_y,
            card_w=mig_r2_w,
            card_h=mig_r2_h,
        )

    # Unified legend bar
    lines.append(
        f'  <rect class="legend-bar" x="{pad}" y="{y_leg}" width="{pw}" height="{leg_h}" rx="8"/>'
    )
    leg_items: tuple[tuple[str, str, str, str], ...] = (
        ("node", "dag-rust", "", "Rust FFI"),
        ("node", "dag-pure", "", "Pure (0 DB)"),
        ("node", "dag-node", "", "Subpackage"),
        ("node", "dag-facade", "", "Public facade"),
        ("edge", "edge-local", "url(#arr)", "direct (Hasse)"),
        ("edge", "edge-trans", "url(#arr-t)", "transitive shortcut"),
        ("edge", "edge-facade", "url(#arr-f)", "facade fan-out"),
    )
    item_gap = 24
    item_ws = [
        (14 if kind == "node" else 24) + 7 + int(len(lbl) * 6.0) for kind, _, _, lbl in leg_items
    ]
    total_leg_w = sum(item_ws) + item_gap * (len(leg_items) - 1)
    lx = pad + (pw - total_leg_w) // 2
    ly = y_leg + leg_h // 2
    for (kind, cls_name, marker, lbl), iw in zip(leg_items, item_ws, strict=True):
        if kind == "node":
            lines.append(
                f'  <rect class="{cls_name}" x="{lx}" y="{ly - 5}" width="14" height="10" rx="3"/>'
            )
            tx = lx + 21
        else:
            lines.append(
                f'  <path class="{cls_name}" d="M {lx} {ly} L {lx + 24} {ly}" '
                f'marker-end="{marker}"/>'
            )
            tx = lx + 31
        lines.append(
            f'  <text class="legend-lbl" x="{tx}" y="{ly}" '
            f'dominant-baseline="central">{escape(lbl)}</text>'
        )
        lx += iw + item_gap

    lines.append("</svg>\n")
    return "\n".join(lines)


def _render_tests_readme(
    tests_internal: dict[str, list[str]],
    tests_pgdorm_refs: dict[str, list[str]],
) -> str:
    tiers = (
        (
            "unit",
            "tests/unit/",
            "unit",
            "Fast pure-Python unit tests (0 Docker, 100% pure-layer gate)",
        ),
        (
            "integration",
            "tests/integration/",
            "integration",
            "Granular live PostgreSQL 18/19 & PgBouncer suites (shared Dormitory + micro-schemas)",
        ),
        (
            "docs",
            "tests/docs/",
            "docs",
            "Executable Elephant Dormitory examples (`# =>` + wire SQL) & `docsgen` checks",
        ),
        (
            "typing",
            "tests/typing/",
            "typing",
            "Positive `assert_type` reveals & dual-checker compile-fail tests (`ty` + `mypy`)",
        ),
        (
            "architecture",
            "tests/architecture/",
            "architecture",
            "AST layering, zero-raw-SQL, zero-mocking, and immutable dataclass invariants",
        ),
        (
            "test_support",
            "tests/test_support/",
            "—",
            "Root `conftest.py`, shared Elephant Dormitory re-exports, "
            "seed factories & 3-tier DB fixtures",
        ),
    )

    # Group modules by directory so `test_support/__init__.py` stays in `test_support/`.
    by_dir: dict[Path, list[tuple[str, str]]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        rel_dir = p.parent.relative_to(TESTS_ROOT)
        mod = _module_name(p, TESTS_ROOT, "tests")
        by_dir.setdefault(rel_dir, []).append((p.stem, mod))

    tier_scopes: dict[str, list[Path]] = {key: [] for key, _, _, _ in tiers}
    for rel_dir in sorted(by_dir):
        if rel_dir == Path(".") or rel_dir.parts[0] == "test_support":
            tier_scopes["test_support"].append(rel_dir)
        else:
            tier_scopes[rel_dir.parts[0]].append(rel_dir)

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
        "`_`-prefixed and private to their own subpackage. Inside `pgdorm.migrate/`, the same "
        "facade-only rule applies across five nested sub-layers (`_catalog` ← `_plan` ← `_exec` ← "
        "`_assimilate` ← `_cli`).",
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
        "| Tier | Marker | Scopes | Modules | Purpose |",
        "| :--- | :--- | :---: | :---: | :--- |",
    ]
    for tier_key, path_label, marker, desc in tiers:
        scopes = tier_scopes[tier_key]
        mod_count = sum(len(by_dir[s]) for s in scopes)
        link = f"[`{path_label}`](./{tier_key}/)"
        lines.append(f"| {link} | `{marker}` | {len(scopes)} | {mod_count} | {desc} |")

    lines.extend(["", "## Test Suite Inventory", ""])
    for tier_key, path_label, _, _ in tiers:
        scopes = tier_scopes[tier_key]
        mod_count = sum(len(by_dir[s]) for s in scopes)
        scope_word = "scope" if len(scopes) == 1 else "scopes"
        mod_word = "module" if mod_count == 1 else "modules"
        lines.extend(
            [
                "<details>",
                f"<summary><strong><code>{path_label}</code></strong> — "
                f"{len(scopes)} {scope_word} · {mod_count} {mod_word}</summary>",
                "",
                "| Scope | Modules | Test Helpers Used | Public `pgdorm` Facades |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for rel_dir in scopes:
            entries = by_dir[rel_dir]
            if rel_dir == Path("."):
                scope_cell = "[`tests/` (root)](./)"
                scope_pkg = "tests"
            else:
                posix = rel_dir.as_posix()
                short = posix.removeprefix(f"{tier_key}/") if posix != tier_key else path_label
                if not short.endswith("/"):
                    short += "/"
                scope_cell = f"[`{short}`](./{posix}/)"
                scope_pkg = "tests." + ".".join(rel_dir.parts)

            mod_cell = ", ".join(f"`{stem}`" for stem, _ in entries)
            helper_deps: set[str] = set()
            facade_refs: set[str] = set()
            for _, mod in entries:
                for dep in tests_internal.get(mod, ()):
                    if dep.startswith(f"{scope_pkg}."):
                        helper_deps.add(dep.removeprefix(f"{scope_pkg}."))
                    else:
                        helper_deps.add(dep.removeprefix("tests."))
                facade_refs.update(tests_pgdorm_refs.get(mod, ()))
            helpers_cell = ", ".join(f"`{d}`" for d in sorted(helper_deps)) if helper_deps else "—"
            facades_cell = ", ".join(f"`{f}`" for f in sorted(facade_refs)) if facade_refs else "—"
            lines.append(f"| {scope_cell} | {mod_cell} | {helpers_cell} | {facades_cell} |")
        lines.extend(["", "</details>", ""])

    lines.extend(
        [
            f"> Verified automatically by `pytest --check-readmes` ({len(tests_internal)} test "
            f"modules across {len(by_dir)} scopes checked; 0 cross-branch edges). "
            "Regenerate with `uv run --no-sync pytest --update-readmes`.",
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
        if len(rel.parts) == 2 and rel.parts[0] in SUBPACKAGES:
            sub = rel.parts[0]
            if sub in NESTED_SUBPACKAGES:
                if rel.name not in ("__init__.py", "__main__.py"):
                    violations.append(
                        f"{rel}: `{sub}/` uses nested subpackages {NESTED_SUBPACKAGES[sub]}; "
                        f"move `{rel.name}` into one of its layered subpackages"
                    )
            elif rel.name != "__init__.py" and not rel.stem.startswith("_"):
                violations.append(
                    f"{rel}: internal subpackage modules must be `_`-prefixed "
                    f"(use `_{rel.name}` and re-export via `{sub}/__init__.py`)"
                )
        elif len(rel.parts) == 3 and rel.parts[0] in NESTED_SUBPACKAGES:
            sub, nested = rel.parts[0], rel.parts[1]
            if nested not in NESTED_SUBPACKAGES[sub]:
                violations.append(
                    f"{rel}: unknown nested subpackage `{nested}` in `{sub}/` "
                    f"(expected one of {NESTED_SUBPACKAGES[sub]})"
                )
            elif rel.name != "__init__.py" and not rel.stem.startswith("_"):
                violations.append(
                    f"{rel}: internal nested module must be `_`-prefixed "
                    f"(use `_{rel.name}` and re-export via `{sub}/{nested}/__init__.py`)"
                )
        elif len(rel.parts) >= 3:
            violations.append(f"{rel}: unexpected nesting depth under `python/pgdorm/`")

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
                if src_layer in NESTED_SUBPACKAGES:
                    nested_order = NESTED_SUBPACKAGES[src_layer]
                    nested_rank = {n: i for i, n in enumerate(nested_order)}
                    prefix = f"pgdorm.{src_layer}."
                    if mod == f"pgdorm.{src_layer}":
                        allowed = {f"{prefix}{n}" for n in nested_order}
                        if dep not in allowed:
                            violations.append(
                                f"{mod} -> {dep}: `{src_layer}` facade may only import "
                                f"nested subpackage facades {sorted(allowed)}"
                            )
                        continue
                    if mod == f"{prefix}__main__":
                        if dep != f"{prefix}_cli":
                            violations.append(
                                f"{mod} -> {dep}: `__main__` may only import `{prefix}_cli`"
                            )
                        continue
                    src_nested = mod.removeprefix(prefix).split(".", 1)[0]
                    dst_nested = dep.removeprefix(prefix).split(".", 1)[0]
                    if src_nested == dst_nested:
                        if mod != f"{prefix}{src_nested}" and dep == f"{prefix}{src_nested}":
                            violations.append(
                                f"{mod} -> {dep}: internal module must not import its own "
                                f"nested facade `{prefix}{src_nested}`"
                            )
                    elif nested_rank.get(dst_nested, 99) >= nested_rank.get(src_nested, -1):
                        violations.append(
                            f"{mod} -> {dep}: upward/sideways nested import in `{src_layer}` "
                            f"({src_nested} -> {dst_nested}; order is {' < '.join(nested_order)})"
                        )
                    elif dep != f"{prefix}{dst_nested}":
                        violations.append(
                            f"{mod} -> {dep}: cross-layer import inside `{src_layer}` must use "
                            f"facade `{prefix}{dst_nested}`"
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
    tests_internal, tests_pgdorm_refs = _collect_tests_graph()
    svg = _render_imports_svg(pkg_dag)
    readme = _render_tests_readme(tests_internal, tests_pgdorm_refs)
    write_or_check_readme(
        TESTS_ROOT / "README.md",
        readme,
        svg_content=svg,
        svg_name="imports.svg",
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )
