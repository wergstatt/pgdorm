import ast
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from archmap.paths import PKG_ROOT

RUST_EXT = "pgdorm._pgdorm"
# Bottom-up order of the groups drawn on the package map (mirrors [tool.importlinter]).
GROUPS = (
    RUST_EXT,
    "pgdorm._compat",
    "pgdorm.enums",
    "pgdorm.model._expr",
    "pgdorm.model._fields",
    "pgdorm.model._rules",
    "pgdorm.model._schema",
    "pgdorm.model",
    "pgdorm.query._clauses",
    "pgdorm.query._ast",
    "pgdorm.query._compile",
    "pgdorm.query._internal",
    "pgdorm.query",
    "pgdorm.runtime._primitives",
    "pgdorm.runtime._sql_cov",
    "pgdorm.runtime._exec",
    "pgdorm.runtime._pool",
    "pgdorm.runtime",
    "pgdorm.migrate.enums",
    "pgdorm.migrate._catalog",
    "pgdorm.migrate._plan",
    "pgdorm.migrate._exec",
    "pgdorm.migrate._cli",
    "pgdorm.migrate",
    "pgdorm.typing",
    "pgdorm",
    "pgdorm.testing",
    "pgdorm.codegraph._extract",
    "pgdorm.codegraph._schema",
    "pgdorm.codegraph._sync",
    "pgdorm.codegraph._query",
    "pgdorm.codegraph._cli",
    "pgdorm.codegraph",
)
_LAYERED_PACKAGES = frozenset({"model", "query", "runtime", "migrate", "codegraph"})


@dataclass(frozen=True, kw_only=True, slots=True)
class Edge:
    src: str
    dst: str
    lazy: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class PyGraph:
    modules: tuple[str, ...]
    edges: tuple[Edge, ...]

    def group_edges(self) -> Counter[tuple[str, str]]:
        """Number of importing modules per (group, imported group) pair."""
        pairs = {(e.src, group_of(e.dst)) for e in self.edges if group_of(e.src) != group_of(e.dst)}
        return Counter((group_of(src), dst) for src, dst in pairs)

    def internal_edges(self, group: str) -> list[Edge]:
        return [e for e in self.edges if group_of(e.src) == group and group_of(e.dst) == group]

    def members(self, group: str) -> list[str]:
        return [m for m in self.modules if group_of(m) == group]


def group_of(module: str) -> str:
    """The drawn group of a module: a subpackage, a depth-3 sub-layer, or a top-level module."""
    if module == RUST_EXT:
        return RUST_EXT
    parts = module.split(".")
    if len(parts) >= 3 and parts[1] in _LAYERED_PACKAGES and parts[2] != "__main__":
        return ".".join(parts[:3])
    return ".".join(parts[:2])


def module_path(module: str) -> Path:
    base = PKG_ROOT.joinpath(*module.split(".")[1:])
    return base / "__init__.py" if base.is_dir() else base.with_suffix(".py")


def _rust_importers() -> set[str]:
    # grimp only sees `.py` files, so imports of the compiled extension are found by AST.
    found: set[str] = set()
    for path in sorted(PKG_ROOT.rglob("*.py")):
        rel = path.relative_to(PKG_ROOT).with_suffix("")
        parts = [p for p in rel.parts if p != "__init__"]
        module = ".".join(["pgdorm", *parts])
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.ImportFrom)
                and (
                    node.module == RUST_EXT
                    or (node.module == "pgdorm" and any(a.name == "_pgdorm" for a in node.names))
                )
            ) or (isinstance(node, ast.Import) and any(a.name == RUST_EXT for a in node.names)):
                found.add(module)
    return found


@cache
def python_graph() -> PyGraph:
    import grimp  # noqa: PLC0415

    graph = grimp.build_graph("pgdorm", cache_dir=None)
    edges: list[Edge] = []
    for src in sorted(graph.modules):
        for dst in sorted(graph.find_modules_directly_imported_by(src)):
            details = graph.get_import_details(importer=src, imported=dst)
            lazy = bool(details) and all(d["is_lazy"] for d in details)
            edges.append(Edge(src=src, dst=dst, lazy=lazy))
    edges += [Edge(src=m, dst=RUST_EXT, lazy=False) for m in sorted(_rust_importers())]
    return PyGraph(modules=tuple(sorted(graph.modules)), edges=tuple(edges))
