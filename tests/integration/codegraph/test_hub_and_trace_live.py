"""Live PostgreSQL tests for mega-hub dampening, hunk-scoped affected, and trace_path."""

import importlib
import io
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import pgdorm.codegraph as cg
from pgdorm.testing import TestDB

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")

pytestmark = pytest.mark.integration


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileRec:
    file_path: str
    language_id: int = int(cg.LanguageType.PYTHON)
    content_hash: str
    size_bytes: int = 12
    mtime_ns: int = 100
    source_text: str = "def f(): pass\n"


@dataclass(frozen=True, kw_only=True, slots=True)
class _SymbolRec:
    file_path: str
    symbol_key: str
    kind_id: int = int(cg.NodeKindType.FUNCTION)
    language_id: int = int(cg.LanguageType.PYTHON)
    name: str
    qualified_name: str
    signature: str = "() -> None"
    start_line: int = 1
    end_line: int = 5
    is_exported: bool = True
    metadata: tuple[tuple[str, str | int | bool], ...] = ()
    cognitive_complexity: int | None = None
    param_count: int | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class _EdgeRec:
    file_path: str
    source_key: str
    target_key: str
    kind_id: int = int(cg.EdgeKindType.CALLS)
    provenance_id: int = int(cg.ProvenanceType.AST)
    line: int = 2
    confidence: int = 100
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class _FullResult:
    files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]


