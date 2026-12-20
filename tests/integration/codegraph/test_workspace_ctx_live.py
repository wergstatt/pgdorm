"""Live PostgreSQL tests for workspace auto-detection and cascade `drop_workspace`."""

import importlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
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
    end_line: int = 2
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
    line: int = 1
    confidence: int = 100
    detail: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class _Extraction:
    files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]


def _sample_extraction(file_path: str, sym_name: str, content_hash: str) -> _Extraction:
    key = f"{file_path}::{sym_name}"
    return _Extraction(
        files=(_FileRec(file_path=file_path, content_hash=content_hash),),
        symbols=(
            _SymbolRec(
                file_path=file_path,
                symbol_key=key,
                name=sym_name,
                qualified_name=f"pkg.{sym_name}",
            ),
        ),
        edges=(_EdgeRec(file_path=file_path, source_key=key, target_key=key),),
    )


async def test_drop_workspace_cascades_overlay_and_protects_main(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)

    with pytest.raises(ValueError, match="Cannot drop base workspace 'main'"):
        await cg.drop_workspace(pool, repo_key="demo", workspace="main")

    await cg.sync_extraction(
        pool,
        repo_key="demo",
        root_path="/demo",
        workspace="main",
        result=_sample_extraction("base.py", "base_fn", "hb1"),
    )
    await cg.sync_extraction(
        pool,
        repo_key="demo",
        root_path="/demo-feat",
        workspace="feat",
        result=_sample_extraction("feat.py", "feat_fn", "hf1"),
    )
    await cg.sync_extraction(
        pool,
        repo_key="other",
        root_path="/other",
        workspace="main",
        result=_sample_extraction("other.py", "other_fn", "ho1"),
    )

    assert await cg.drop_workspace(pool, repo_key="demo", workspace="missing") is False
    assert await cg.drop_workspace(pool, repo_key="no_such_repo", workspace="feat") is False
    assert await cg.drop_workspace(pool, repo_key="demo", workspace="feat") is True
    assert await cg.drop_workspace(pool, repo_key="demo", workspace="feat") is False

    # Base workspace and other repo remain untouched while feat's cascaded rows are gone.
    remaining_ws = await pool.all(
        pg.select(cg.CodeWorkspace)
        .columns(cg.CodeWorkspace.name)
        .join(cg.CodeRepo)
        .where(cg.CodeRepo.repo_key == "demo")
    )
    assert [r[0] for r in remaining_ws] == ["main"]
    assert len(await pool.all(pg.select(cg.GraphFile))) == 2
    assert len(await pool.all(pg.select(cg.SymbolNode))) == 2
    assert len(await pool.all(pg.select(cg.SymbolEdge))) == 2


async def test_sync_and_cli_auto_detect_jj_workspace_and_drop(
    pg_db: TestDB,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pool = pg_db
    dsn = pool.dsn
    await cg.init_codegraph(pool)

    base_repo = tmp_path / "sample_repo"
    (base_repo / ".jj" / "repo").mkdir(parents=True)
    ws_dir = tmp_path / "ws_worker"
    (ws_dir / ".jj").mkdir(parents=True)
    (ws_dir / ".jj" / "repo").write_text("../../sample_repo/.jj/repo", encoding="utf-8")
    (ws_dir / "python").mkdir()
    (ws_dir / "python" / "app.py").write_text("def worker_fn():\n    return 1\n", encoding="utf-8")

    monkeypatch.delenv(cg.ENV_WORKSPACE_VAR, raising=False)
    stats = await cg.sync_workspace(pool, ws_dir)
    assert stats.workspace == "ws_worker"
    assert stats.is_base is False
    st = await cg.codegraph_status(pool, repo_key="sample_repo", workspace="ws_worker")
    assert st.indexed is True

    async def run(argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        rc = await _cli.run_cli(argv, out_stream=out, err_stream=err)
        return rc, out.getvalue(), err.getvalue()

    monkeypatch.chdir(ws_dir)
    rc, out, _ = await run(["status", "--dsn", dsn])
    assert rc == 0
    assert "repo: sample_repo" in out
    assert "workspace: ws_worker (overlay)" in out

    rc, out, _ = await run(["drop-workspace", "ws_worker", "--dsn", dsn])
    assert rc == 0
    assert "Dropped sample_repo/ws_worker" in out

    rc, out, _ = await run(["drop-workspace", "ws_worker", "--dsn", dsn])
    assert rc == 0
    assert "Workspace not found: sample_repo/ws_worker" in out
