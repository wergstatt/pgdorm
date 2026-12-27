"""Graphviz DOT and SVG visualization rendering for Python + PostgreSQL CodeGraph."""

import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.codegraph._query._audit import inspect_schema
from pgdorm.codegraph._query._impact import compute_impact
from pgdorm.codegraph._query._models import (
    SymbolMatch,
    TraceOptions,
    VizOptions,
    WorkspaceScope,
    is_doc_path,
    is_migration_path,
    is_test_path,
)
from pgdorm.codegraph._query._overlay import (
    load_effective_edges,
    load_effective_nodes,
    lookup_symbol_candidates,
    resolve_workspace,
)
from pgdorm.codegraph._query._trace import trace_path
from pgdorm.runtime import Pool

_VALID_MODES: frozenset[str] = frozenset(
    {"dataflow", "schema", "layers", "package", "calls", "impact", "trace"}
)
_VALID_FORMATS: frozenset[str] = frozenset({"dot", "svg"})
_KIND_FILL: dict[str, str] = {
    "PG_TABLE": "#E8F4FD",
    "TYPE_TABLE": "#EBF5FB",
    "ENTRYPOINT": "#EBF7EC",
    "FUNCTION": "#F5F5F5",
    "METHOD": "#F5F5F5",
    "CLASS": "#FEF9E7",
    "SQL_SHAPE": "#F4ECF7",
}
_DATAFLOW_EDGES: frozenset[str] = frozenset(
    {"READS_TABLE", "WRITES_TABLE", "EXECUTES_SQL_SHAPE", "FK_REFERENCES"}
)
_CALL_EDGES: frozenset[str] = frozenset({"CALLS", "INSTANTIATES"})
_LAYER_EDGES: frozenset[str] = frozenset({"IMPORTS", "CALLS", "EXTENDS", "INSTANTIATES"})


@dataclass(frozen=True, kw_only=True, slots=True)
class DotNode:
    node_id: str
    label: str
    kind: str = ""
    fillcolor: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class DotEdge:
    source_id: str
    target_id: str
    label: str = ""
    color: str = ""
    style: str = ""


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _complexity_heat_fill(max_c: int) -> str:
    if max_c > 15:
        return "#FADBD8"
    if max_c >= 11:
        return "#FDEBD0"
    if max_c >= 6:
        return "#FEF9E7"
    return "#EBF7EC"


def _package_layer_name(file_path: str) -> str:
    norm = file_path.replace("\\", "/").lstrip("./")
    for prefix in ("python/", "src/"):
        if norm.startswith(prefix):
            norm = norm[len(prefix) :]
            break
    parts = [p for p in norm.split("/") if p]
    if len(parts) >= 3:
        return f"{parts[0]}.{parts[1]}"
    if len(parts) == 2:
        return parts[0]
    return parts[0].removesuffix(".py") if parts else "root"


def _format_dot_edge(edge: DotEdge) -> str:
    attrs: list[str] = []
    if edge.label:
        attrs.append(f'label="{_esc(edge.label)}"')
    if edge.color:
        attrs.append(f'color="{_esc(edge.color)}"')
    if edge.style:
        attrs.append(f'style="{_esc(edge.style)}"')
    attr_s = f" [{', '.join(attrs)}]" if attrs else ""
    return f'  "{_esc(edge.source_id)}" -> "{_esc(edge.target_id)}"{attr_s};'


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
            fill = node.fillcolor or _KIND_FILL.get(node.kind, "#FFFFFF")
            lines.append(
                f'  "{_esc(node.node_id)}" [label="{_esc(node.label)}", fillcolor="{fill}"];'
            )
    seen_edges: set[tuple[str, str, str]] = set()
    for edge in edges:
        key = (edge.source_id, edge.target_id, edge.label)
        if key not in seen_edges:
            seen_edges.add(key)
            lines.append(_format_dot_edge(edge))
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


