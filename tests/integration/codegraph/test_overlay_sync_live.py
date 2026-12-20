"""Live PostgreSQL tests for cold-overlay fallback, root_path preservation, and delta sync."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.codegraph as cg
from pgdorm.testing import TestDB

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
class _DeltaResult:
    present_paths: frozenset[str]
    changed_files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]
    unchanged_count: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _FullResult:
    files: tuple[_FileRec, ...]
    symbols: tuple[_SymbolRec, ...]
    edges: tuple[_EdgeRec, ...]


def _make_incremental_extractor(
    full_root_fn: Any,
) -> Any:
    def _extract_inc(
        root: Path,
        *,
        existing_files: Mapping[str, cg.ExistingFileMetaProto],
        seed_symbols: Sequence[cg.SeedSymbolProto] = (),
        paths: Sequence[str] | None = None,
    ) -> _DeltaResult:
        _ = (seed_symbols, paths)
        full = full_root_fn(root)
        present = frozenset(f.file_path for f in full.files)
        changed = tuple(
            f
            for f in full.files
            if (prev := existing_files.get(f.file_path)) is None
            or prev.content_hash != f.content_hash
        )
        changed_paths = {f.file_path for f in changed}
        syms = tuple(s for s in full.symbols if s.file_path in changed_paths)
        edges = tuple(e for e in full.edges if e.file_path in changed_paths)
        unchanged = len(present) - len(changed)
        return _DeltaResult(
            present_paths=present,
            changed_files=changed,
            symbols=syms,
            edges=edges,
            unchanged_count=unchanged,
        )

    return _extract_inc


async def test_root_path_preserved_and_cold_overlay_fallback_live(pg_db: TestDB) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)

    base = _FullResult(
        files=(
            _FileRec(
                file_path="tools/sync.py", content_hash="h1", source_text="def sync(): pass\n"
            ),
            _FileRec(
                file_path="examples/mig_blueprints_and_sync.py",
                content_hash="h2",
                source_text="def demo(): pass\n",
            ),
        ),
        symbols=(
            _SymbolRec(
                file_path="tools/sync.py",
                symbol_key="file:tools/sync.py",
                kind_id=int(cg.NodeKindType.FILE),
                name="sync.py",
                qualified_name="tools/sync.py",
            ),
            _SymbolRec(
                file_path="tools/sync.py",
                symbol_key="tools/sync.py::sync",
                name="sync",
                qualified_name="tools.sync.sync",
            ),
            _SymbolRec(
                file_path="examples/mig_blueprints_and_sync.py",
                symbol_key="examples/mig_blueprints_and_sync.py::demo",
                name="demo",
                qualified_name="examples.mig_blueprints_and_sync.demo",
            ),
        ),
        edges=(),
    )
    await cg.sync_extraction(
        pool, repo_key="demo", root_path="/main/checkout", workspace="main", result=base
    )

    # Secondary workspace sync MUST NOT overwrite CodeRepo.root_path.
    await cg.sync_extraction(
        pool, repo_key="demo", root_path="/overlay/ws", workspace="feat", result=base
    )
    row = await pool.one(select_root := pg.select(cg.CodeRepo).columns(cg.CodeRepo.root_path))
    assert row[0] == "/main/checkout"
    assert select_root is not None

    # Re-syncing main updates root_path cleanly.
    await cg.sync_extraction(
        pool, repo_key="demo", root_path="/main/moved", workspace="main", result=base
    )
    assert (await pool.one(pg.select(cg.CodeRepo).columns(cg.CodeRepo.root_path)))[0] == (
        "/main/moved"
    )

    # Secondary workspace synced without `main` -> cold lookup for another workspace returns None.
    await cg.sync_extraction(
        pool,
        repo_key="no_main",
        root_path="/no-main",
        workspace="solo",
        result=base,
    )
    assert (await cg.codegraph_status(pool, repo_key="no_main", workspace="other")).indexed is False

    # Cold overlay fallback reads base 'main' immediately without prior sync.
    st_cold = await cg.codegraph_status(pool, repo_key="demo", workspace="cold-ws")
    assert st_cold.indexed is True
    assert st_cold.is_base is False
    assert st_cold.fallback_to_base is True
    assert st_cold.file_count == 2
    assert st_cold.overlay_file_count == 0
    assert st_cold.tombstone_count == 0

    # Ranking puts tools/sync.py #1 ahead of examples/mig_blueprints_and_sync.py.
    found, _ = await cg.search_symbols(pool, "sync.py", repo_key="demo", workspace="cold-ws")
    assert found[0].file_path == "tools/sync.py"
    assert found[0].kind == "FILE"
    assert found[-1].file_path == "examples/mig_blueprints_and_sync.py"


async def test_sync_delta_and_incremental_workspace_live(pg_db: TestDB, tmp_path: Path) -> None:
    pool = pg_db
    await cg.init_codegraph(pool)
    repo = tmp_path / "inc_repo"
    (repo / "python").mkdir(parents=True)
    f_a = repo / "python" / "a.py"
    f_b = repo / "python" / "b.py"
    f_k = repo / "python" / "keep.py"
    orig_a = "def alpha():\n    return 1\n"
    orig_b = "def beta():\n    return 2\n"
    f_a.write_text(orig_a, encoding="utf-8")
    f_b.write_text(orig_b, encoding="utf-8")
    f_k.write_text("def keep():\n    return 0\n", encoding="utf-8")

    inc_fn = _make_incremental_extractor(cg.extract_repository)

    # First sync with incremental_extractor when repo is unindexed falls back to full extract.
    s0 = await cg.sync_workspace(
        pool, repo, repo_key="inc", workspace="main", incremental_extractor=inc_fn
    )
    assert s0.is_base is True
    assert s0.files_upserted == 3

    # Second sync with 0 changes uses delta path and performs zero writes.
    s1 = await cg.sync_workspace(
        pool, repo, repo_key="inc", workspace="main", incremental_extractor=inc_fn
    )
    assert s1.files_upserted == 0
    assert s1.files_deleted == 0
    assert s1.files_unchanged == 3

    # Empty workspace in DB falls back to full extraction cleanly.
    await cg.init_codegraph(pool, reset=True)
    await pool.execute(
        pg.insert(cg.CodeRepo(repo_key="empty", root_path=str(repo), schema_version=1))
    )
    repo_id = (await pool.one(pg.select(cg.CodeRepo).columns(cg.CodeRepo.code_repo_id)))[0]
    await pool.execute(pg.insert(cg.CodeWorkspace(code_repo_id=repo_id, name="main", is_base=True)))
    s_empty = await cg.sync_workspace(
        pool, repo, repo_key="empty", workspace="main", incremental_extractor=inc_fn
    )
    assert s_empty.files_upserted == 3

    # Overlay workspace: modify a.py, delete b.py (tombstone), add c.py, leave keep.py inherited.
    f_a.write_text(orig_a + "def extra():\n    return 3\n", encoding="utf-8")
    f_b.unlink()
    f_c = repo / "python" / "c.py"
    f_c.write_text("def gamma():\n    return 4\n", encoding="utf-8")
    ov1 = await cg.sync_workspace(
        pool, repo, repo_key="empty", workspace="feat", incremental_extractor=inc_fn
    )
    assert ov1.is_base is False
    assert ov1.files_upserted == 2
    assert ov1.files_tombstoned == 1

    # Second repo exercises code_workspace_id FALSE branch in base _load_effective_seed.
    await cg.sync_workspace(
        pool, repo, repo_key="second_inc", workspace="main", incremental_extractor=inc_fn
    )
    await cg.sync_workspace(
        pool, repo, repo_key="second_inc", workspace="main", incremental_extractor=inc_fn
    )

    # Syncing existing overlay with inherited keep.py hits overlay UNION ALL right arm.
    ov2 = await cg.sync_workspace(
        pool, repo, repo_key="empty", workspace="feat", incremental_extractor=inc_fn
    )
    assert ov2.files_upserted == 0
    assert ov2.files_tombstoned == 0
    assert ov2.files_deleted == 0

    # Revert a.py, restore b.py, remove c.py -> overlay rows pruned back to zero.
    f_a.write_text(orig_a, encoding="utf-8")
    f_b.write_text(orig_b, encoding="utf-8")
    f_c.unlink()
    ov3 = await cg.sync_workspace(
        pool, repo, repo_key="empty", workspace="feat", incremental_extractor=inc_fn
    )
    assert ov3.files_deleted == 3
    st_feat = await cg.codegraph_status(pool, repo_key="empty", workspace="feat")
    assert st_feat.overlay_file_count == 0

    # Base delta sync with modified file exercises sync_delta_extraction is_base=True directly.
    b_delta = await cg.sync_delta_extraction(
        pool,
        scope=cg.WorkspaceScope(repo_key="empty", workspace="main"),
        root_path=str(repo),
        delta=cg.DeltaBatch(
            present_paths=frozenset({"python/a.py", "python/b.py"}),
            changed_files=(_FileRec(file_path="python/a.py", content_hash="h_base_new"),),
            symbols=(),
            edges=(),
        ),
    )
    assert b_delta.is_base is True
    assert b_delta.files_upserted == 1
    assert b_delta.files_unchanged == 1
