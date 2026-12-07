"""Single-pass AST repo linter (~0.8s): subprocess allowlist & core Python 3.15 invariants.

Usage:
    uv run --no-sync python tools/repo_lint.py
"""

import ast
import re
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

REPO_ROOT = Path(__file__).resolve().parent.parent
SCAN_DIRS: tuple[str, ...] = ("python", "tests", "examples", "tools", "bench")

# Strict allowlist of external binaries permitted in static subprocess invocations.
ALLOWED_BINARIES: frozenset[str] = frozenset(
    {
        "git",
        "jj",
        "uv",
        "cargo",
        "rustc",
        "ty",
        "griffe",
        "dot",
        "tred",
        "openssl",
        "ps",
        "sysctl",
    }
)
BANNED_BINARIES: frozenset[str] = frozenset({"docker", "psql"})
_PSQL_SUBPROCESS_ALLOWLIST: frozenset[str] = frozenset(
    {
        "tests/test_support/onboarding.py",
        "tests/unit/docs/test_doc_guide_snippets.py",
    }
)
# Verbatim doc snippets illustrating user-facing SQL execution (not brownfield test fixtures).
_SQL_DEDENT_ALLOWLIST: frozenset[str] = frozenset({"tests/unit/docs/test_doc_guide_snippets.py"})
_SQL_DEDENT_WRAPPERS: frozenset[str] = frozenset({"clean_sql", "dedent"})
_SQL_START_RE = re.compile(
    r"^\s*(?:--[^\n]*\n\s*)*(?:CREATE|ALTER|DROP|INSERT|UPDATE|DELETE|SELECT|WITH|"
    r"TRUNCATE|GRANT|REVOKE|COMMENT\s+ON|DO\s+\$|SET\s+)\b",
    re.IGNORECASE,
)
_MOCK_MODULES: frozenset[str] = frozenset({"unittest.mock", "mock", "pytest_mock"})
_SUBPROCESS_FUNCS: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_call", "check_output"}
)
_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b")
# Explicit JSON / metaclass / dunder boundary files permitted to subscript dicts by string literal.
_STR_SUBSCRIPT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "_models.py",
        "_view_deps.py",
        "_trace.py",
        "_meta.py",
        "_table_builder.py",
        "_function.py",
        "_from_pg.py",
    }
)


def _extract_static_exe(node: ast.expr) -> str | None:
    first = node.elts[0] if isinstance(node, (ast.List, ast.Tuple)) and node.elts else node
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return first.value
    if (
        isinstance(first, ast.Attribute)
        and isinstance(first.value, ast.Name)
        and first.value.id == "sys"
        and first.attr == "executable"
    ):
        return "sys.executable"
    return None


def _is_subprocess_call(node: ast.Call) -> ast.expr | None:
    func = node.func
    if (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
        and func.attr in _SUBPROCESS_FUNCS
        and node.args
    ):
        return node.args[0]
    if isinstance(func, ast.Attribute) and func.attr == "create_subprocess_exec" and node.args:
        return node.args[0]
    return None


def _check_subprocess(node: ast.Call, rel: str, errors: list[str]) -> None:
    cmd_arg = _is_subprocess_call(node)
    if cmd_arg is None:
        return
    exe = _extract_static_exe(cmd_arg)
    if exe is None or exe == "sys.executable":
        return
    base = Path(exe).name
    if base == "psql" and rel in _PSQL_SUBPROCESS_ALLOWLIST:
        return
    if base in BANNED_BINARIES:
        errors.append(f"{rel}:{node.lineno}: banned subprocess binary {base!r}")
        return
    if base not in ALLOWED_BINARIES:
        errors.append(
            f"{rel}:{node.lineno}: unapproved subprocess binary {base!r} "
            f"(allowed: {sorted(ALLOWED_BINARIES)})"
        )


def _check_import(node: ast.Import | ast.ImportFrom, rel: str, errors: list[str]) -> None:
    if isinstance(node, ast.ImportFrom):
        if node.module == "__future__" and any(a.name == "annotations" for a in node.names):
            errors.append(
                f"{rel}:{node.lineno}: `from __future__ import annotations` is forbidden (PEP 649)"
            )
        if rel.startswith("tests/") and (
            node.module in _MOCK_MODULES
            or (node.module == "unittest" and any(a.name == "mock" for a in node.names))
        ):
            errors.append(f"{rel}:{node.lineno}: mocking ({node.module}) is forbidden in tests/")
    elif rel.startswith("tests/"):
        for alias in node.names:
            if alias.name in _MOCK_MODULES:
                errors.append(f"{rel}:{node.lineno}: mocking ({alias.name}) is forbidden in tests/")