def _format_schema_node_label(
    tbl: SymbolMatch,
    columns: Sequence[SymbolMatch],
    mig_count: int,
) -> tuple[str, str]:
    is_tt = "TypeTable" in tbl.signature
    badges: list[str] = []
    if is_tt:
        badges.append("TypeTable")
    if tbl.metadata.is_read_only:
        badges.append("read_only")
    if mig_count > 0:
        badges.append(f"migrations:{mig_count}")
    schema = tbl.metadata.schema_name or "public"
    header = f"{schema}.{tbl.name}" + (f" [{', '.join(badges)}]" if badges else "")
    col_lines: list[str] = []
    for col in columns[:8]:
        tags = [t for flag, t in ((col.metadata.is_pk, "PK"), (col.metadata.is_fk, "FK")) if flag]
        tag_s = f" [{','.join(tags)}]" if tags else ""
        col_lines.append(f"{col.name}{tag_s}")
    if len(columns) > 8:
        col_lines.append(f"(+{len(columns) - 8} more)")
    label = "\n".join([header, *col_lines])
    return label, ("TYPE_TABLE" if is_tt else "PG_TABLE")


async def _build_schema_graph(
    pool: Pool, scope: WorkspaceScope, target: str | None
) -> tuple[list[DotNode], list[DotEdge]]:
    res = await inspect_schema(
        pool, target or None, repo_key=scope.repo_key, workspace=scope.workspace
    )
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    mig_counts: dict[str, int] = {}
    if ws is not None:
        for fp, _, tgt, ek, _, _, detail in await load_effective_edges(pool, ws):
            if ek == "WRITES_TABLE" and (detail == "migration_op" or is_migration_path(fp)):
                mig_counts[tgt] = mig_counts.get(tgt, 0) + 1
    nodes: list[DotNode] = []
    edges: list[DotEdge] = []
    for info in res.tables:
        t = info.table
        label, kind = _format_schema_node_label(t, info.columns, mig_counts.get(t.symbol_key, 0))
        nodes.append(DotNode(node_id=t.qualified_name, label=label, kind=kind))
        for fk in info.outgoing_fks:
            edges.append(
                DotEdge(
                    source_id=t.qualified_name,
                    target_id=fk.target_table,
                    label=f"FK:{fk.column_name}",
                )
            )
    return nodes, edges


def _has_path(adj: Mapping[str, set[str]], start: str, goal: str) -> bool:
    seen: set[str] = {start}
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur == goal:
            return True
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


def _detect_cycle_edges(pkg_edges: Mapping[tuple[str, str], int]) -> set[tuple[str, str]]:
    adj: dict[str, set[str]] = {}
    for src, tgt in pkg_edges:
        adj.setdefault(src, set()).add(tgt)
    return {(src, tgt) for src, tgt in pkg_edges if src != tgt and _has_path(adj, tgt, src)}


def _aggregate_layer_nodes(
    node_map: Mapping[str, SymbolMatch],
) -> tuple[dict[str, int], dict[str, int]]:
    pkg_max_c: dict[str, int] = {}
    pkg_counts: dict[str, int] = {}
    for sym in node_map.values():
        if is_test_path(sym.file_path) or is_doc_path(sym.file_path):
            continue
        pkg = _package_layer_name(sym.file_path)
        pkg_counts[pkg] = pkg_counts.get(pkg, 0) + 1
        c_val = sym.cognitive_complexity or 0
        if c_val >= pkg_max_c.get(pkg, 0):
            pkg_max_c[pkg] = c_val
    return pkg_counts, pkg_max_c