def _install_fake_git_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake_git = bin_dir / "git"
    fake_git.write_text(
        f"#!{sys.executable}\n"
        "print('--- a/python/pkg/core.py\\n+++ b/python/pkg/core.py\\n@@ -12,4 +12,4 @@')\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _build_hub_fixture() -> _FullResult:
    py_lang = int(cg.LanguageType.PYTHON)
    rs_lang = int(cg.LanguageType.RUST)
    calls = int(cg.EdgeKindType.CALLS)
    ffi = int(cg.EdgeKindType.FFI_BINDS)
    files = [
        _FileRec(file_path="python/pkg/core.py", content_hash="hc"),
        _FileRec(file_path="python/pkg/hub.py", content_hash="hh"),
        _FileRec(file_path="python/pkg/entry.py", content_hash="he"),
        _FileRec(file_path="python/pgdorm/_pgdorm.pyi", content_hash="hp"),
        _FileRec(file_path="crates/pgdorm-py/src/lib.rs", language_id=rs_lang, content_hash="hr1"),
        _FileRec(
            file_path="crates/pgdorm-core/src/lib.rs", language_id=rs_lang, content_hash="hr2"
        ),
        _FileRec(file_path="tests/unit/test_direct.py", content_hash="hu1"),
        _FileRec(file_path="tests/unit/test_transitive.py", content_hash="hu2"),
        _FileRec(file_path="tests/integration/test_int.py", content_hash="hi1"),
        _FileRec(file_path="python/pkg/test_helper.py", content_hash="hth"),
    ]
    cls_kind = int(cg.NodeKindType.CLASS)
    mth_kind = int(cg.NodeKindType.METHOD)
    symbols = [
        _SymbolRec(
            file_path="python/pkg/core.py", symbol_key="file:python/pkg/core.py",
            kind_id=int(cg.NodeKindType.FILE), name="core.py", qualified_name="core.py",
            start_line=1, end_line=60,
        ),
        _SymbolRec(
            file_path="python/pkg/core.py", symbol_key="core::BigBox", kind_id=cls_kind,
            name="BigBox", qualified_name="pkg.BigBox", start_line=5, end_line=50,
        ),
        _SymbolRec(
            file_path="python/pkg/core.py", symbol_key="core::method_one", kind_id=mth_kind,
            name="method_one", qualified_name="pkg.BigBox.method_one", start_line=10, end_line=20,
        ),
        _SymbolRec(
            file_path="python/pkg/core.py", symbol_key="core::method_two", kind_id=mth_kind,
            name="method_two", qualified_name="pkg.BigBox.method_two", start_line=30, end_line=40,
        ),
        _SymbolRec(
            file_path="python/pkg/hub.py", symbol_key="hub::MegaHub", kind_id=cls_kind,
            name="MegaHub", qualified_name="pkg.MegaHub",
        ),
        _SymbolRec(
            file_path="python/pkg/entry.py", symbol_key="entry::py_entry",
            name="py_entry", qualified_name="pkg.py_entry",
        ),
        _SymbolRec(
            file_path="python/pgdorm/_pgdorm.pyi", symbol_key="pyi::stub_fn",
            name="stub_fn", qualified_name="pgdorm._pgdorm.stub_fn",
        ),
        _SymbolRec(
            file_path="crates/pgdorm-py/src/lib.rs", symbol_key="rs::py_bind",
            language_id=rs_lang, name="py_bind", qualified_name="pgdorm_py.py_bind",
        ),
        _SymbolRec(
            file_path="crates/pgdorm-core/src/lib.rs", symbol_key="rs::core_fn",
            language_id=rs_lang, name="core_fn", qualified_name="pgdorm_core.core_fn",
        ),
        _SymbolRec(
            file_path="tests/unit/test_direct.py", symbol_key="tu::test_direct",
            name="test_direct", qualified_name="tests.test_direct",
        ),
        _SymbolRec(
            file_path="tests/unit/test_transitive.py", symbol_key="tu::test_transitive",
            name="test_transitive", qualified_name="tests.test_transitive",
        ),
        _SymbolRec(
            file_path="tests/integration/test_int.py", symbol_key="ti::test_int",
            name="test_int", qualified_name="tests.test_int",
        ),
        _SymbolRec(
            file_path="python/pkg/test_helper.py", symbol_key="th::test_helper",
            name="test_helper", qualified_name="pkg.test_helper",
        ),
    ]  # fmt: skip
    edges = [
        _EdgeRec(
            file_path="python/pkg/hub.py", source_key="hub::MegaHub", target_key="core::method_one"
        ),
        _EdgeRec(
            file_path="tests/unit/test_direct.py",
            source_key="tu::test_direct",
            target_key="core::method_one",
        ),
        _EdgeRec(
            file_path="tests/integration/test_int.py",
            source_key="ti::test_int",
            target_key="core::method_one",
        ),
        _EdgeRec(
            file_path="python/pkg/entry.py",
            source_key="entry::py_entry",
            target_key="core::method_one",
        ),
        _EdgeRec(
            file_path="tests/unit/test_transitive.py",
            source_key="tu::test_transitive",
            target_key="entry::py_entry",
        ),
        _EdgeRec(
            file_path="python/pkg/entry.py",
            source_key="entry::py_entry",
            target_key="pyi::stub_fn",
        ),
        _EdgeRec(
            file_path="crates/pgdorm-py/src/lib.rs",
            source_key="rs::py_bind",
            target_key="pyi::stub_fn",
            kind_id=ffi,
        ),
        _EdgeRec(
            file_path="crates/pgdorm-py/src/lib.rs",
            source_key="rs::py_bind",
            target_key="rs::core_fn",
        ),
        _EdgeRec(
            file_path="python/pkg/entry.py",
            source_key="entry::py_entry",
            target_key="th::test_helper",
        ),
        _EdgeRec(
            file_path="python/pkg/test_helper.py",
            source_key="th::test_helper",
            target_key="core::method_one",
        ),
        _EdgeRec(
            file_path="tests/unit/test_direct.py",
            source_key="tu::test_direct",
            target_key="entry::py_entry",
        ),
        _EdgeRec(
            file_path="python/pkg/entry.py",
            source_key="entry::py_entry",
            target_key="core::BigBox",
            kind_id=int(cg.EdgeKindType.CONTAINS),
        ),
    ]
    for i in range(42):
        fp = f"python/fanout/m{i:02d}.py"
        files.append(_FileRec(file_path=fp, language_id=py_lang, content_hash=f"hf{i}"))
        symbols.append(
            _SymbolRec(
                file_path=fp,
                symbol_key=f"fan::{i:02d}",
                name=f"fan_{i:02d}",
                qualified_name=f"fanout.fan_{i:02d}",
            )
        )
        edges.append(
            _EdgeRec(
                file_path=fp, source_key=f"fan::{i:02d}", target_key="hub::MegaHub", kind_id=calls
            )
        )
    return _FullResult(files=tuple(files), symbols=tuple(symbols), edges=tuple(edges))


async def _sync_feat_overlay(pool: TestDB, tmp_path: Path, fixture: _FullResult) -> None:
    rs_lang = int(cg.LanguageType.RUST)
    contains = int(cg.EdgeKindType.CONTAINS)
    present = frozenset((*(f.file_path for f in fixture.files), "python/pkg/test_ov_helper.py"))
    await cg.sync_delta_extraction(
        pool,
        scope=cg.WorkspaceScope(repo_key="hubrepo", workspace="feat"),
        root_path=str(tmp_path),
        delta=cg.DeltaBatch(
            present_paths=present,
            changed_files=(
                _FileRec(file_path="python/pkg/entry.py", content_hash="he_ov"),
                _FileRec(
                    file_path="crates/pgdorm-py/src/lib.rs",
                    language_id=rs_lang,
                    content_hash="hr_ov",
                ),
                _FileRec(file_path="tests/unit/test_direct.py", content_hash="hu1_ov"),
                _FileRec(file_path="python/pkg/test_ov_helper.py", content_hash="htov"),
            ),
            symbols=(
                _SymbolRec(
                    file_path="python/pkg/entry.py",
                    symbol_key="entry::py_entry",
                    name="py_entry",
                    qualified_name="pkg.py_entry",
                ),
                _SymbolRec(
                    file_path="crates/pgdorm-py/src/lib.rs",
                    symbol_key="rs::py_bind",
                    language_id=rs_lang,
                    name="py_bind",
                    qualified_name="pgdorm_py.py_bind",
                ),
                _SymbolRec(
                    file_path="tests/unit/test_direct.py",
                    symbol_key="tu::test_direct",
                    name="test_direct",
                    qualified_name="tests.test_direct",
                ),
                _SymbolRec(
                    file_path="python/pkg/test_ov_helper.py",
                    symbol_key="th::test_ov",
                    name="test_ov",
                    qualified_name="pkg.test_ov",
                ),
            ),
            edges=(
                _EdgeRec(
                    file_path="python/pkg/entry.py",
                    source_key="entry::py_entry",
                    target_key="core::method_one",
                ),
                _EdgeRec(
                    file_path="python/pkg/entry.py",
                    source_key="entry::py_entry",
                    target_key="pyi::stub_fn",
                ),
                _EdgeRec(
                    file_path="python/pkg/entry.py",
                    source_key="entry::py_entry",
                    target_key="core::BigBox",
                    kind_id=contains,
                ),
                _EdgeRec(
                    file_path="python/pkg/entry.py",
                    kind_id=contains,
                    source_key="file:python/pkg/entry.py",
                    target_key="entry::py_entry",
                ),
                _EdgeRec(
                    file_path="crates/pgdorm-py/src/lib.rs",
                    source_key="rs::py_bind",
                    target_key="pyi::stub_fn",
                    kind_id=int(cg.EdgeKindType.FFI_BINDS),
                ),
                _EdgeRec(
                    file_path="crates/pgdorm-py/src/lib.rs",
                    source_key="rs::py_bind",
                    target_key="rs::core_fn",
                ),
                _EdgeRec(
                    file_path="tests/unit/test_direct.py",
                    source_key="tu::test_direct",
                    target_key="entry::py_entry",
                ),
                _EdgeRec(
                    file_path="python/pkg/test_ov_helper.py",
                    source_key="th::test_ov",
                    target_key="entry::py_entry",
                ),
            ),
        ),
    )


async def _assert_overlay_traces(pool: TestDB) -> None:
    feat_scope = cg.WorkspaceScope(repo_key="hubrepo", workspace="feat")
    tr = cg.trace_path
    assert (
        await tr(
            pool,
            "py_entry",
            "core_fn",
            scope=feat_scope,
            options=cg.TraceOptions(direction="forward", max_depth=5),
        )
    ).found
    assert not (
        await tr(
            pool,
            "py_entry",
            "core_fn",
            scope=feat_scope,
            options=cg.TraceOptions(direction="forward", max_depth=1),
        )
    ).found
    assert not (
        await tr(
            pool,
            "py_entry",
            "core_fn",
            scope=feat_scope,
            options=cg.TraceOptions(direction="forward", max_depth=1, include_tests=True),
        )
    ).found
    for src in (
        "py_entry",
        "test_direct",
        "test_int",
        "test_ov",
        "test_helper",
        "method_one",
        "MegaHub",
    ):
        assert not (
            await tr(
                pool,
                src,
                "method_two",
                scope=feat_scope,
                options=cg.TraceOptions(direction="both", max_depth=2),
            )
        ).found


async def test_hub_dampening_hunk_affected_and_trace_live(
    pg_db: TestDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    fixture = _build_hub_fixture()
    await cg.sync_extraction(
        pool, repo_key="hubrepo", root_path=str(tmp_path), workspace="main", result=fixture
    )

    # Hunk-scoped affected on method_one damps MegaHub and ranks direct tests first.
    aff = await cg.find_affected(
        pool, ["python/pkg/core.py:12-15"], repo_key="hubrepo", max_depth=3
    )
    assert aff.hub_damped == ("pkg.MegaHub",)
    assert aff.direct_unit_tests == ("python/pkg/test_helper.py", "tests/unit/test_direct.py")
    assert aff.direct_integration_tests == ("tests/integration/test_int.py",)
    assert aff.unit_tests == (
        "python/pkg/test_helper.py",
        "tests/unit/test_direct.py",
        "tests/unit/test_transitive.py",
    )
    assert not any("python/fanout/" in p for p in aff.python_files)

    # Querying MegaHub directly as sole focal symbol expands its depth-1 callers normally.
    imp_hub = await cg.compute_impact(pool, "MegaHub", repo_key="hubrepo", max_depth=2)
    assert sum(1 for p in imp_hub.python_files if p.startswith("python/fanout/")) == 42

    # trace_path across Python -> PyO3 stub <-> Rust -> Rust core.
    main_scope = cg.WorkspaceScope(repo_key="hubrepo")
    tr_fwd = await cg.trace_path(
        pool,
        "py_entry",
        "core_fn",
        scope=main_scope,
        options=cg.TraceOptions(direction="forward", max_depth=5),
    )
    assert tr_fwd.found is True
    assert [s.symbol.name for s in tr_fwd.steps] == ["py_entry", "stub_fn", "py_bind", "core_fn"]
    assert any(s.edge_kind == "FFI_BINDS" for s in tr_fwd.steps)

    tr_rev = await cg.trace_path(
        pool,
        "core_fn",
        "py_entry",
        scope=main_scope,
        options=cg.TraceOptions(direction="reverse", max_depth=5),
    )
    assert tr_rev.found is True
    assert [s.symbol.name for s in tr_rev.steps] == ["core_fn", "py_bind", "stub_fn", "py_entry"]

    tr = cg.trace_path
    assert not (
        await tr(
            pool, "test_direct", "core_fn", scope=main_scope, options=cg.TraceOptions(max_depth=6)
        )
    ).found
    assert (
        await tr(
            pool,
            "test_direct",
            "core_fn",
            scope=main_scope,
            options=cg.TraceOptions(max_depth=6, include_tests=True),
        )
    ).found
    for src in ("py_entry", "test_helper", "method_one"):
        assert not (
            await tr(
                pool,
                src,
                "method_two",
                scope=main_scope,
                options=cg.TraceOptions(direction="both", max_depth=2),
            )
        ).found
    # Same-symbol, max_depth=0, unreachable, missing, invalid direction, unindexed repo.
    tr_same = await tr(pool, "py_entry", "py_entry", scope=main_scope)
    assert tr_same.found
    assert len(tr_same.steps) == 1
    assert not (
        await tr(
            pool, "py_entry", "core_fn", scope=main_scope, options=cg.TraceOptions(max_depth=0)
        )
    ).found
    assert not (await tr(pool, "py_entry", "method_two", scope=main_scope)).found
    assert not (await tr(pool, "missing", "core_fn", scope=main_scope)).found
    assert not (
        await tr(pool, "py_entry", "core_fn", scope=cg.WorkspaceScope(repo_key="no_repo"))
    ).found
    with pytest.raises(ValueError, match="Invalid direction"):
        await tr(
            pool,
            "a",
            "b",
            scope=main_scope,
            options=cg.TraceOptions(direction="up"),  # ty: ignore[invalid-argument-type]
        )

    # Empty frontier break in level-synchronous impact BFS when a leaf symbol has no callers.
    assert (
        await cg.compute_impact(pool, "method_two", repo_key="hubrepo", max_depth=2)
    ).impacted == ()

    # Secondary overlay exercises hub dampening, FFI overrides, CONTAINS, and test-path filters.
    await _sync_feat_overlay(pool, tmp_path, fixture)
    aff_ov = await cg.find_affected(
        pool, ["python/pkg/core.py:12-15"], repo_key="hubrepo", workspace="feat", max_depth=3
    )
    assert aff_ov.hub_damped == ("pkg.MegaHub",)
    imp_bind_ov = await cg.compute_impact(
        pool, "py_bind", repo_key="hubrepo", workspace="feat", max_depth=3
    )
    assert any(h.edge_kind == "FFI_BINDS" for h in imp_bind_ov.ffi_hops)
    await _assert_overlay_traces(pool)

    # Exercise reverse frontier expansion and MegaHub traversal without blowing up.
    tr_hub = await tr(
        pool,
        "fan_00",
        "core_fn",
        scope=main_scope,
        options=cg.TraceOptions(direction="both", max_depth=6),
    )
    assert tr_hub.found
    assert (tr_hub.steps[0].symbol.name, tr_hub.steps[-1].symbol.name) == ("fan_00", "core_fn")

    # CLI trace + affected --diff using a temporary executable git shim in tmp_path.
    git_repo = tmp_path / "git_diff_repo"
    git_repo.mkdir()
    _install_fake_git_diff(tmp_path, monkeypatch)
    out = io.StringIO()
    err = io.StringIO()
    rc_tr = await _cli.run_cli(
        ["trace", "py_entry", "core_fn", "--repo-key", "hubrepo", "--dsn", pool.dsn],
        out_stream=out,
        err_stream=err,
    )
    assert rc_tr == 0
    assert "FFI_BINDS" in out.getvalue()

    out_diff = io.StringIO()
    rc_diff = await _cli.run_cli(
        ["affected", "--diff", "--root", str(git_repo), "--repo-key", "hubrepo", "--dsn", pool.dsn],
        out_stream=out_diff,
        err_stream=err,
    )
    assert rc_diff == 0
    assert "hub_damped=pkg.MegaHub" in out_diff.getvalue()
    assert "tests/unit/test_direct.py" in out_diff.getvalue()
