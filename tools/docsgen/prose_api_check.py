"""Wheel-free AST checker verifying prose API mentions (`pg.*`, `pgm.*`, `pool.*`, `tx.*`)."""

import ast
import re
from functools import lru_cache
from pathlib import Path

from docsgen.paths import REPO_ROOT

_PGDORM_DIR = REPO_ROOT / "python" / "pgdorm"
_FENCED_RE = re.compile(r"^```.*?^```", re.DOTALL | re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")

_PG_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pg\.([A-Za-z_][A-Za-z0-9_]*)")
_PGM_ATTR_RE = re.compile(r"(?<![A-Za-z0-9_.])pgm\.([A-Za-z_][A-Za-z0-9_]*)")
_POOL_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])pool\.([A-Za-z_][A-Za-z0-9_]*)\(")
_TX_CALL_RE = re.compile(r"(?<![A-Za-z0-9_.])tx\.([A-Za-z_][A-Za-z0-9_]*)\(")
_ALLOW_CALL_RE = re.compile(r"\.(allow_[a-z0-9_]+)\(")

# Documented intentionally non-existent APIs (e.g. "pg.raw does not exist") or generic placeholders.
_FORBIDDEN_EXAMPLES_PG = frozenset({"raw", "sql", "RunSql", "text", "fn", "foo", "bar", "name"})
_FORBIDDEN_EXAMPLES_PGM = frozenset({"RunSql", "raw", "sql", "name"})
_FORBIDDEN_EXAMPLES_EXEC = frozenset({"query_raw", "execute_raw", "raw", "sql", "name"})


def _parse_all(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__all__":
                    _collect_str_constants(node.value, names)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "__all__"
            and node.value is not None
        ):
            _collect_str_constants(node.value, names)
    return frozenset(names)


def _collect_str_constants(node: ast.expr, out: set[str]) -> None:
    if isinstance(node, (ast.Tuple, ast.List)):
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                out.add(elt.value)


def _public_methods_of_class(cls_node: ast.ClassDef) -> set[str]:
    return {
        item.name
        for item in cls_node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not item.name.startswith("_")
    }


def _collect_class_methods(paths: tuple[Path, ...], class_names: frozenset[str]) -> frozenset[str]:
    methods: set[str] = set()
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in class_names:
                methods |= _public_methods_of_class(node)
    return frozenset(methods)


def _collect_allow_methods() -> frozenset[str]:
    found: set[str] = set()
    for path in _PGDORM_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "allow_"
            ):
                found.add(node.name)
    return frozenset(found)


@lru_cache(maxsize=1)
def _public_surface() -> tuple[
    frozenset[str], frozenset[str], frozenset[str], frozenset[str], frozenset[str]
]:
    pg_all = _parse_all(_PGDORM_DIR / "__init__.py") | {"enums", "migrate", "testing", "typing"}
    pgm_all = _parse_all(_PGDORM_DIR / "migrate" / "__init__.py") | {"enums"}
    exec_files = tuple(sorted((_PGDORM_DIR / "runtime").glob("*.py")))
    base_exec = _collect_class_methods(exec_files, frozenset({"_ReadExecutor", "_WriteExecutor"}))
    pool_methods = base_exec | _collect_class_methods(exec_files, frozenset({"ReadPool", "Pool"}))
    tx_methods = base_exec | _collect_class_methods(
        exec_files, frozenset({"ReadTransaction", "Transaction"})
    )
    allow_methods = _collect_allow_methods()
    return pg_all, pgm_all, pool_methods, tx_methods, allow_methods


def _check_snippet(
    rel: str,
    snippet: str,
    surface: tuple[frozenset[str], frozenset[str], frozenset[str], frozenset[str], frozenset[str]],
) -> list[str]:
    pg_all, pgm_all, pool_methods, tx_methods, allow_methods = surface
    errors: list[str] = []
    checks: tuple[tuple[re.Pattern[str], frozenset[str], frozenset[str], str], ...] = (
        (_PG_ATTR_RE, pg_all, _FORBIDDEN_EXAMPLES_PG, "pg."),
        (_PGM_ATTR_RE, pgm_all, _FORBIDDEN_EXAMPLES_PGM, "pgm."),
        (_POOL_CALL_RE, pool_methods, _FORBIDDEN_EXAMPLES_EXEC, "pool."),
        (_TX_CALL_RE, tx_methods, _FORBIDDEN_EXAMPLES_EXEC, "tx."),
        (_ALLOW_CALL_RE, allow_methods, frozenset(), "."),
    )
    for pattern, valid, allowed_missing, prefix in checks:
        for match in pattern.finditer(snippet):
            name = match.group(1)
            if name not in valid and name not in allowed_missing:
                errors.append(f"{rel}: prose references unknown API `{prefix}{name}`")
    return errors


def check_prose_api_names(src: Path, text: str) -> list[str]:
    """Verify inline-code `pg.*`, `pgm.*`, `pool.*(`, `tx.*(`, `.allow_*(` mentions in prose."""
    rel = src.relative_to(REPO_ROOT).as_posix()
    if rel.startswith("docs/adr/"):
        return []
    prose = _FENCED_RE.sub("", text)
    surface = _public_surface()
    seen: set[str] = set()
    errors: list[str] = []
    for match in _INLINE_CODE_RE.finditer(prose):
        for err in _check_snippet(rel, match.group(1), surface):
            if err not in seen:
                seen.add(err)
                errors.append(err)
    return errors