def _aggregate_layer_edges(
    node_map: Mapping[str, SymbolMatch],
    raw_edges: Sequence[tuple[str, str, str, str, int, int, str]],
) -> dict[tuple[str, str], int]:
    pkg_edges: dict[tuple[str, str], int] = {}
    for _, src, tgt, ek, _, _, _ in raw_edges:
        if ek not in _LAYER_EDGES or src not in node_map or tgt not in node_map:
            continue
        s_sym, t_sym = node_map[src], node_map[tgt]
        if is_test_path(s_sym.file_path) or is_test_path(t_sym.file_path):
            continue
        sp, tp = _package_layer_name(s_sym.file_path), _package_layer_name(t_sym.file_path)
        if sp != tp:
            pkg_edges[(sp, tp)] = pkg_edges.get((sp, tp), 0) + 1
    return pkg_edges


async def _build_layers_graph(
    pool: Pool, scope: WorkspaceScope
) -> tuple[list[DotNode], list[DotEdge]]:
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return [], []
    node_map = await load_effective_nodes(pool, ws)
    raw_edges = await load_effective_edges(pool, ws)
    pkg_counts, pkg_max_c = _aggregate_layer_nodes(node_map)
    pkg_edges = _aggregate_layer_edges(node_map, raw_edges)
    cyclic = _detect_cycle_edges(pkg_edges)
    nodes = [
        DotNode(
            node_id=pkg,
            label=f"{pkg}\nsyms={pkg_counts[pkg]} max_c={pkg_max_c.get(pkg, 0)}",
            fillcolor=_complexity_heat_fill(pkg_max_c.get(pkg, 0)),
        )
        for pkg in sorted(pkg_counts)
    ]
    edges = [
        DotEdge(
            source_id=sp,
            target_id=tp,
            label=f"{cnt} (CYCLE)" if (sp, tp) in cyclic else str(cnt),
            color="#C0392B" if (sp, tp) in cyclic else "",
            style="bold" if (sp, tp) in cyclic else "",
        )
        for (sp, tp), cnt in sorted(pkg_edges.items())
    ]
    return nodes, edges


def _should_skip_dataflow_pair(
    s_sym: SymbolMatch,
    t_sym: SymbolMatch,
    *,
    calls_only: bool,
    focal_key: str | None,
) -> bool:
    if focal_key is not None and focal_key not in (s_sym.symbol_key, t_sym.symbol_key):
        return True
    return calls_only and (is_test_path(s_sym.file_path) or is_test_path(t_sym.file_path))


async def _build_dataflow_graph(
    pool: Pool, scope: WorkspaceScope, *, calls_only: bool, target: str
) -> tuple[list[DotNode], list[DotEdge]]:
    ws = await resolve_workspace(pool, repo_key=scope.repo_key, workspace=scope.workspace)
    if ws is None:
        return [], []
    node_map = await load_effective_nodes(pool, ws)
    raw_edges = await load_effective_edges(pool, ws)
    allowed = _CALL_EDGES if calls_only else _DATAFLOW_EDGES
    cands = await lookup_symbol_candidates(pool, ws, target) if target else []
    focal_key = cands[0].symbol_key if cands else None
    nodes: list[DotNode] = []
    edges: list[DotEdge] = []
    for _, src, tgt, ek, _, _, _ in raw_edges:
        if ek not in allowed or src not in node_map or tgt not in node_map:
            continue
        s_sym, t_sym = node_map[src], node_map[tgt]
        if _should_skip_dataflow_pair(s_sym, t_sym, calls_only=calls_only, focal_key=focal_key):
            continue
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
    elif opts.mode in ("layers", "package"):
        nodes, edges = await _build_layers_graph(pool, scope)
    elif opts.mode == "impact":
        nodes, edges = await _build_impact_graph(pool, scope, left, opts.max_depth)
    elif opts.mode == "trace":
        nodes, edges = await _build_trace_graph(pool, scope, left, right, opts.max_depth)
    elif opts.mode == "calls":
        nodes, edges = await _build_dataflow_graph(pool, scope, calls_only=True, target=left)
    else:
        nodes, edges = await _build_dataflow_graph(pool, scope, calls_only=False, target=left)
    dot = render_dot_graph(graph_name, nodes, edges)
    return render_svg_from_dot(dot) if opts.fmt == "svg" else dot
