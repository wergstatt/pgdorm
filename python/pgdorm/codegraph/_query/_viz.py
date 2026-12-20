"""Pure-Python Graphviz DOT generator and optional `tred`/`dot` SVG exporter."""

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pgdorm.codegraph._query._audit import inspect_schema, load_effective_graph_slice
from pgdorm.codegraph._query._impact import compute_impact
from pgdorm.codegraph._query._overlay import resolve_workspace_scope
from pgdorm.codegraph._query._trace import TraceOptions, trace_path
from pgdorm.codegraph._schema import EdgeKindType, NodeKindType
from pgdorm.codegraph._sync import WorkspaceScope
from pgdorm.runtime import Pool

VizMode = Literal["fullstack", "schema", "impact", "trace"]
VizFormat = Literal["dot", "svg"]


@dataclass(frozen=True, kw_only=True, slots=True)
class VizOptions:
    """Diagram mode, target selector, output format, and depth for `render_codegraph_viz`."""

    mode: VizMode = "fullstack"
    target: str | None = None
    fmt: VizFormat = "dot"
    max_depth: int = 4


_DEFAULT_VIZ_OPTIONS = VizOptions()

_FULLSTACK_NODE_KINDS: tuple[NodeKindType, ...] = (
    NodeKindType.PG_TABLE,
    NodeKindType.ENTRYPOINT,
    NodeKindType.FUNCTION,
    NodeKindType.METHOD,
    NodeKindType.STRUCT,
    NodeKindType.SQL_SHAPE,
    NodeKindType.DOC_SECTION,
)

_FULLSTACK_EDGE_KINDS: tuple[EdgeKindType, ...] = (
    EdgeKindType.FFI_BINDS,
    EdgeKindType.READS_TABLE,
    EdgeKindType.WRITES_TABLE,
    EdgeKindType.FK_REFERENCES,
    EdgeKindType.EXECUTES_SHAPE,
    EdgeKindType.DOCUMENTS,
    EdgeKindType.CALLS,
)

_KIND_COLORS: dict[str, str] = {
    "PG_TABLE": "#dbeafe",
    "PG_COLUMN": "#eff6ff",
    "PG_CONSTRAINT": "#e0e7ff",
    "ENTRYPOINT": "#dcfce7",
    "SQL_SHAPE": "#fef3c7",
    "STRUCT": "#fee2e2",
    "DOC_SECTION": "#f3e8ff",
}


class GraphvizRunner(Protocol):
    """Callable piping text through a Graphviz CLI binary and returning stdout."""

    def __call__(self, argv: Sequence[str], stdin_text: str) -> str: ...


@dataclass(frozen=True, kw_only=True, slots=True)
class DotNode:
    node_id: str
    label: str
    kind: str


@dataclass(frozen=True, kw_only=True, slots=True)
class DotEdge:
    source_id: str
    target_id: str
    label: str


def _escape_dot(raw: str) -> str:
    return raw.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render_dot_graph(
    title: str,
    nodes: Sequence[DotNode],
    edges: Sequence[DotEdge],
) -> str:
    """Render a deterministic Graphviz DOT digraph in pure Python."""
    lines = [
        f'digraph "{_escape_dot(title)}" {{',
        "  rankdir=LR;",
        '  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10];',
        '  edge [fontname="Helvetica", fontsize=9];',
    ]
    seen_nodes: dict[str, DotNode] = {n.node_id: n for n in nodes}
    for nid in sorted(seen_nodes):
        node = seen_nodes[nid]
        fill = _KIND_COLORS.get(node.kind, "#f8fafc")
        lines.append(
            f'  "{_escape_dot(nid)}" [label="{_escape_dot(node.label)}", fillcolor="{fill}"];'
        )
    seen_edges: set[tuple[str, str, str]] = set()
    for edge in sorted(edges, key=lambda e: (e.source_id, e.target_id, e.label)):
        key = (edge.source_id, edge.target_id, edge.label)
        if key in seen_edges:
            continue
        seen_edges.add(key)
        lines.append(
            f'  "{_escape_dot(edge.source_id)}" -> "{_escape_dot(edge.target_id)}" '
            f'[label="{_escape_dot(edge.label)}"];'
        )
    lines.append("}")
    return "\n".join(lines)


