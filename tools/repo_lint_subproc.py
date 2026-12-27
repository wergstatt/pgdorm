"""Container-scoped subprocess binary allowlists for `tools/repo_lint.py`."""

import ast
from pathlib import Path

from repo_lint_ast import LintIssue

__all__ = [
    "ALLOWED_BINARIES",
    "BANNED_BINARIES",
    "BENCH_ALLOWED_BINARIES",
    "INTEGRATION_TEST_ALLOWED_BINARIES",
    "LIBRARY_ALLOWED_BINARIES",
    "NATIVE_PG_ALLOWED_BINARIES",
    "NATIVE_PG_SUBPROCESS_ALLOWLIST",
    "PSQL_SUBPROCESS_ALLOWLIST",
    "UNIT_TEST_ALLOWED_BINARIES",
    "check_subprocess",
]

# Bare `trixie-slim` CI container: only `sys.executable` (plus AST-only doc allowlist entry).
UNIT_TEST_ALLOWED_BINARIES: frozenset[str] = frozenset()
# `.integration-base` CI container: `trixie-slim` + `openssl`.
INTEGRATION_TEST_ALLOWED_BINARIES: frozenset[str] = frozenset({"openssl"})
# Published wheel (`python/pgdorm/`): zero static external CLI literals.
LIBRARY_ALLOWED_BINARIES: frozenset[str] = frozenset()
# Local benchmark scripts (`bench/`).
BENCH_ALLOWED_BINARIES: frozenset[str] = frozenset({"jj", "ps", "sysctl", "uv"})
# Developer / CI tooling (`tools/`).
ALLOWED_BINARIES: frozenset[str] = frozenset(
    {
        "cargo", "dot", "git", "glab", "griffe", "jj", "openssl",
        "ps", "rustc", "sysctl", "tred", "ty", "uv",
    }
)  # fmt: skip
BANNED_BINARIES: frozenset[str] = frozenset({"docker", "psql"})
PSQL_SUBPROCESS_ALLOWLIST: frozenset[str] = frozenset(
    {"tests/test_support/onboarding.py", "tests/unit/docs/test_doc_guide_snippets.py"}
)
NATIVE_PG_SUBPROCESS_ALLOWLIST: frozenset[str] = frozenset({"python/pgdorm/testing/_native_pg.py"})
NATIVE_PG_ALLOWED_BINARIES: frozenset[str] = frozenset(
    {"cp", "initdb", "pg_ctl", "postgres", "psql"}
)

_SUBPROCESS_FUNCS: frozenset[str] = frozenset(
    {"run", "Popen", "call", "check_call", "check_output"}
)
_INTEGRATION_TEST_PREFIXES: tuple[str, ...] = (
    "tests/integration/",
    "tests/docs/",
    "tests/test_support/",
)


def _scope_for_path(rel: str) -> tuple[str, frozenset[str]]:
    norm = Path(rel).as_posix().lstrip("/")
    if norm.startswith(_INTEGRATION_TEST_PREFIXES):
        return "integration-test", INTEGRATION_TEST_ALLOWED_BINARIES
    if norm.startswith("tests/"):
        return "unit-test", UNIT_TEST_ALLOWED_BINARIES
    if norm.startswith("examples/"):
        return "examples", UNIT_TEST_ALLOWED_BINARIES
    if norm.startswith("python/"):
        return "library", LIBRARY_ALLOWED_BINARIES
    if norm.startswith("bench/"):
        return "bench", BENCH_ALLOWED_BINARIES
    return "tools", ALLOWED_BINARIES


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


def check_subprocess(node: ast.Call, rel: str, out: list[LintIssue]) -> None:
    cmd_arg = _is_subprocess_call(node)
    if cmd_arg is None:
        return
    exe = _extract_static_exe(cmd_arg)
    if exe is None or exe == "sys.executable":
        return
    base = Path(exe).name
    if base == "psql" and rel in PSQL_SUBPROCESS_ALLOWLIST:
        return
    if base in NATIVE_PG_ALLOWED_BINARIES and rel in NATIVE_PG_SUBPROCESS_ALLOWLIST:
        return
    if base in BANNED_BINARIES:
        out.append(
            LintIssue(
                rule="subprocess-binary",
                path=rel,
                line=node.lineno,
                message=f"banned subprocess binary {base!r}",
            )
        )
        return
    scope, allowed = _scope_for_path(rel)
    if base not in allowed:
        out.append(
            LintIssue(
                rule="subprocess-binary",
                path=rel,
                line=node.lineno,
                message=(
                    f"unapproved subprocess binary {base!r} in {scope} scope "
                    f"(allowed: {sorted(allowed)})"
                ),
            )
        )
