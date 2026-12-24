import ast
import importlib
import io
import re
import tokenize

import pytest

import pgdorm as pgd
from archmap.metrics import load_budget
from pgdorm import typing as pgt
from repo_lint import lint_repo_cached
from tests.architecture._common import PKG_ROOT, REPO_ROOT


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations = lint_repo_cached().errors_for("dataclass-options")
    assert not violations, (
        "All pgdorm/tools/bench dataclasses must set frozen=True, kw_only=True, slots=True:\n  "
        + "\n  ".join(violations)
    )


def test_pgdorm_dataclasses_use_replace_not_manual_reconstruction() -> None:
    """Forbid manual `Cls(a=self.a, b=self.b, ...)` (>=4 `self.*` kwargs) on `@dataclass`es."""
    violations = lint_repo_cached().errors_for("dataclass-replace")
    assert not violations, (
        "Use dataclasses.replace(self, ...) instead of manual multi-field reconstruction:\n  "
        + "\n  ".join(violations)
    )


def test_no_mocking_in_test_suite() -> None:
    """Enforce zero mocking in `tests/`: pure logic in `tests/unit/`, real PG in integration."""
    hits = lint_repo_cached().errors_for("no-mocking")
    assert not hits, (
        "Mocking libraries are forbidden in tests/ (use real unit tests or live PG 18):\n  "
        + "\n  ".join(hits)
    )


def test_zero_raw_sql_api_and_internal_discipline() -> None:
    """Enforce zero public raw SQL execution API across `pgdorm` and zero `query_raw` in code."""
    rust_mod = importlib.import_module("pgdorm._pgdorm")

    forbidden_public = frozenset(
        {"query_raw", "execute_raw", "sql", "raw", "ident", "Sql", "RawFragment", "Ident", "RunSql"}
    )
    leaked_exports = sorted(set(pgd.__all__) & forbidden_public)
    assert not leaked_exports, f"Public raw SQL exports are forbidden: {leaked_exports}"

    for cls in (
        pgd.Pool,
        pgt.ReadPool,
        pgd.Transaction,
        pgt.ReadTransaction,
        rust_mod.RustPool,
        rust_mod.RustTx,
    ):
        leaked_attrs = sorted(a for a in forbidden_public if hasattr(cls, a))
        assert not leaked_attrs, f"{cls.__name__} must not expose raw SQL methods: {leaked_attrs}"

    assert not hasattr(rust_mod.RustCompiledQuery, "compile_raw"), (
        "RustCompiledQuery must not expose compile_raw to Python"
    )

    # Verify sealed FFI: `RustCompiledDdl` cannot be constructed directly from a raw string!
    from typing import Any

    ddl_cls: Any = rust_mod.RustCompiledDdl
    with pytest.raises(TypeError):
        ddl_cls("SELECT 1")

    ast_hits = lint_repo_cached().errors_for("raw-sql-ast")
    assert not ast_hits, (
        "Zero raw SQL / DDL string / `_execute_ddl` discipline violated:\n  "
        + "\n  ".join(ast_hits)
    )


def test_no_untyped_getattr_in_migrate_cli() -> None:
    """Forbid dynamic `getattr(...)` on CLI options in `migrate/_cli/` (keep typed dataclasses)."""
    hits = lint_repo_cached().errors_for("cli-no-getattr")
    assert not hits, (
        "CLI options in python/pgdorm/migrate/_cli/ must use typed dataclasses (no getattr):\n  "
        + "\n  ".join(hits)
    )


def test_ffi_call_arity_cap() -> None:
    """Cap `_pgdorm` / `Rust*` / `_rust.*` FFI call arity at `[limits].ffi_call_arity`."""
    max_arity = load_budget().limits.ffi_call_arity
    violations = lint_repo_cached().errors_for("ffi-arity")
    assert not violations, (
        f"FFI calls into `_pgdorm` must stay <= {max_arity} args+kwargs "
        "(pass a typed spec dataclass instead):\n  " + "\n  ".join(violations)
    )


def _class_transaction_calls(fname: str, cls: ast.ClassDef) -> list[str]:
    return [
        f"runtime/{fname}:{node.lineno} ({cls.name})"
        for node in ast.walk(cls)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "Transaction"
    ]


def _find_readonly_transaction_instantiations() -> list[str]:
    tx_hits: list[str] = []
    for fname in (
        "_pool/_pool.py",
        "_pool/_read_pool.py",
        "_exec/_read_executor.py",
        "_exec/_write_executor.py",
        "_exec/_tx.py",
    ):
        path = PKG_ROOT / "runtime" / fname
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef) and cls.name in ("ReadPool", "ReadTransaction"):
                tx_hits.extend(_class_transaction_calls(fname, cls))
    return tx_hits


