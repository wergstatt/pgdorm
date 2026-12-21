from collections import Counter

from archmap.pygraph import GROUPS, RUST_EXT, PyGraph, group_of
from archmap.rustgraph import Crate, RustModules

HEADER = (
    "graph [rankdir=TB, newrank=true, compound=true, concentrate=true, nodesep=0.22,"
    ' ranksep=0.34, pad=0.16, bgcolor="white", fontname="Helvetica", fontsize=11, labeljust=l]',
    'node [shape=box, style="rounded,filled", fontname="Courier", fontsize=11, height=0.30,'
    ' margin="0.10,0.04", penwidth=1.1]',
    "edge [arrowsize=0.52, penwidth=0.9]",
)
PACKAGES_HEADER = (
    "graph [rankdir=TB, newrank=true, compound=true, concentrate=true, nodesep=0.26,"
    ' ranksep=0.44, pad=0.18, bgcolor="white", fontname="Helvetica", fontsize=11, labeljust=l]',
    'node [shape=box, style="rounded,filled", fontname="Courier", fontsize=10, height=0.34,'
    ' margin="0.10,0.05", penwidth=1.1]',
    "edge [arrowsize=0.52, penwidth=0.9]",
)
RUST_HEADER = (
    "graph [rankdir=TB, newrank=true, compound=true, concentrate=true, nodesep=0.20,"
    ' ranksep=0.36, pad=0.16, bgcolor="white", fontname="Helvetica", fontsize=11, labeljust=l]',
    'node [shape=box, style="rounded,filled", fontname="Courier", fontsize=10, height=0.28,'
    ' margin="0.09,0.04", penwidth=1.0]',
    "edge [arrowsize=0.48, penwidth=0.85]",
)

_PACKAGE_CLUSTERS: tuple[tuple[str, str, str, str, bool], ...] = (
    ("codegraph", "pgdorm.codegraph", "c-codegraph", "k-codegraph", True),
    ("testing", "pgdorm.testing", "c-testing", "k-testing", False),
    ("facades", "public facades", "c-facades", "k-surface", False),
    ("migrate", "pgdorm.migrate", "c-migrate", "k-migrate", True),
    ("runtime", "pgdorm.runtime", "c-runtime", "k-core", True),
    ("query", "pgdorm.query", "c-query", "k-core", True),
    ("model", "pgdorm.model", "c-model", "k-core", True),
    ("foundation", "foundation", "c-foundation", "k-rust", False),
)
_PACKAGE_BANDS: tuple[tuple[str, ...], ...] = (
    ("pgdorm.codegraph", "pgdorm.testing"),
    ("pgdorm.migrate", "pgdorm.runtime"),
    ("pgdorm.query", "pgdorm.model"),
    ("pgdorm.enums", RUST_EXT),
)