def _default_graphviz_runner(argv: Sequence[str], stdin_text: str) -> str:
    try:
        proc = subprocess.run(  # noqa: S603
            list(argv),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ValueError(f"Graphviz binary {argv[0]!r} is not available: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise ValueError(f"Graphviz command {argv[0]!r} failed: {detail}")
    return proc.stdout


def render_svg_from_dot(dot_source: str, *, runner: GraphvizRunner | None = None) -> str:
    """Reduce transitive edges with `tred` and render SVG via `dot -Tsvg`."""
    exec_fn = runner if runner is not None else _default_graphviz_runner
    reduced = exec_fn(["tred"], dot_source)
    return exec_fn(["dot", "-Tsvg"], reduced)


async def _build_schema_dot(pool: Pool, scope: WorkspaceScope, target: str | None) -> str:
    schema = await inspect_schema(pool, target, repo_key=scope.repo_key, workspace=scope.workspace)
    nodes: list[DotNode] = []
    edges: list[DotEdge] = []
    key_by_name = {tbl.table.name: tbl.table.symbol_key for tbl in schema.tables}
    for tbl in schema.tables:
        tkey = tbl.table.symbol_key
        col_summary = ", ".join(c.name for c in tbl.columns[:6])
        label = f"{tbl.table.name}\n({col_summary})" if col_summary else tbl.table.name
        nodes.append(DotNode(node_id=tkey, label=label, kind="PG_TABLE"))
        for fk in tbl.outgoing_fks:
            tgt_id = key_by_name.get(fk.target_table, f"tbl:{fk.target_table}")
            nodes.append(DotNode(node_id=tgt_id, label=fk.target_table, kind="PG_TABLE"))
            edges.append(DotEdge(source_id=tkey, target_id=tgt_id, label=f"FK:{fk.column_name}"))
        for rdr in tbl.readers[:8]:
            nodes.append(DotNode(node_id=rdr.symbol_key, label=rdr.name, kind=rdr.kind))
            edges.append(DotEdge(source_id=rdr.symbol_key, target_id=tkey, label="READS_TABLE"))
        for wrt in tbl.writers[:8]:
            nodes.append(DotNode(node_id=wrt.symbol_key, label=wrt.name, kind=wrt.kind))
            edges.append(DotEdge(source_id=wrt.symbol_key, target_id=tkey, label="WRITES_TABLE"))
    return render_dot_graph(f"schema:{scope.repo_key}", nodes, edges)


async def _build_impact_dot(pool: Pool, scope: WorkspaceScope, options: VizOptions) -> str:
    if not options.target:
        raise ValueError("Viz mode 'impact' requires --target <symbol>.")
    res = await compute_impact(
        pool,
        options.target,
        repo_key=scope.repo_key,
        workspace=scope.workspace,
        max_depth=options.max_depth,
    )
    nodes = [
        DotNode(node_id=s.symbol_key, label=f"{s.name} ({s.kind})", kind=s.kind)
        for s in (*res.focal_symbols, *res.impacted[:50])
    ]
    focal_id = res.focal_symbols[0].symbol_key if res.focal_symbols else ""
    edges = [
        DotEdge(source_id=s.symbol_key, target_id=focal_id, label=s.edge_kind or "IMPACTS")
        for s in res.impacted[:50]
        if focal_id
    ]
    return render_dot_graph(f"impact:{options.target}", nodes, edges)


async def _build_trace_dot(pool: Pool, scope: WorkspaceScope, options: VizOptions) -> str:
    raw = options.target or ""
    if "->" not in raw:
        raise ValueError("Viz mode 'trace' requires --target 'source->target'.")
    src, dst = (p.strip() for p in raw.split("->", maxsplit=1))
    if not src or not dst:
        raise ValueError("Viz mode 'trace' requires --target 'source->target'.")
    res = await trace_path(
        pool, src, dst, scope=scope, options=TraceOptions(max_depth=options.max_depth)
    )
    nodes = [
        DotNode(
            node_id=step.symbol.symbol_key,
            label=f"{step.symbol.name} ({step.symbol.kind})",
            kind=step.symbol.kind,
        )
        for step in res.steps
    ]
    edges = [
        DotEdge(
            source_id=res.steps[i - 1].symbol.symbol_key,
            target_id=res.steps[i].symbol.symbol_key,
            label=res.steps[i].edge_kind,
        )
        for i in range(1, len(res.steps))
    ]
    return render_dot_graph(f"trace:{src}->{dst}", nodes, edges)


async def _build_fullstack_dot(pool: Pool, scope: WorkspaceScope) -> str:
    resolved = await resolve_workspace_scope(pool, scope)
    if resolved is None:
        return render_dot_graph(f"fullstack:{scope.repo_key}", (), ())
    node_map, edges = await load_effective_graph_slice(
        pool, resolved, node_kinds=_FULLSTACK_NODE_KINDS, edge_kinds=_FULLSTACK_EDGE_KINDS
    )
    dot_nodes: list[DotNode] = []
    dot_edges: list[DotEdge] = []
    for edge in edges[:120]:
        src = node_map.get(edge.source_key)
        tgt = node_map.get(edge.target_key)
        if src is None or tgt is None:
            continue
        dot_nodes.append(
            DotNode(node_id=src.symbol_key, label=f"{src.name} ({src.kind})", kind=src.kind)
        )
        dot_nodes.append(
            DotNode(node_id=tgt.symbol_key, label=f"{tgt.name} ({tgt.kind})", kind=tgt.kind)
        )
        dot_edges.append(
            DotEdge(source_id=src.symbol_key, target_id=tgt.symbol_key, label=edge.edge_kind)
        )
    return render_dot_graph(f"fullstack:{scope.repo_key}", dot_nodes, dot_edges)


async def render_codegraph_viz(
    pool: Pool,
    *,
    scope: WorkspaceScope,
    options: VizOptions = _DEFAULT_VIZ_OPTIONS,
    runner: GraphvizRunner | None = None,
) -> str:
    """Render a Graphviz DOT or SVG diagram for `fullstack`, `schema`, `impact`, or `trace`."""
    if options.mode not in ("fullstack", "schema", "impact", "trace"):
        raise ValueError(
            f"Unsupported viz mode {options.mode!r}; expected fullstack|schema|impact|trace."
        )
    if options.fmt not in ("dot", "svg"):
        raise ValueError(f"Unsupported viz format {options.fmt!r}; expected dot|svg.")
    if options.mode == "schema":
        dot_text = await _build_schema_dot(pool, scope, options.target)
    elif options.mode == "impact":
        dot_text = await _build_impact_dot(pool, scope, options)
    elif options.mode == "trace":
        dot_text = await _build_trace_dot(pool, scope, options)
    else:
        dot_text = await _build_fullstack_dot(pool, scope)
    return render_svg_from_dot(dot_text, runner=runner) if options.fmt == "svg" else dot_text