def _load_class_methods(
    rel_path: str, class_name: str
) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    path = PKG_ROOT / rel_path
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    return {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _is_duplicate_override(
    w_fn: ast.FunctionDef | ast.AsyncFunctionDef,
    r_fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> bool:
    w_body = [s for s in w_fn.body if not _is_docstring_stmt(s)]
    r_body = [s for s in r_fn.body if not _is_docstring_stmt(s)]
    same_body = ast.dump(ast.Module(body=w_body, type_ignores=[])) == ast.dump(
        ast.Module(body=r_body, type_ignores=[])
    )
    same_sig = ast.unparse(w_fn.args) == ast.unparse(r_fn.args)
    return same_body and (same_sig or len(w_body) > 1)


def _find_duplicate_write_overrides() -> list[str]:
    read_defs = _load_class_methods("runtime/_exec/_read_executor.py", "_ReadExecutor")
    write_defs = _load_class_methods("runtime/_exec/_write_executor.py", "_WriteExecutor")
    return [
        f"_WriteExecutor.{name} (line {w_fn.lineno}) duplicates _ReadExecutor.{name}"
        for name, w_fn in sorted(write_defs.items())
        if (r_fn := read_defs.get(name)) is not None and _is_duplicate_override(w_fn, r_fn)
    ]


def test_read_write_executor_boundaries() -> None:
    """Enforce read-only pool/tx isolation and prevent redundant `_WriteExecutor` method copies."""
    tx_hits = _find_readonly_transaction_instantiations()
    assert not tx_hits, (
        "ReadPool and ReadTransaction must never instantiate writable Transaction(...):\n  "
        + "\n  ".join(tx_hits)
    )
    dup_violations = _find_duplicate_write_overrides()
    assert not dup_violations, (
        "_WriteExecutor overrides of _ReadExecutor methods must only be 1-line type-widening "
        "delegations (ReadQuery -> Executable), never identical or multi-line duplicates:\n  "
        + "\n  ".join(dup_violations)
    )


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


_PROCESS_TOKEN_RE = re.compile(
    r"(?i)(?:^|_)(?:wave\d+[a-z]?|w\d+[a-z]?|p[0-4]|issue\d*|bug\d*|bugs|fixes|hotfix|pr\d+|mr\d+|sprint\d*|adversarial|pentest|redteam)(?:_|$)"
)
_PROCESS_PASCAL_RE = re.compile(r"^(?:Wave\d+[a-z]?|W\d+[a-z]?|Issue\d+|Bug\d+)[A-Z]")
_PROCESS_COMMENT_RE = re.compile(
    r"(?i)(?:\b(?:issue|bug|gh|gl)\s*#?\d+\b|\b(?:mr|pr)\s*[#!]?\d+\b|#\s*#\d+\b"
    r"|\bwave\s+\d+\s+(?:user\s+flows|cross-schema))"
)
# Legitimate domain terms whose identifiers happen to match the process-token pattern:
# - wire-pipelining `@pipe.wave` callback (`wave2`)
# - docsgen case-study GitLab link formatter (`issue_links`)
_TIMELESS_DEF_ALLOWLIST = frozenset(
    {
        ("tests/integration/runtime/pipelining/test_pipelining.py", "wave2"),
        ("tools/docsgen/cases.py", "issue_links"),
    }
)


def _scan_process_file_stems() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests", "tools", "bench", "examples", "crates"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for p in sorted(root.rglob("*")):
            if (
                p.is_file()
                and p.suffix in (".py", ".pyi", ".rs")
                and _PROCESS_TOKEN_RE.search(p.stem)
            ):
                hits.append(f"file stem: {p.relative_to(REPO_ROOT)}")
    return hits


def _scan_file_process_defs(rel: str, tree: ast.Module) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if (rel, node.name) in _TIMELESS_DEF_ALLOWLIST:
            continue
        if _PROCESS_TOKEN_RE.search(node.name) or _PROCESS_PASCAL_RE.search(node.name):
            hits.append(f"symbol: {rel}:{node.lineno} {node.name}")
    return hits


def _scan_process_defs() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests", "tools", "bench"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            hits.extend(_scan_file_process_defs(rel, tree))
    return hits


def _scan_file_docstrings(rel: str, tree: ast.Module) -> list[str]:
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        doc = ast.get_docstring(node, clean=False)
        if doc and (m := _PROCESS_COMMENT_RE.search(doc)):
            lineno = getattr(node, "lineno", 1)
            hits.append(f"docstring: {rel}:{lineno} ({m.group(0)!r})")
    return hits


def _scan_file_comments(rel: str, src: str) -> list[str]:
    return [
        f"comment: {rel}:{tok.start[0]} ({m.group(0)!r})"
        for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type == tokenize.COMMENT and (m := _PROCESS_COMMENT_RE.search(tok.string))
    ]


def _scan_process_comments_and_docstrings() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests"):
        root = REPO_ROOT / root_name
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(p))
            hits.extend(_scan_file_docstrings(rel, tree))
            hits.extend(_scan_file_comments(rel, src))
    return hits


def test_timeless_domain_naming_no_process_artifacts() -> None:
    """Forbid wave/sprint/priority/ticket/bug-grab-bag names and tracker refs in code and tests."""
    violations = [
        *_scan_process_file_stems(),
        *_scan_process_defs(),
        *_scan_process_comments_and_docstrings(),
    ]
    assert not violations, (
        "Modules, symbols, docstrings, and comments must express timeless domain concepts "
        "(no wave/priority/ticket/bug-bag artifacts):\n  " + "\n  ".join(violations)
    )


def test_no_redundant_asyncio_mark() -> None:
    """Forbid redundant `pytest.mark.asyncio` in `tests/` (`asyncio_mode = 'auto'` is global)."""
    hits = lint_repo_cached().errors_for("redundant-asyncio-mark")
    assert not hits, (
        "Remove redundant `pytest.mark.asyncio` (global `asyncio_mode = 'auto'` is enabled):\n  "
        + "\n  ".join(hits)
    )


def test_no_non_narrowing_runtime_asserts_in_pgdorm() -> None:
    """Forbid non-narrowing `assert` statements in `python/pgdorm/` (stripped by `python -O`)."""
    hits = lint_repo_cached().errors_for("non-narrowing-assert")
    assert not hits, (
        "Non-narrowing `assert` statements are forbidden in python/pgdorm/ "
        "(use explicit `if ...: raise ...` so `python -O` cannot strip checks):\n  "
        + "\n  ".join(hits)
    )


_RUST_COV_SUPPRESSION_RE = re.compile(
    r"#!?\[(?:cfg\s*\(\s*(?:not\s*\(\s*coverage\s*\)|coverage)\s*\)|coverage\s*\(\s*off\s*\))\]"
)
_RUST_TEST_ATTR_RE = re.compile(r"#\[(?:test|cfg\s*\(\s*test\s*\))\]")


def test_no_dead_rust_tests_in_excluded_pgdorm_py() -> None:
    """Forbid `#[test]` / `#[cfg(test)]` in excluded PyO3 cdylib crate."""
    hits: list[str] = []
    for p in sorted((REPO_ROOT / "crates" / "pgdorm-py").rglob("*.rs")):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if _RUST_TEST_ATTR_RE.search(line):
                hits.append(f"{p.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not hits, (
        "Move pure Rust helpers and their `#[test]` blocks out of excluded PyO3 crates into "
        "pure-Rust workspace crates so `cargo test` actually runs them:\n  " + "\n  ".join(hits)
    )


def test_no_rust_coverage_suppression_attributes() -> None:
    """Forbid `#[cfg(not(coverage))]` / `#[coverage(off)]` suppression in Rust sources."""
    hits: list[str] = []
    for p in sorted((REPO_ROOT / "crates").glob("*/src/**/*.rs")):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if _RUST_COV_SUPPRESSION_RE.search(line):
                hits.append(f"{p.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not hits, (
        "Coverage-suppression attributes are forbidden in Rust source files:\n  "
        + "\n  ".join(hits)
    )


_RUST_PY_IMPORT_RE = re.compile(r'py\.import(?:_bound)?\(\s*"(pgdorm(?:\.[A-Za-z0-9_]+)*)"')


def _pgdorm_module_exists(module: str) -> bool:
    parts = module.split(".")[1:]
    base = PKG_ROOT.joinpath(*parts) if parts else PKG_ROOT
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def test_rust_py_import_targets_exist() -> None:
    """Every `py.import("pgdorm...")` literal in `pgdorm-py` must resolve under `python/pgdorm/`."""
    missing: list[str] = []
    checked = 0
    for p in sorted((REPO_ROOT / "crates" / "pgdorm-py" / "src").rglob("*.rs")):
        src = p.read_text(encoding="utf-8")
        for match in _RUST_PY_IMPORT_RE.finditer(src):
            module = match.group(1)
            checked += 1
            if not _pgdorm_module_exists(module):
                lineno = src.count("\n", 0, match.start()) + 1
                missing.append(f"{p.relative_to(REPO_ROOT)}:{lineno}: {module}")
    assert checked > 0, 'Expected at least one py.import("pgdorm...") literal in pgdorm-py'
    assert not missing, (
        'Rust `py.import("pgdorm...")` references missing Python modules under python/pgdorm/:\n  '
        + "\n  ".join(missing)
    )
