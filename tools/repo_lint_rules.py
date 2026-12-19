"""Pure-AST lint rule definitions and helpers for `tools/repo_lint.py`."""

import ast
import io
import re
import tokenize
from pathlib import Path

from repo_lint_ast import (
    REPO_ROOT,
    LintIssue,
    LintLimits,
    LintReport,
    check_cli_no_getattr,
    check_dataclass_rules,
    check_no_compile_value_error,
    check_no_internal_typed_dict,
    check_no_json_table_columns,
    check_non_narrowing_assert,
    check_redundant_asyncio_mark,
    check_type_checking_guard,
    check_typing_boundaries,
    collect_typing_aliases,
    is_typing_any_ref,
    is_typing_cast_call,
    load_lint_limits,
)

__all__ = [
    "ALLOWED_BINARIES",
    "BANNED_BINARIES",
    "CORE_BENCH_FILES",
    "PSQL_SUBPROCESS_ALLOWLIST",
    "REPO_ROOT",
    "SQL_DEDENT_ALLOWLIST",
    "STR_SUBSCRIPT_ALLOWLIST",
    "LintIssue",
    "LintLimits",
    "LintReport",
    "check_cli_no_getattr",
    "check_dataclass_rules",
    "check_ffi_arity",
    "check_imports",
    "check_indented_sql",
    "check_no_compile_value_error",
    "check_no_internal_typed_dict",
    "check_no_json_table_columns",
    "check_non_narrowing_assert",
    "check_raw_sql_ast",
    "check_redundant_asyncio_mark",
    "check_str_subscript",
    "check_subprocess",
    "check_type_checking_guard",
    "check_type_ignore_comments",
    "check_typing_boundaries",
    "collect_typing_aliases",
    "is_str_subscript_allowlisted",
    "is_typing_any_ref",
    "is_typing_cast_call",
    "load_lint_limits",
]

# Strict allowlist of external binaries permitted in static subprocess invocations.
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
# Verbatim doc snippets illustrating user-facing SQL execution (not brownfield test fixtures).
SQL_DEDENT_ALLOWLIST: frozenset[str] = frozenset({"tests/unit/docs/test_doc_guide_snippets.py"})
# Explicit JSON / metaclass / dunder boundary files permitted to subscript dicts by string literal.
STR_SUBSCRIPT_ALLOWLIST: frozenset[str] = frozenset(
    {
        "_from_pg.py", "_function.py", "_meta.py", "_models.py",
        "_table_builder.py", "_trace.py", "_view_deps.py",
    }
)  # fmt: skip
# Core `bench/` files checked by `ty`; third-party ORM adapters (e.g. sqlmodel) are excluded.
CORE_BENCH_FILES: frozenset[str] = frozenset(
    {
        "bench/base.py", "bench/check.py", "bench/dataset.py", "bench/footprint.py",
        "bench/footprint_contenders.py", "bench/metrics.py", "bench/profile.py",
        "bench/proxy.py", "bench/run.py", "bench/server_counters.py", "bench/stay_graph.py",
        "bench/worker.py", "bench/worker_stay.py", "bench/worker_tradeoffs.py",
        "bench/worker_workflows.py", "bench/adapters/pgdorm_adapter.py",
        "bench/adapters/stay_pgdorm.py", "bench/adapters/workflow_pgdorm.py",
    }
)  # fmt: skip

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
_RAW_SQL_ATTRS: frozenset[str] = frozenset({"query_raw", "execute_raw", "compile_raw"})
_DDL_PREFIXES: tuple[str, ...] = ("CREATE ", "ALTER ", "DROP ", "GRANT ", "ANALYZE ")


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
    if base not in ALLOWED_BINARIES:
        out.append(
            LintIssue(
                rule="subprocess-binary",
                path=rel,
                line=node.lineno,
                message=(
                    f"unapproved subprocess binary {base!r} (allowed: {sorted(ALLOWED_BINARIES)})"
                ),
            )
        )


def _is_mock_module(name: str | None) -> bool:
    return bool(name) and (name in _MOCK_MODULES or str(name).startswith("unittest.mock."))