def _is_type_checking_guard(test: ast.expr) -> bool:
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _is_literal_annotation(node: ast.Subscript) -> bool:
    if isinstance(node.value, ast.Name) and node.value.id == "Literal":
        return True
    return isinstance(node.value, ast.Attribute) and node.value.attr == "Literal"


def _check_str_subscript(node: ast.Subscript, rel: str, errors: list[str]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    if Path(rel).name in _STR_SUBSCRIPT_ALLOWLIST:
        return
    if _is_literal_annotation(node):
        return
    if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        errors.append(
            f"{rel}:{node.lineno}: string-literal dict subscript `[{node.slice.value!r}]` is "
            "forbidden inside python/pgdorm/ (use a frozen slotted @dataclass instead)"
        )


def _call_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _docstring_nodes(tree: ast.AST) -> set[ast.AST]:
    docs: set[ast.AST] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            docs.add(node.body[0].value)
    return docs


def _string_literal_text(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{expr}"
            for v in node.values
        )
    return None


def _has_shared_leading_indent(text: str) -> bool:
    if "\n" not in text:
        return False
    non_empty = [ln for ln in text.splitlines() if ln.strip()]
    if not non_empty:
        return False
    return min(len(ln) - len(ln.lstrip(" \t")) for ln in non_empty) > 0


def _is_dedent_wrapped(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    cur = parents.get(node)
    while isinstance(cur, ast.BinOp):
        cur = parents.get(cur)
    return isinstance(cur, ast.Call) and _call_name(cur.func) in _SQL_DEDENT_WRAPPERS


def _check_indented_sql(tree: ast.AST, rel: str, errors: list[str]) -> None:
    if not rel.startswith("tests/") or rel in _SQL_DEDENT_ALLOWLIST:
        return
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    docs = _docstring_nodes(tree)
    for node in ast.walk(tree):
        if node in docs:
            continue
        if isinstance(node, ast.Constant) and isinstance(parents.get(node), ast.JoinedStr):
            continue
        text = _string_literal_text(node)
        if text is None or not _has_shared_leading_indent(text) or not _SQL_START_RE.match(text):
            continue
        if not _is_dedent_wrapped(node, parents):
            lineno = getattr(node, "lineno", 1)
            errors.append(
                f"{rel}:{lineno}: leading-indented multi-line SQL fixture string must be wrapped "
                "in `clean_sql(...)` or `dedent(...)`"
            )


def lint_file(path: Path, *, root: Path = REPO_ROOT) -> list[str]:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=rel)
    errors: list[str] = []

    if rel.startswith("python/pgdorm/"):
        for lineno, line in enumerate(text.splitlines(), 1):
            if _TYPE_IGNORE_RE.search(line):
                errors.append(
                    f"{rel}:{lineno}: use `# ty: ignore[...]` instead of `# type: ignore`"
                )

    _check_indented_sql(tree, rel, errors)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            _check_import(node, rel, errors)
        elif isinstance(node, ast.Call):
            _check_subprocess(node, rel, errors)
        elif isinstance(node, ast.Subscript):
            _check_str_subscript(node, rel, errors)
        elif (
            rel.startswith("python/pgdorm/")
            and isinstance(node, ast.If)
            and _is_type_checking_guard(node.test)
        ):
            errors.append(
                f"{rel}:{node.lineno}: `if TYPE_CHECKING:` is forbidden in python/pgdorm/"
            )

    return errors


def lint_repo(*, root: Path = REPO_ROOT, dirs: Sequence[str] = SCAN_DIRS) -> tuple[int, list[str]]:
    files: list[Path] = []
    for dirname in dirs:
        base = root / dirname
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    errors: list[str] = []
    for path in files:
        errors.extend(lint_file(path, root=root))
    return len(files), errors


_APP = App(
    name="repo_lint.py",
    help="Single-pass AST linter for subprocess allowlist and Python 3.15 invariants.",
)


@_APP.default
def _run_cli(
    *dirs: Annotated[str, Parameter(help="Optional subdirectories to scan.")],
) -> int:
    t0 = time.monotonic()
    count, errors = lint_repo(dirs=dirs or SCAN_DIRS)
    elapsed = time.monotonic() - t0
    if errors:
        print(f"Repo lint failed ({len(errors)} issue(s) across {count} files):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"OK: {count} Python file(s) passed repo_lint in {elapsed:.2f}s.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
