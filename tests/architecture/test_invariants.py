import ast
import importlib
import io
import re
import tokenize

import pytest

import pgdorm as pg
from pgdorm import typing as pgt
from tests.architecture._common import PKG_ROOT, REPO_ROOT, TESTS_ROOT, is_dataclass_class


def test_pgdorm_dataclasses_are_frozen_kw_only_and_slotted() -> None:
    violations: list[str] = []
    roots = (PKG_ROOT, REPO_ROOT / "tools", REPO_ROOT / "bench")
    for root in roots:
        for p in sorted(root.rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                dec = is_dataclass_class(node)
                if dec is None:
                    continue
                kws = (
                    {
                        kw.arg: isinstance(kw.value, ast.Constant) and kw.value.value is True
                        for kw in dec.keywords
                    }
                    if isinstance(dec, ast.Call)
                    else {}
                )
                missing = [k for k in ("frozen", "kw_only", "slots") if not kws.get(k, False)]
                if missing:
                    violations.append(f"{p.relative_to(REPO_ROOT)}:{node.name} missing {missing}")
    assert not violations, (
        "All pgdorm/tools/bench dataclasses must set frozen=True, kw_only=True, slots=True:\n"
        + "\n".join(violations)
    )


def test_pgdorm_dataclasses_use_replace_not_manual_reconstruction() -> None:
    """Forbid manual `Cls(a=self.a, b=self.b, ...)` (>=4 `self.*` kwargs) on `@dataclass`es."""
    violations: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for cls_node in ast.walk(tree):
            if not isinstance(cls_node, ast.ClassDef) or is_dataclass_class(cls_node) is None:
                continue
            for item in cls_node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(item):
                    if not (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == cls_node.name
                    ):
                        continue
                    self_kwargs = sum(
                        1
                        for kw in node.keywords
                        if kw.arg is not None
                        and any(
                            isinstance(sub, ast.Attribute)
                            and isinstance(sub.value, ast.Name)
                            and sub.value.id == "self"
                            for sub in ast.walk(kw.value)
                        )
                    )
                    if self_kwargs >= 4:
                        violations.append(
                            f"{p.relative_to(PKG_ROOT)}:{node.lineno} "
                            f"{cls_node.name}.{item.name} copies {self_kwargs} self.* fields "
                            "(use dataclasses.replace)"
                        )
    assert not violations, (
        "Use dataclasses.replace(self, ...) instead of manual multi-field reconstruction:\n  "
        + "\n  ".join(violations)
    )


def test_no_mocking_in_test_suite() -> None:
    """Enforce zero mocking in `tests/`: pure logic in `tests/unit/`, real PG in integration."""
    forbidden_modules = frozenset({"unittest.mock", "mock", "pytest_mock"})
    hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_modules or node.module.startswith("unittest.mock."):
                    hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from {node.module})")
                elif node.module == "unittest" and any(a.name == "mock" for a in node.names):
                    hits.append(
                        f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (from unittest import mock)"
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_modules or alias.name.startswith("unittest.mock."):
                        hits.append(
                            f"{p.relative_to(TESTS_ROOT)}:{node.lineno} (import {alias.name})"
                        )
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
    leaked_exports = sorted(set(pg.__all__) & forbidden_public)
    assert not leaked_exports, f"Public raw SQL exports are forbidden: {leaked_exports}"

    for cls in (
        pg.Pool,
        pgt.ReadPool,
        pg.Transaction,
        pgt.ReadTransaction,
        rust_mod.RustPool,
        rust_mod.RustTx,
    ):
        leaked_attrs = sorted(a for a in forbidden_public if hasattr(cls, a))
        assert not leaked_attrs, f"{cls.__name__} must not expose raw SQL methods: {leaked_attrs}"

    forbidden_anywhere = frozenset({"query_raw", "execute_raw"})
    hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in forbidden_anywhere:
                hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.{node.attr})")
    assert not hits, "python/pgdorm/ must never reference query_raw/execute_raw:\n  " + "\n  ".join(
        hits
    )

    assert not hasattr(rust_mod.RustCompiledQuery, "compile_raw"), (
        "RustCompiledQuery must not expose compile_raw to Python (M1)"
    )

    raw_compile_hits: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "compile_raw":
                raw_compile_hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} (.compile_raw)")
    assert not raw_compile_hits, (
        "python/pgdorm/ must use typed Rust ASTs (zero compile_raw anywhere):\n  "
        + "\n  ".join(raw_compile_hits)
    )

    # Verify sealed FFI: `RustCompiledDdl` cannot be constructed directly from a raw string!
    from typing import Any

    ddl_cls: Any = rust_mod.RustCompiledDdl
    with pytest.raises(TypeError):
        ddl_cls("SELECT 1")

    # Verify ZERO DDL SQL string building in `python/pgdorm/migrate/` or `python/pgdorm/runtime/`!
    ddl_prefixes = ("CREATE ", "ALTER ", "DROP ", "GRANT ", "ANALYZE ")
    ddl_str_hits: list[str] = []
    for subpkg in ("migrate", "runtime"):
        for p in sorted((PKG_ROOT / subpkg).rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    val = node.value.lstrip()
                    if any(val.startswith(pref) for pref in ddl_prefixes):
                        ddl_str_hits.append(
                            f"{p.relative_to(PKG_ROOT)}:{node.lineno} ({val[:32]!r})"
                        )
    assert not ddl_str_hits, (
        "All DDL SQL emission must live in Rust (`crates/pgdorm-compiler/src/ddl_ops/`), "
        "not Python strings:\n  " + "\n  ".join(ddl_str_hits)
    )

    # Verify ZERO tests call private `_execute_ddl(...)` directly!
    test_ddl_hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "_execute_ddl":
                test_ddl_hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno}")
    assert not test_ddl_hits, (
        "Tests must use typed `pg.apply_ddl(...)` / `pg.execute_step(...)` "
        "(zero `_execute_ddl` calls):\n  " + "\n  ".join(test_ddl_hits)
    )


