from archmap.metrics import module_sizes
from archmap.paths import rel
from archmap.pygraph import GROUPS, RUST_EXT, PyGraph, group_of, module_path
from archmap.rustgraph import Crate, RustModules, module_file

HEADER = (
    'graph [rankdir=TB, newrank=true, nodesep=0.22, ranksep=0.34, pad=0.15, bgcolor="white",'
    ' fontname="Helvetica", fontsize=11, labeljust=l]',
    'node [shape=box, style="rounded,filled", fontname="Courier", fontsize=11, height=0.3,'
    ' margin="0.10,0.04", penwidth=1.1]',
    "edge [arrowsize=0.55, penwidth=0.9]",
)
BIG, HUGE = 350, 600


def _q(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return '"' + escaped + '"'


def _attrs(**kw: str | float) -> str:
    return "[" + ", ".join(f"{k}={_q(str(v))}" for k, v in kw.items()) + "]"


def size_class(lines: int | None) -> str:
    if lines is None or lines <= BIG:
        return "sz-ok"
    return "sz-big" if lines <= HUGE else "sz-huge"


def _pen(count: int) -> float:
    return 0.9 if count <= 1 else 1.4 if count <= 3 else 2.0 if count <= 7 else 2.6


def _short(group: str) -> str:
    return {"pgdorm": "pgdorm", RUST_EXT: "_pgdorm"}.get(group, group.removeprefix("pgdorm."))


def _group_kind(group: str) -> str:
    if group == RUST_EXT:
        return "rust"
    if group.startswith("pgdorm.migrate"):
        return "migrate"
    return (
        "core"
        if group
        in (
            "pgdorm.model",
            "pgdorm.query",
            "pgdorm.plpgsql",
            "pgdorm.routine",
            "pgdorm.view",
            "pgdorm.trigger",
            "pgdorm.runtime",
        )
        else "surface"
    )


def packages_dot(graph: PyGraph) -> str:
    counts = graph.group_edges()
    clusters = {
        "surface": "public surface",
        "migrate": "pgdorm.migrate (migration toolkit)",
        "core": "ORM core",
    }
    lines = ["digraph packages {", *HEADER]
    for kind, label in clusters.items():
        lines.append(f"subgraph cluster_{kind} {{ style=rounded; label={_q(label)};")
        for group in GROUPS:
            if _group_kind(group) == kind:
                n = len(graph.members(group))
                text = f"{_short(group)}\n{n} module{'s' if n != 1 else ''}"
                lines.append(f"  {_q(group)} {_attrs(label=text, **{'class': 'k-' + kind})};")
        if kind == "core":
            peers = ("pgdorm.view", "pgdorm.routine", "pgdorm.plpgsql", "pgdorm.trigger")
            lines.append("  { rank=same; " + "; ".join(_q(p) for p in peers) + "; }")
        lines.append("}")
    lines.append(
        f"{_q(RUST_EXT)} {_attrs(label='_pgdorm\nRust extension', **{'class': 'k-rust'})};"
    )
    for (src, dst), n in sorted(counts.items()):
        lines.append(f"{_q(src)} -> {_q(dst)} {_attrs(penwidth=_pen(n), **{'class': 'e-dep'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _module_label(module: str, group: str) -> str:
    if module == group:
        return f"{_short(group)}/__init__"
    return module.removeprefix(group + ".")


def modules_dot(graph: PyGraph, groups: tuple[str, ...], name: str) -> str:
    sizes = module_sizes()
    members = {m for g in groups for m in graph.members(g)}
    lines = ["digraph " + _q(name) + " {", *HEADER]
    for group in groups:
        boxed = len(groups) > 1
        if boxed:
            lines.append(
                f"subgraph {_q('cluster_' + group)} {{ style=rounded; label={_q(_short(group))};"
            )
        for module in graph.members(group):
            loc = sizes.get(rel(module_path(module)))
            cls = "k-facade" if module == group else size_class(loc)
            lines.append(
                f"  {_q(module)} {_attrs(label=_module_label(module, group), **{'class': cls})};"
            )
        if boxed:
            lines.append("}")
    inner = [e for g in groups for e in graph.internal_edges(g)]
    cross = [e for e in graph.edges if e.src in members and e.dst in members and e not in inner]
    for e in [*inner, *cross]:
        cls = "e-lazy" if e.lazy else "e-dep"
        lines.append(f"{_q(e.src)} -> {_q(e.dst)} {_attrs(**{'class': cls})};")
    outside = sorted(
        {(e.src, group_of(e.dst)) for e in graph.edges if e.src in members and e.dst not in members}
    )
    if outside:
        lines.append("subgraph uses { rank=sink;")
        for target in sorted({t for _, t in outside}):
            label = _short(target)
            lines.append(f"  {_q('ext:' + target)} {_attrs(label=label, **{'class': 'k-ext'})};")
        lines.append("}")
        for src, target in outside:
            lines.append(f"{_q(src)} -> {_q('ext:' + target)} {_attrs(**{'class': 'e-ext'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def crates_dot(crates: list[Crate]) -> str:
    lines = ["digraph crates {", *HEADER]
    label = "python/pgdorm\n(imports _pgdorm)"
    lines.append(f"{_q('py')} {_attrs(label=label, **{'class': 'k-surface'})};")
    lines.append('subgraph cluster_ws { style=rounded; label="Cargo workspace (crates/)";')
    for c in crates:
        lines.append(f"  {_q(c.name)} {_attrs(label=c.name, **{'class': 'k-rust'})};")
    lines.append("}")
    lines.append(f"{_q('py')} -> {_q('pgdorm-py')} {_attrs(label=' PyO3', **{'class': 'e-dep'})};")
    for c in crates:
        for dst in c.internal:
            lines.append(f"{_q(c.name)} -> {_q(dst)} {_attrs(penwidth=1.6, **{'class': 'e-dep'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"


def rust_modules_dot(mods: RustModules) -> str:
    sizes = module_sizes()
    root = mods.modules[0].split("::", 1)[0]
    lines = ["digraph " + _q(mods.crate) + " {", *HEADER]
    for module in mods.modules:
        path = module_file(mods.crate, module)
        loc = sizes.get(rel(path)) if path else None
        label = "lib.rs" if module == root else module.removeprefix(root + "::")
        cls = "k-facade" if module == root else size_class(loc)
        lines.append(f"{_q(module)} {_attrs(label=label, **{'class': cls})};")
    for src, dst in mods.edges:
        lines.append(f"{_q(src)} -> {_q(dst)} {_attrs(**{'class': 'e-dep'})};")
    lines.append("}")
    return "\n".join(lines) + "\n"