def _q(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return '"' + escaped + '"'


def _attrs(**kw: str | float) -> str:
    return "[" + ", ".join(f"{k}={_q(str(v))}" for k, v in kw.items()) + "]"


def _pen(count: int) -> float:
    return 0.9 if count <= 1 else 1.35 if count <= 3 else 1.9 if count <= 7 else 2.5


def _short(group: str) -> str:
    return {"pgdorm": "pgdorm", RUST_EXT: "_pgdorm"}.get(group, group.removeprefix("pgdorm."))


def _group_cluster(group: str) -> str:
    if group in (RUST_EXT, "pgdorm.enums"):
        return "foundation"
    if group in ("pgdorm", "pgdorm.typing"):
        return "facades"
    top = group.removeprefix("pgdorm.").split(".", 1)[0]
    return top if top in {"codegraph", "testing", "migrate", "runtime", "query"} else "model"


def _instability_labels(counts: Counter[tuple[str, str]]) -> dict[str, str]:
    deps: dict[str, set[str]] = {}
    users: dict[str, set[str]] = {}
    for src, dst in counts:
        deps.setdefault(src, set()).add(dst)
        users.setdefault(dst, set()).add(src)
    labels: dict[str, str] = {}
    for grp in GROUPS:
        ce, ca = len(deps.get(grp, ())), len(users.get(grp, ()))
        labels[grp] = f"I={ce / (ca + ce):.2f}" if ca + ce else "I=—"
    return labels


def _package_node_line(
    graph: PyGraph,
    group: str,
    cid: str,
    node_cls: str,
    inst: dict[str, str],
) -> str:
    if group == RUST_EXT:
        text = f"_pgdorm\nRust ext · {inst[group]}"
        return f"{_q(group)} {_attrs(label=text, **{'class': 'k-rust'})};"
    short = _short(group)
    if cid in {"codegraph", "migrate", "runtime", "query", "model"} and short != cid:
        short = short.removeprefix(f"{cid}.")
    n = len(graph.members(group))
    text = f"{short}\n{n} mod · {inst[group]}"
    cls = "k-facade" if group == "pgdorm" else node_cls
    return f"{_q(group)} {_attrs(label=text, **{'class': cls})};"


def _emit_facade_cluster_rows(
    graph: PyGraph,
    cid: str,
    ncls: str,
    members: list[str],
    inst: dict[str, str],
) -> list[str]:
    facade = members[-1]
    sub = [m for m in members if m != facade]
    n = len(graph.members(facade))
    facade_text = f"{_short(facade)}\n{n} mod · {inst[facade]}"
    lines = [f"  {_q(facade)} {_attrs(label=facade_text, **{'class': 'k-facade'})};"]
    mid = (len(sub) + 1) // 2
    for row in (sub[mid:], sub[:mid]):
        if row:
            nodes = " ".join(_package_node_line(graph, m, cid, ncls, inst) for m in row)
            lines.append(f"  {{ rank=same; {nodes} }}")
    return lines


def _emit_plain_cluster_rows(
    graph: PyGraph,
    cid: str,
    ncls: str,
    members: list[str],
    inst: dict[str, str],
) -> list[str]:
    lines = ["  " + _package_node_line(graph, m, cid, ncls, inst) for m in members]
    if cid in {"foundation", "facades"} and len(members) > 1:
        joined = " ".join(f"{_q(m)};" for m in members)
        lines.append(f"  {{ rank=same; {joined} }}")
    return lines


def _emit_package_cluster(
    graph: PyGraph,
    spec: tuple[str, str, str, str, bool],
    inst: dict[str, str],
) -> list[str]:
    cid, label, ccls, ncls, has_facade = spec
    members = [grp for grp in GROUPS if _group_cluster(grp) == cid]
    lines = [
        f'subgraph cluster_{cid} {{ style="rounded,filled"; class={_q(ccls)}; label={_q(label)};'
    ]
    if has_facade and len(members) > 2:
        lines.extend(_emit_facade_cluster_rows(graph, cid, ncls, members, inst))
    else:
        lines.extend(_emit_plain_cluster_rows(graph, cid, ncls, members, inst))
    lines.append("}")
    return lines


def packages_dot(graph: PyGraph) -> str:
    counts = graph.group_edges()
    inst = _instability_labels(counts)
    lines = ["digraph packages {", *PACKAGES_HEADER]
    for spec in _PACKAGE_CLUSTERS:
        lines.extend(_emit_package_cluster(graph, spec, inst))
    for band in _PACKAGE_BANDS:
        joined = " ".join(f"{_q(g)};" for g in band)
        lines.append(f"{{ rank=same; {joined} }}")
    for (src, dst), n in sorted(counts.items()):
        lines.append(f"{_q(src)} -> {_q(dst)} {_attrs(penwidth=_pen(n), **{'class': 'e-dep'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _module_label(module: str, group: str) -> str:
    if module == group:
        return f"{_short(group)}/__init__"
    return module.removeprefix(group + ".")


def _emit_group_nodes(graph: PyGraph, groups: tuple[str, ...]) -> list[str]:
    boxed = len(groups) > 1
    lines: list[str] = []
    for group in groups:
        if boxed:
            lines.append(
                f"subgraph {_q('cluster_' + group)} "
                f'{{ style="rounded,filled"; class="c-sub"; label={_q(_short(group))};'
            )
        for module in graph.members(group):
            cls = "k-facade" if module == group else "k-mod"
            lines.append(
                f"  {_q(module)} {_attrs(label=_module_label(module, group), **{'class': cls})};"
            )
        if boxed:
            lines.append("}")
    return lines


def _emit_outside_edges(graph: PyGraph, members: set[str]) -> list[str]:
    outside = sorted(
        {(e.src, group_of(e.dst)) for e in graph.edges if e.src in members and e.dst not in members}
    )
    if not outside:
        return []
    lines = ["subgraph uses { rank=sink;"]
    for target in sorted({t for _, t in outside}):
        lines.append(
            f"  {_q('ext:' + target)} {_attrs(label=_short(target), **{'class': 'k-ext'})};"
        )
    lines.append("}")
    for src, target in outside:
        lines.append(f"{_q(src)} -> {_q('ext:' + target)} {_attrs(**{'class': 'e-ext'})};")
    return lines


def modules_dot(graph: PyGraph, groups: tuple[str, ...], name: str) -> str:
    members = {m for g in groups for m in graph.members(g)}
    inner = [e for g in groups for e in graph.internal_edges(g)]
    cross = [e for e in graph.edges if e.src in members and e.dst in members and e not in inner]
    edge_lines = [
        f"{_q(e.src)} -> {_q(e.dst)} {_attrs(**{'class': 'e-lazy' if e.lazy else 'e-dep'})};"
        for e in [*inner, *cross]
    ]
    lines = [
        "digraph " + _q(name) + " {",
        *HEADER,
        *_emit_group_nodes(graph, groups),
        *edge_lines,
        *_emit_outside_edges(graph, members),
        "}",
    ]
    return "\n".join(lines) + "\n"


def crates_dot(crates: list[Crate]) -> str:
    lines = ["digraph crates {", *HEADER]
    label = "python/pgdorm\n(imports _pgdorm)"
    lines.append(f"{_q('py')} {_attrs(label=label, **{'class': 'k-surface'})};")
    lines.append(
        'subgraph cluster_ws { style="rounded,filled"; class="c-rust";'
        ' label="Cargo workspace (crates/)";'
    )
    for c in crates:
        lines.append(f"  {_q(c.name)} {_attrs(label=c.name, **{'class': 'k-rust'})};")
    lines.append("}")
    lines.append(f"{_q('py')} -> {_q('pgdorm-py')} {_attrs(label=' PyO3', **{'class': 'e-ffi'})};")
    for c in crates:
        for dst in c.internal:
            lines.append(f"{_q(c.name)} -> {_q(dst)} {_attrs(penwidth=1.6, **{'class': 'e-dep'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _emit_rust_namespace(root: str, ns: str, members: list[str]) -> list[str]:
    if len(members) < 2:
        module = members[0]
        label = module.removeprefix(root + "::")
        return [f"{_q(module)} {_attrs(label=label, **{'class': 'k-mod'})};"]
    lines = [
        f'subgraph {_q("cluster_" + ns)} {{ style="rounded,filled"; class="c-rust"; label={_q(ns)};'
    ]
    for module in members:
        rest = module.removeprefix(f"{root}::{ns}")
        label = "mod.rs" if not rest else rest.removeprefix("::")
        cls = "k-facade" if not rest else "k-mod"
        lines.append(f"  {_q(module)} {_attrs(label=label, **{'class': cls})};")
    lines.append("}")
    return lines


def rust_modules_dot(mods: RustModules) -> str:
    root = mods.modules[0].split("::", 1)[0]
    by_ns: dict[str, list[str]] = {}
    for module in mods.modules:
        if module == root:
            continue
        ns = module.removeprefix(root + "::").split("::", 1)[0]
        by_ns.setdefault(ns, []).append(module)
    lines = [
        "digraph " + _q(mods.crate) + " {",
        *RUST_HEADER,
        f"{_q(root)} {_attrs(label='lib.rs', **{'class': 'k-facade'})};",
    ]
    for ns, members in sorted(by_ns.items()):
        lines.extend(_emit_rust_namespace(root, ns, members))
    # Drop upward child -> root (lib.rs) re-export edges so `tred` reduces transitive wires cleanly.
    lines.extend(
        f"{_q(src)} -> {_q(dst)} {_attrs(**{'class': 'e-dep'})};"
        for src, dst in mods.edges
        if dst != root
    )
    lines.append("}")
    return "\n".join(lines) + "\n"