def test_no_untyped_getattr_in_migrate_cli() -> None:
    """Forbid dynamic `getattr(...)` on CLI options in `migrate/_cli/` (keep typed dataclasses)."""
    cli_dir = PKG_ROOT / "migrate" / "_cli"
    hits: list[str] = []
    for p in sorted(cli_dir.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
            ):
                continue
            # Allow dynamic `module:attr` loading via `getattr(importlib.import_module(...), ...)`.
            first = node.args[0] if node.args else None
            is_module_loader = (
                isinstance(first, ast.Call)
                and isinstance(first.func, ast.Attribute)
                and first.func.attr == "import_module"
            )
            if not is_module_loader:
                hits.append(f"{p.relative_to(PKG_ROOT)}:{node.lineno} ({ast.unparse(node)})")
    assert not hits, (
        "CLI options in python/pgdorm/migrate/_cli/ must use typed dataclasses (no getattr):\n  "
        + "\n  ".join(hits)
    )


_MAX_FFI_ARITY = 8


def test_ffi_call_arity_cap() -> None:
    """Cap `_pgdorm` / `Rust*` / `_rust.*` FFI call arity at <= 8 args+kwargs."""
    violations: list[str] = []
    for p in sorted(PKG_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        ffi_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "pgdorm._pgdorm":
                for alias in node.names:
                    ffi_names.add(alias.asname or alias.name)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            arity = len(node.args) + len(node.keywords)
            if arity <= _MAX_FFI_ARITY:
                continue
            func_src = ast.unparse(node.func)
            root_name = func_src.split(".", 1)[0]
            if (
                root_name in ffi_names
                or "Rust" in func_src
                or "_pgdorm" in func_src
                or "._rust." in func_src
            ):
                violations.append(
                    f"{p.relative_to(PKG_ROOT)}:{node.lineno} {func_src} has {arity} args+kwargs"
                )
    assert not violations, (
        f"FFI calls into `_pgdorm` must stay <= {_MAX_FFI_ARITY} args+kwargs "
        "(pass a typed spec dict instead):\n  " + "\n  ".join(violations)
    )


def test_read_write_executor_boundaries() -> None:
    """Enforce read-only pool/tx isolation and prevent redundant `_WriteExecutor` method copies."""
    tx_hits: list[str] = []
    for fname in ("_pool.py", "_read_pool.py", "_executors.py", "_tx.py"):
        path = PKG_ROOT / "runtime" / fname
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for cls in tree.body:
            if not isinstance(cls, ast.ClassDef) or cls.name not in ("ReadPool", "ReadTransaction"):
                continue
            for node in ast.walk(cls):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == "Transaction"
                ):
                    tx_hits.append(f"runtime/{fname}:{node.lineno} ({cls.name})")
    assert not tx_hits, (
        "ReadPool and ReadTransaction must never instantiate writable Transaction(...):\n  "
        + "\n  ".join(tx_hits)
    )

    exec_path = PKG_ROOT / "runtime" / "_executors.py"
    exec_tree = ast.parse(exec_path.read_text(encoding="utf-8"), filename=str(exec_path))
    classes = {n.name: n for n in exec_tree.body if isinstance(n, ast.ClassDef)}
    read_defs = {
        n.name: n
        for n in classes["_ReadExecutor"].body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    write_defs = {
        n.name: n
        for n in classes["_WriteExecutor"].body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    dup_violations: list[str] = []
    for name, w_fn in sorted(write_defs.items()):
        r_fn = read_defs.get(name)
        if r_fn is None:
            continue
        w_body = [s for s in w_fn.body if not _is_docstring_stmt(s)]
        r_body = [s for s in r_fn.body if not _is_docstring_stmt(s)]
        same_body = ast.dump(ast.Module(body=w_body, type_ignores=[])) == ast.dump(
            ast.Module(body=r_body, type_ignores=[])
        )
        same_sig = ast.unparse(w_fn.args) == ast.unparse(r_fn.args)
        if same_body and (same_sig or len(w_body) > 1):
            dup_violations.append(
                f"_WriteExecutor.{name} (line {w_fn.lineno}) duplicates _ReadExecutor.{name}"
            )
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
# - catalog introspection RTT wave (`_enqueue_wave2`)
# - wire-pipelining `@pipe.wave` callback (`wave2`)
# - docsgen case-study GitLab link formatter (`issue_links`)
_TIMELESS_DEF_ALLOWLIST = frozenset(
    {
        ("python/pgdorm/migrate/_assimilate/_audit_pg.py", "_enqueue_wave2"),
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


def _scan_process_defs() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests", "tools", "bench"):
        root = REPO_ROOT / root_name
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if (rel, node.name) in _TIMELESS_DEF_ALLOWLIST:
                    continue
                if _PROCESS_TOKEN_RE.search(node.name) or _PROCESS_PASCAL_RE.search(node.name):
                    hits.append(f"symbol: {rel}:{node.lineno} {node.name}")
    return hits


def _scan_process_comments_and_docstrings() -> list[str]:
    hits: list[str] = []
    for root_name in ("python", "tests"):
        root = REPO_ROOT / root_name
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(REPO_ROOT).as_posix()
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(p))
            for node in ast.walk(tree):
                if isinstance(
                    node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    doc = ast.get_docstring(node, clean=False)
                    if doc and (m := _PROCESS_COMMENT_RE.search(doc)):
                        lineno = getattr(node, "lineno", 1)
                        hits.append(f"docstring: {rel}:{lineno} ({m.group(0)!r})")
            for tok in tokenize.generate_tokens(io.StringIO(src).readline):
                if tok.type == tokenize.COMMENT and (m := _PROCESS_COMMENT_RE.search(tok.string)):
                    hits.append(f"comment: {rel}:{tok.start[0]} ({m.group(0)!r})")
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
    hits: list[str] = []
    for p in sorted(TESTS_ROOT.rglob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and node.attr == "asyncio"
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "mark"
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "pytest"
            ):
                hits.append(f"{p.relative_to(TESTS_ROOT)}:{node.lineno}")
    assert not hits, (
        "Remove redundant `pytest.mark.asyncio` (global `asyncio_mode = 'auto'` is enabled):\n  "
        + "\n  ".join(hits)
    )


_RUST_COV_SUPPRESSION_RE = re.compile(
    r"#!?\[(?:cfg\s*\(\s*(?:not\s*\(\s*coverage\s*\)|coverage)\s*\)|coverage\s*\(\s*off\s*\))\]"
)
_RUST_TEST_ATTR_RE = re.compile(r"#\[(?:test|cfg\s*\(\s*test\s*\))\]")


def test_no_dead_rust_tests_in_excluded_pgdorm_py() -> None:
    """Forbid `#[test]` / `#[cfg(test)]` in `pgdorm-py` (excluded from `cargo test`)."""
    hits: list[str] = []
    py_crate = REPO_ROOT / "crates" / "pgdorm-py"
    for p in sorted(py_crate.rglob("*.rs")):
        for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if _RUST_TEST_ATTR_RE.search(line):
                hits.append(f"{p.relative_to(REPO_ROOT)}:{lineno}: {line.strip()}")
    assert not hits, (
        "Move pure Rust helpers and their `#[test]` blocks out of `pgdorm-py` into "
        "`pgdorm-ir`/`pgdorm-compiler`/`pgdorm-wire` so `cargo test` actually runs them:\n  "
        + "\n  ".join(hits)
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
