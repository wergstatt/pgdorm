import ast
import importlib

import pytest

import pgdorm as pg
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
        pg.ReadPool,
        pg.Transaction,
        pg.ReadTransaction,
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
