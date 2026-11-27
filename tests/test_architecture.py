import ast
from html import escape
from pathlib import Path

import pytest

from pgdorm.testing import write_or_check_readme

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_ROOT = REPO_ROOT / "python" / "pgdorm"
TESTS_ROOT = REPO_ROOT / "tests"
ALLOWED_TEST_PGDORM_IMPORTS = frozenset({"pgdorm", "pgdorm.testing"})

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
      .edge { fill: none; stroke: #cbd5e1; stroke-width: 1.15; }
      .tcard { fill: #f8fafc; stroke: #cbd5e1; stroke-width: 1; }
      .tcard-hdr { fill: #334155; }
      .tcard-title { font: 600 11.5px ui-monospace, Menlo, monospace; fill: #f8fafc; }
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


def _parse_imports(path: Path, *, include_type_checking: bool) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()

    def _visit(stmts: list[ast.stmt]) -> None:
        for node in stmts:
            if isinstance(node, ast.If):
                if (
                    not include_type_checking
                    and isinstance(node.test, ast.Name)
                    and node.test.id == "TYPE_CHECKING"
                ):
                    continue
                _visit(node.body)
                _visit(node.orelse)
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name)
            elif isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.With, ast.AsyncWith)
            ):
                _visit(node.body)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                _visit(node.body)
                _visit(node.orelse)
            elif isinstance(node, ast.Try):
                _visit(node.body)
                for h in node.handlers:
                    _visit(h.body)
                _visit(node.orelse)
                _visit(node.finalbody)

    _visit(tree.body)
    return sorted(found)


def _collect_pkg_dag() -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for p in sorted(PKG_ROOT.glob("*.py")):
        mod = _module_name(p, PKG_ROOT, "pgdorm")
        imps = [m for m in _parse_imports(p, include_type_checking=False) if m.startswith("pgdorm")]
        graph[mod] = sorted(set(imps))
    return graph


def _collect_tests_graph() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    internal: dict[str, list[str]] = {}
    pgdorm_refs: dict[str, list[str]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        mod = _module_name(p, TESTS_ROOT, "tests")
        imps = _parse_imports(p, include_type_checking=True)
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


def _render_imports_svg(
    pkg_dag: dict[str, list[str]],
    tests_internal: dict[str, list[str]],
) -> str:
    layers = _compute_dag_layers(pkg_dag)
    node_w, node_h = 112, 28
    col_gap, row_gap = 46, 12
    pad = 24
    max_rows = max(len(layer) for layer in layers)
    p1_w = pad * 2 + len(layers) * node_w + (len(layers) - 1) * col_gap
    p1_h = 44 + max_rows * node_h + max(0, max_rows - 1) * row_gap + 20

    groups: dict[str, list[str]] = {}
    for mod in sorted(tests_internal):
        groups.setdefault(_package_of(mod), []).append(mod)
    group_keys = sorted(groups)
    card_w, cols_per_row, card_gap_x, card_gap_y = 228, 4, 20, 18
    card_heights = [32 + len(groups[g]) * 22 + 10 for g in group_keys]
    row_hs = [
        max(card_heights[i : i + cols_per_row]) for i in range(0, len(group_keys), cols_per_row)
    ]
    p2_w = pad * 2 + cols_per_row * card_w + (cols_per_row - 1) * card_gap_x
    p2_h = 44 + sum(row_hs) + max(0, len(row_hs) - 1) * card_gap_y + 20

    total_w = max(p1_w, p2_w)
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
        "    <style>",
        _SVG_CSS,
        "    </style>",
        "  </defs>",
        f'  <rect class="bg" x="0" y="0" width="{total_w}" height="{total_h}" rx="12"/>',
    ]

    # Panel 1: python/pgdorm runtime DAG
    y1 = pad
    pw = total_w - pad * 2
    p1_hdr = _rounded_top_path(pad, y1, pw, 32, 10)
    lines.extend(
        [
            f'  <rect class="panel" x="{pad}" y="{y1}" width="{pw}" height="{p1_h}" rx="10"/>',
            f'  <path class="panel-hdr" d="{p1_hdr}"/>',
            f'  <text class="panel-title" x="{pad + 14}" y="{y1 + 17}" '
            'dominant-baseline="central">python/pgdorm — Runtime Import DAG (0 cycles)</text>',
            f'  <text class="panel-sub" x="{pad + pw - 14}" y="{y1 + 17}" text-anchor="end" '
            f'dominant-baseline="central">{len(layers)} layers · leaf → facade</text>',
        ]
    )

    pos: dict[str, tuple[int, int]] = {}
    dag_x0 = pad + (pw - (len(layers) * node_w + (len(layers) - 1) * col_gap)) // 2
    for li, layer in enumerate(layers):
        lx = dag_x0 + li * (node_w + col_gap)
        layer_h = len(layer) * node_h + max(0, len(layer) - 1) * row_gap
        ly0 = y1 + 42 + ((p1_h - 54) - layer_h) // 2
        for ri, mod in enumerate(layer):
            pos[mod] = (lx, ly0 + ri * (node_h + row_gap))

    for mod, deps in sorted(pkg_dag.items()):
        x_src, y_src = pos[mod]
        for dep in deps:
            if dep not in pos:
                continue
            x_dst, y_dst = pos[dep]
            sx, sy = x_src, y_src + node_h // 2
            tx, ty = x_dst + node_w, y_dst + node_h // 2
            mid = (sx + tx) // 2
            lines.append(
                f'  <path class="edge" d="M {sx} {sy} C {mid} {sy}, {mid} {ty}, {tx} {ty}" '
                'marker-end="url(#arr)"/>'
            )

    for mod, (nx, ny) in sorted(pos.items()):
        short = "pgdorm" if mod == "pgdorm" else mod.removeprefix("pgdorm.")
        cls_name = (
            "dag-rust"
            if short == "_pgdorm"
            else ("dag-facade" if short in ("pgdorm", "testing") else "dag-node")
        )
        lines.append(
            f'  <rect class="{cls_name}" x="{nx}" y="{ny}" '
            f'width="{node_w}" height="{node_h}" rx="6"/>'
        )
        lines.append(
            f'  <text class="dag-lbl" x="{nx + node_w // 2}" y="{ny + node_h // 2}" '
            f'text-anchor="middle" dominant-baseline="central">{escape(short)}</text>'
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
    scenarios = sorted(
        {
            p.parent.relative_to(TESTS_ROOT)
            for p in TESTS_ROOT.rglob("schema.py")
            if p.parent != TESTS_ROOT
        }
    )
    lines = [
        "# `pgdorm` Test Suite & Import Architecture",
        "",
        "Every test folder under `tests/` is a self-contained **executable specification** "
        "(schema + live PostgreSQL 18 integration tests + `syrupy` snapshots + auto-generated "
        "`README.md` & pure-Rust `schema.svg`).",
        "",
        "## Import Hierarchy",
        "",
        "![Import Architecture](./imports.svg)",
        "",
        "### Enforced AST Invariants ([test_architecture.py](./test_architecture.py))",
        "",
        "1. **Acyclic runtime core (`python/pgdorm/`)**: Runtime imports (excluding "
        "`if TYPE_CHECKING:`) form a strict DAG with zero circular dependencies.",
        "2. **Public API boundary (`tests/`)**: Tests import only `pgdorm` and `pgdorm.testing` — "
        "never private `pgdorm.*` internals.",
        "3. **Strict test tree (`tests/`)**: A module under `tests/<branch>/` may only import "
        "siblings in its own directory or strict ancestor helpers (e.g. `tests/conftest.py`) — "
        "never sideways across unrelated test branches.",
        "",
        "## Executable Scenarios",
        "",
        "| Scenario | Schema | Spec | Typing | Docs |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for rel in scenarios:
        folder = TESTS_ROOT / rel
        rel_posix = rel.as_posix()
        test_files = sorted(folder.glob("test_*.py"))
        test_cell = (
            f"[{test_files[0].name}](./{rel_posix}/{test_files[0].name})" if test_files else "—"
        )
        type_cell = (
            f"[typecheck.py](./{rel_posix}/typecheck.py)"
            if (folder / "typecheck.py").exists()
            else "—"
        )
        doc_cell = (
            f"[README.md](./{rel_posix}/README.md)" if (folder / "README.md").exists() else "—"
        )
        lines.append(
            f"| `{rel_posix}` | [schema.py](./{rel_posix}/schema.py) "
            f"| {test_cell} | {type_cell} | {doc_cell} |"
        )
    lines.extend(
        [
            "",
            f"> Verified automatically by `pytest --check-readmes` ({len(tests_internal)} test "
            "modules checked). Regenerate with `uv run --no-sync pytest --update-readmes`.",
            "",
        ]
    )
    return "\n".join(lines)


def test_pgdorm_runtime_imports_are_acyclic() -> None:
    dag = _collect_pkg_dag()
    cycles = _find_cycles(dag)
    assert not cycles, f"Circular runtime imports detected in python/pgdorm: {cycles}"


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations: list[str] = []
    for p in sorted(PKG_ROOT.glob("*.py")):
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
                    violations.append(f"{p.name}:{node.name} missing {missing}")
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
        "Tests must only import public `pgdorm` or `pgdorm.testing`, "
        f"found internal imports: {bad_api}"
    )

    violations: list[str] = []
    for mod, deps in internal.items():
        mod_pkg = _package_of(mod)
        for dep in deps:
            dep_pkg = _package_of(dep)
            is_same_scope = dep_pkg == mod_pkg
            is_ancestor = mod_pkg.startswith(dep_pkg + ".")
            if not (is_same_scope or is_ancestor):
                violations.append(f"{mod} -> {dep} (cross-branch import)")
    assert not violations, "Tests import graph must be a strict tree:\n  " + "\n  ".join(violations)

    cycles = _find_cycles(internal)
    assert not cycles, f"Circular imports detected in tests/: {cycles}"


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
