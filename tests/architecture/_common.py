import ast
import re
from functools import cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = REPO_ROOT / "python" / "pgdorm"
TESTS_ROOT = REPO_ROOT / "tests"

ALLOWED_TEST_PGDORM_IMPORTS = frozenset(
    {
        "pgdorm",
        "pgdorm._compat",
        "pgdorm.enums",
        "pgdorm.model",
        "pgdorm.query",
        "pgdorm.query._internal",
        "pgdorm.runtime",
        "pgdorm.migrate",
        "pgdorm.migrate.enums",
        "pgdorm.migrate._catalog",
        "pgdorm.migrate._exec",
        "pgdorm.migrate._plan",
        "pgdorm.typing",
        "pgdorm.testing",
        "pgdorm.codegraph",
    }
)

SUBPACKAGES = (
    "model",
    "query",
    "runtime",
    "migrate",
    "testing",
    "codegraph",
)
MODEL_LAYERS = ("_expr", "_fields", "_rules", "_schema")
QUERY_LAYERS = ("_clauses", "_ast", "_compile")
RUNTIME_LAYERS = ("_primitives", "_sql_cov", "_exec", "_pool")
MIGRATE_LAYERS = ("_catalog", "_plan", "_exec", "_cli")
CODEGRAPH_LAYERS = ("_schema", "_extract", "_sync", "_query", "_cli")
NESTED_SUBPACKAGES: dict[str, tuple[str, ...]] = {
    "model": MODEL_LAYERS,
    "query": QUERY_LAYERS,
    "runtime": RUNTIME_LAYERS,
    "migrate": MIGRATE_LAYERS,
    "codegraph": CODEGRAPH_LAYERS,
}

TYPING_BOUNDARY_RE = re.compile(r"#\s*typing-boundary:\s*\S+")


def module_name(path: Path, root: Path, prefix: str) -> str:
    rel = path.relative_to(root).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([prefix, *parts]) if parts else prefix


def package_of(mod: str) -> str:
    return mod.rsplit(".", 1)[0] if "." in mod else mod


@cache
def _known_pkg_modules() -> frozenset[str]:
    mods = {module_name(p, PKG_ROOT, "pgdorm") for p in PKG_ROOT.rglob("*.py")}
    mods.update(module_name(p, PKG_ROOT, "pgdorm") for p in PKG_ROOT.rglob("*.pyi"))
    return frozenset(mods)


def _extract_import_from(node: ast.ImportFrom, known_mods: frozenset[str]) -> set[str]:
    if not node.module:
        return set()
    found: set[str] = set()
    has_non_module = False
    for alias in node.names:
        candidate = f"{node.module}.{alias.name}"
        if alias.name != "*" and candidate in known_mods:
            found.add(candidate)
        else:
            has_non_module = True
    if has_non_module:
        found.add(node.module)
    return found


def parse_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    known_mods = _known_pkg_modules()
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found.update(_extract_import_from(node, known_mods))
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
    return sorted(found)


@cache
def collect_pkg_dag() -> dict[str, list[str]]:
    graph: dict[str, list[str]] = {}
    for p in sorted(PKG_ROOT.rglob("*.py")):
        mod = module_name(p, PKG_ROOT, "pgdorm")
        imps = [m for m in parse_imports(p) if m == "pgdorm" or m.startswith("pgdorm.")]
        graph[mod] = sorted(set(imps))
    return graph


def collect_tests_graph() -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    internal: dict[str, list[str]] = {}
    pgdorm_refs: dict[str, list[str]] = {}
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        mod = module_name(p, TESTS_ROOT, "tests")
        imps = parse_imports(p)
        internal[mod] = sorted({m for m in imps if m.startswith("tests")})
        pgdorm_refs[mod] = sorted({m for m in imps if m == "pgdorm" or m.startswith("pgdorm.")})
    return internal, pgdorm_refs


def find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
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


def has_typing_boundary_comment(lines: list[str], lineno: int) -> bool:
    window = [lines[lineno - 1]]
    prev = lineno - 2
    while prev >= 0 and not lines[prev].strip():
        prev -= 1
    if prev >= 0:
        window.append(lines[prev])
    return any(TYPING_BOUNDARY_RE.search(line) for line in window)