def _check_future_annotations(node: ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if node.module == "__future__" and any(a.name == "annotations" for a in node.names):
        out.append(
            LintIssue(
                rule="future-annotations",
                path=rel,
                line=node.lineno,
                message="`from __future__ import annotations` is forbidden (PEP 649)",
            )
        )


def _check_mock_import(node: ast.Import | ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("tests/"):
        return
    if isinstance(node, ast.ImportFrom):
        if _is_mock_module(node.module) or (
            node.module == "unittest" and any(a.name == "mock" for a in node.names)
        ):
            out.append(
                LintIssue(
                    rule="no-mocking",
                    path=rel,
                    line=node.lineno,
                    message=f"mocking ({node.module}) is forbidden in tests/",
                )
            )
        return
    for alias in node.names:
        if _is_mock_module(alias.name):
            out.append(
                LintIssue(
                    rule="no-mocking",
                    path=rel,
                    line=node.lineno,
                    message=f"mocking ({alias.name}) is forbidden in tests/",
                )
            )


def check_imports(node: ast.Import | ast.ImportFrom, rel: str, out: list[LintIssue]) -> None:
    if isinstance(node, ast.ImportFrom):
        _check_future_annotations(node, rel, out)
    _check_mock_import(node, rel, out)


def check_type_ignore_comments(text: str, rel: str, out: list[LintIssue]) -> None:
    if (rel.startswith("bench/") and rel not in CORE_BENCH_FILES) or "ignore" not in text:
        return
    seen_lines: set[int] = set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        lineno = tok.start[0]
        if lineno not in seen_lines and _TYPE_IGNORE_RE.search(tok.string):
            seen_lines.add(lineno)
            out.append(
                LintIssue(
                    rule="type-ignore",
                    path=rel,
                    line=lineno,
                    message="use `# ty: ignore[...]` instead of `# type: ignore`",
                )
            )


def _is_literal_annotation(node: ast.Subscript) -> bool:
    if isinstance(node.value, ast.Name) and node.value.id == "Literal":
        return True
    return isinstance(node.value, ast.Attribute) and node.value.attr == "Literal"


def is_str_subscript_allowlisted(
    rel: str,
    allowlist: frozenset[str] = STR_SUBSCRIPT_ALLOWLIST,
) -> bool:
    """Match bare filenames or normalized relative path suffixes on `/` boundaries."""
    norm = Path(rel).as_posix().lstrip("/")
    name = Path(norm).name
    for entry in allowlist:
        target = entry.replace("\\", "/").lstrip("/")
        if "/" in target:
            if norm == target or norm.endswith(f"/{target}"):
                return True
        elif name == target:
            return True
    return False


def check_str_subscript(
    node: ast.Subscript,
    rel: str,
    out: list[LintIssue],
    *,
    allowlist: frozenset[str] = STR_SUBSCRIPT_ALLOWLIST,
) -> None:
    if not rel.startswith("python/pgdorm/") or is_str_subscript_allowlisted(rel, allowlist):
        return
    if _is_literal_annotation(node):
        return
    if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        out.append(
            LintIssue(
                rule="str-subscript",
                path=rel,
                line=node.lineno,
                message=(
                    f"string-literal dict subscript `[{node.slice.value!r}]` is "
                    "forbidden inside python/pgdorm/ (use a frozen slotted @dataclass instead)"
                ),
            )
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


def check_indented_sql(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    if not rel.startswith("tests/") or rel in SQL_DEDENT_ALLOWLIST:
        return
    docs = _docstring_nodes(tree)
    parents: dict[ast.AST, ast.AST] | None = None
    for node in ast.walk(tree):
        if node in docs:
            continue
        text = _string_literal_text(node)
        if text is None or not _has_shared_leading_indent(text) or not _SQL_START_RE.match(text):
            continue
        if parents is None:
            parents = {
                child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)
            }
        if isinstance(node, ast.Constant) and isinstance(parents.get(node), ast.JoinedStr):
            continue
        if not _is_dedent_wrapped(node, parents):
            out.append(
                LintIssue(
                    rule="indented-sql",
                    path=rel,
                    line=getattr(node, "lineno", 1),
                    message=(
                        "leading-indented multi-line SQL fixture string must be wrapped "
                        "in `clean_sql(...)` or `dedent(...)`"
                    ),
                )
            )


def _check_raw_sql_node(
    node: ast.AST,
    rel: str,
    *,
    in_pkg: bool,
    in_ddl_pkg: bool,
    in_tests: bool,
    out: list[LintIssue],
) -> None:
    if isinstance(node, ast.Attribute):
        if in_pkg and node.attr in _RAW_SQL_ATTRS:
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message=f"forbidden raw SQL attribute `.{node.attr}`",
                )
            )
        elif in_tests and node.attr == "_execute_ddl":
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message="tests must use typed `pg.apply_ddl(...)`, not `._execute_ddl`",
                )
            )
        return
    if in_ddl_pkg and isinstance(node, ast.Constant) and isinstance(node.value, str):
        val = node.value.lstrip()
        if val.startswith(_DDL_PREFIXES):
            out.append(
                LintIssue(
                    rule="raw-sql-ast",
                    path=rel,
                    line=node.lineno,
                    message=f"raw DDL SQL string in Python ({val[:32]!r})",
                )
            )


def check_raw_sql_ast(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    in_pkg = rel.startswith("python/pgdorm/")
    in_ddl_pkg = rel.startswith(("python/pgdorm/migrate/", "python/pgdorm/runtime/"))
    in_tests = rel.startswith("tests/")
    if not (in_pkg or in_tests):
        return
    for node in ast.walk(tree):
        _check_raw_sql_node(
            node, rel, in_pkg=in_pkg, in_ddl_pkg=in_ddl_pkg, in_tests=in_tests, out=out
        )


def _collect_ffi_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "pgdorm._pgdorm":
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def _is_ffi_func_src(func_src: str, ffi_names: set[str]) -> bool:
    root_name = func_src.split(".", 1)[0]
    return (
        root_name in ffi_names
        or "Rust" in func_src
        or "_pgdorm" in func_src
        or "._rust." in func_src
    )


def check_ffi_arity(tree: ast.AST, rel: str, max_arity: int, out: list[LintIssue]) -> None:
    if not rel.startswith("python/pgdorm/"):
        return
    ffi_names = _collect_ffi_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        arity = len(node.args) + len(node.keywords)
        if arity <= max_arity:
            continue
        func_src = ast.unparse(node.func)
        if _is_ffi_func_src(func_src, ffi_names):
            out.append(
                LintIssue(
                    rule="ffi-arity",
                    path=rel,
                    line=node.lineno,
                    message=f"FFI call {func_src} has {arity} args+kwargs (cap: <= {max_arity})",
                )
            )
