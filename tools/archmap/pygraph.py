import ast
from collections import Counter
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from archmap.paths import PKG_ROOT

# Bottom-up order of the groups drawn on the package map (mirrors [tool.importlinter]).
GROUPS = (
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
    "pgdorm.errors",
    "pgdorm.fn",
    "pgdorm.types",
    "pgdorm.typing",
    "pgdorm",
    "pgdorm.testing",
)
_LAYERED_PACKAGES = frozenset({"model", "query", "runtime", "migrate"})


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
    parts = module.split(".")
    if len(parts) >= 3 and parts[1] in _LAYERED_PACKAGES and parts[2] != "__main__":
        return ".".join(parts[:3])
    return ".".join(parts[:2])


def module_path(module: str) -> Path:
    base = PKG_ROOT.joinpath(*module.split(".")[1:])
    return base / "__init__.py" if base.is_dir() else base.with_suffix(".py")


def _module_name(path: Path) -> str:
    rel = path.relative_to(PKG_ROOT).with_suffix("")
    parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
    return ".".join(("pgdorm", *parts))


def _is_type_checking_guard(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "TYPE_CHECKING") or (
        isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING"
    )


def _resolve_import_from(
    src_mod: str, is_pkg: bool, node: ast.ImportFrom, mod_set: set[str]
) -> list[str]:
    base_parts = src_mod.split(".") if is_pkg else src_mod.split(".")[:-1]
    if node.level > 0:
        up = node.level - 1
        prefix = base_parts[: len(base_parts) - up] if up else base_parts
        target = ".".join((*prefix, node.module)) if node.module else ".".join(prefix)
    else:
        target = node.module or ""
    if not target.startswith("pgdorm"):
        return []
    sub_hits = [
        f"{target}.{alias.name}"
        for alias in node.names
        if alias.name != "*" and f"{target}.{alias.name}" in mod_set
    ]
    if sub_hits:
        return sub_hits
    return [target] if target in mod_set else []


def _record_edge(edge_lazy: dict[tuple[str, str], bool], src: str, dst: str, lazy: bool) -> None:
    if dst == src:
        return
    key = (src, dst)
    edge_lazy[key] = edge_lazy.get(key, True) and lazy


def _walk_compound_body(
    stmt: ast.stmt,
    *,
    src_mod: str,
    is_pkg: bool,
    lazy: bool,
    mod_set: set[str],
    edge_lazy: dict[tuple[str, str], bool],
) -> None:
    if isinstance(stmt, ast.If):
        if not _is_type_checking_guard(stmt.test):
            _walk_stmts(
                stmt.body,
                src_mod=src_mod,
                is_pkg=is_pkg,
                lazy=lazy,
                mod_set=mod_set,
                edge_lazy=edge_lazy,
            )
        _walk_stmts(
            stmt.orelse,
            src_mod=src_mod,
            is_pkg=is_pkg,
            lazy=lazy,
            mod_set=mod_set,
            edge_lazy=edge_lazy,
        )
        return
    for field in ("body", "orelse", "handlers", "finalbody"):
        val = getattr(stmt, field, None)
        if isinstance(val, list):
            _walk_stmts(
                val,
                src_mod=src_mod,
                is_pkg=is_pkg,
                lazy=lazy,
                mod_set=mod_set,
                edge_lazy=edge_lazy,
            )


def _record_import_stmt(
    stmt: ast.Import | ast.ImportFrom,
    *,
    src_mod: str,
    is_pkg: bool,
    lazy: bool,
    mod_set: set[str],
    edge_lazy: dict[tuple[str, str], bool],
) -> None:
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            if alias.name in mod_set:
                _record_edge(edge_lazy, src_mod, alias.name, lazy)
        return
    for dst in _resolve_import_from(src_mod, is_pkg, stmt, mod_set):
        _record_edge(edge_lazy, src_mod, dst, lazy)


def _walk_stmts(
    stmts: list[ast.stmt],
    *,
    src_mod: str,
    is_pkg: bool,
    lazy: bool,
    mod_set: set[str],
    edge_lazy: dict[tuple[str, str], bool],
) -> None:
    for stmt in stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            _record_import_stmt(
                stmt,
                src_mod=src_mod,
                is_pkg=is_pkg,
                lazy=lazy,
                mod_set=mod_set,
                edge_lazy=edge_lazy,
            )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _walk_stmts(
                stmt.body,
                src_mod=src_mod,
                is_pkg=is_pkg,
                lazy=True,
                mod_set=mod_set,
                edge_lazy=edge_lazy,
            )
        else:
            _walk_compound_body(
                stmt,
                src_mod=src_mod,
                is_pkg=is_pkg,
                lazy=lazy,
                mod_set=mod_set,
                edge_lazy=edge_lazy,
            )


@cache
def python_graph() -> PyGraph:
    """Build the `pgdorm` import graph via pure-stdlib AST (wheel-free, no `grimp`)."""
    files = {_module_name(p): p for p in sorted(PKG_ROOT.rglob("*.py"))}
    mod_set = set(files)
    edge_lazy: dict[tuple[str, str], bool] = {}
    for mod, path in files.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        _walk_stmts(
            tree.body,
            src_mod=mod,
            is_pkg=path.name == "__init__.py",
            lazy=False,
            mod_set=mod_set,
            edge_lazy=edge_lazy,
        )
    edges = tuple(Edge(src=s, dst=d, lazy=lz) for (s, d), lz in sorted(edge_lazy.items()))
    return PyGraph(modules=tuple(sorted(mod_set)), edges=edges)
