"""Graphviz DOT and SVG visualization rendering for CodeGraph subgraphs."""

import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._audit import inspect_schema
from pgdorm.codegraph._query._impact import compute_impact
from pgdorm.codegraph._query._overlay import (
    load_effective_edges,
    load_effective_nodes,
    resolve_workspace,
)
from pgdorm.codegraph._query._trace import trace_path
from pgdorm.codegraph._query._types import TraceOptions, VizOptions, WorkspaceScope
from pgdorm.runtime import Pool

_VALID_MODES: frozenset[str] = frozenset({"fullstack", "schema", "impact", "trace"})
_VALID_FORMATS: frozenset[str] = frozenset({"dot", "svg"})
_KIND_FILL: dict[str, str] = {
    "PG_TABLE": "#E8F4FD",
    "ENTRYPOINT": "#EBF7EC",
    "FUNCTION": "#F5F5F5",
    "METHOD": "#F5F5F5",
    "STRUCT": "#FDF2E9",
    "SQL_SHAPE": "#F4ECF7",
}
_FULLSTACK_EDGES: frozenset[str] = frozenset(
    {"READS_TABLE", "WRITES_TABLE", "FFI_BINDS", "EXECUTES_SQL_SHAPE", "FK_REFERENCES"}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class DotNode:
    node_id: str
    label: str
    kind: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class DotEdge:
    source_id: str
    target_id: str
    label: str = ""


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_dot_graph(
    name: str,
    nodes: Sequence[DotNode],
    edges: Sequence[DotEdge],
) -> str:
    lines: list[str] = [
        f'digraph "{_esc(name)}" {{',
        "  rankdir=LR;",
        '  node [shape=box, style="rounded,filled", fontname="Helvetica"];',
    ]
    seen_nodes: set[str] = set()
    for node in nodes:
        if node.node_id not in seen_nodes:
            seen_nodes.add(node.node_id)
            fill = _KIND_FILL.get(node.kind, "#FFFFFF")
            lines.append(
                f'  "{_esc(node.node_id)}" [label="{_esc(node.label)}", fillcolor="{fill}"];'
            )
    seen_edges: set[tuple[str, str, str]] = set()
    for edge in edges:
        key = (edge.source_id, edge.target_id, edge.label)
        if key not in seen_edges:
            seen_edges.add(key)
            lbl = f' [label="{_esc(edge.label)}"]' if edge.label else ""
            lines.append(f'  "{_esc(edge.source_id)}" -> "{_esc(edge.target_id)}"{lbl};')
    lines.append("}")
    return "\n".join(lines) + "\n"


def render_svg_from_dot(dot: str) -> str:
    tred_exe = shutil.which("tred")
    if tred_exe is None:
        raise ValueError("Graphviz 'tred' is not available on PATH")
    try:
        tred = subprocess.run(  # noqa: S603
            [tred_exe],
            input=dot,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ValueError(f"Graphviz 'tred' is not available on PATH: {exc}") from exc
    reduced = tred.stdout if tred.returncode == 0 and tred.stdout else dot
    dot_exe = shutil.which("dot")
    if dot_exe is None:
        raise ValueError("Graphviz 'dot' is not available on PATH")
    try:
        proc = subprocess.run(  # noqa: S603
            [dot_exe, "-Tsvg"],
            input=reduced,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ValueError(f"Graphviz 'dot' is not available on PATH: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise ValueError(f"Graphviz 'dot' failed: {detail}")
    return proc.stdout


def _validate_viz_options(opts: VizOptions) -> tuple[str, str]:
    if opts.mode not in _VALID_MODES:
        raise ValueError(f"Unsupported viz mode {opts.mode!r}; expected {sorted(_VALID_MODES)}")
    if opts.fmt not in _VALID_FORMATS:
        raise ValueError(f"Unsupported viz format {opts.fmt!r}; expected {sorted(_VALID_FORMATS)}")
    if opts.mode == "impact" and not (opts.target and opts.target.strip()):
        raise ValueError("viz --mode impact requires --target <symbol>")
    if opts.mode == "trace":
        raw_t = (opts.target or "").strip()
        if "->" not in raw_t:
            raise ValueError("viz --mode trace requires --target source->target")
        left, right = raw_t.split("->", maxsplit=1)
        if not left.strip() or not right.strip():
            raise ValueError("viz --mode trace requires --target source->target")
        return left.strip(), right.strip()
    return (opts.target or "").strip(), ""


async def _build_schema_graph(
    pool: Pool, scope: WorkspaceScope, target: str | None
) -> tuple[list[DotNode], list[DotEdge]]:
    res = await inspect_schema(
        pool, target or None, repo_key=scope.repo_key, workspace=scope.workspace
    )
    nodes: list[DotNode] = []
    edges: list[DotEdge] = []
    for info in res.tables:
        t = info.table
        nodes.append(DotNode(node_id=t.qualified_name, label=t.name, kind="PG_TABLE"))
        for fk in info.outgoing_fks:
            edges.append(
                DotEdge(
                    source_id=t.qualified_name,
                    target_id=fk.target_table,
                    label=f"FK:{fk.column_name}",
                )
            )
    return nodes, edges


async def _build_fullstack_graph(
    pool: Pool, scope: WorkspaceScope
) -> tuple[list[DotNode], list[DotEdge]]:
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return [], []
    node_map = await load_effective_nodes(pool, ws)
    raw_edges = await load_effective_edges(pool, ws)
    nodes: list[DotNode] = []
    edges: list[DotEdge] = []
    for _, src, tgt, ek, _, _, _ in raw_edges:
        if ek not in _FULLSTACK_EDGES or src not in node_map or tgt not in node_map:
            continue
        s_sym, t_sym = node_map[src], node_map[tgt]
        nodes.append(DotNode(node_id=src, label=s_sym.name, kind=s_sym.kind))
        nodes.append(DotNode(node_id=tgt, label=t_sym.name, kind=t_sym.kind))
        edges.append(DotEdge(source_id=src, target_id=tgt, label=ek))
    return nodes, edges


async def _build_impact_graph(
    pool: Pool, scope: WorkspaceScope, target: str, max_depth: int
) -> tuple[list[DotNode], list[DotEdge]]:
    imp = await compute_impact(
        pool, target, repo_key=scope.repo_key, workspace=scope.workspace, max_depth=max_depth
    )
    if not imp.focal_symbols:
        return [], []
    focal = imp.focal_symbols[0]
    nodes = [DotNode(node_id=focal.symbol_key, label=focal.name, kind=focal.kind)]
    edges: list[DotEdge] = []
    for sym in imp.impacted[:50]:
        nodes.append(DotNode(node_id=sym.symbol_key, label=sym.name, kind=sym.kind))
        edges.append(
            DotEdge(source_id=sym.symbol_key, target_id=focal.symbol_key, label=sym.edge_kind)
        )
    return nodes, edges


async def _build_trace_graph(
    pool: Pool, scope: WorkspaceScope, src: str, tgt: str, max_depth: int
) -> tuple[list[DotNode], list[DotEdge]]:
    tr = await trace_path(
        pool,
        src,
        tgt,
        scope=scope,
        options=TraceOptions(direction="both", max_depth=max_depth),
    )
    nodes = [
        DotNode(node_id=st.symbol.symbol_key, label=st.symbol.name, kind=st.symbol.kind)
        for st in tr.steps
    ]
    edges = [
        DotEdge(
            source_id=tr.steps[i - 1].symbol.symbol_key,
            target_id=tr.steps[i].symbol.symbol_key,
            label=tr.steps[i].edge_kind,
        )
        for i in range(1, len(tr.steps))
    ]
    return nodes, edges


async def render_codegraph_viz(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    options: VizOptions | None = None,
) -> str:
    opts = options or VizOptions()
    left, right = _validate_viz_options(opts)
    graph_name = f"{opts.mode}:{opts.target or scope.repo_key}"
    if opts.mode == "schema":
        nodes, edges = await _build_schema_graph(pool, scope, left)
    elif opts.mode == "impact":
        nodes, edges = await _build_impact_graph(pool, scope, left, opts.max_depth)
    elif opts.mode == "trace":
        nodes, edges = await _build_trace_graph(pool, scope, left, right, opts.max_depth)
    else:
        nodes, edges = await _build_fullstack_graph(pool, scope)
    dot = render_dot_graph(graph_name, nodes, edges)
    return render_svg_from_dot(dot) if opts.fmt == "svg" else dot
