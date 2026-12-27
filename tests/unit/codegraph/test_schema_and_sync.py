import importlib
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

import pytest

import pgdorm.codegraph as cg

_schema: Any = importlib.import_module("pgdorm.codegraph._schema")
_sync: Any = importlib.import_module("pgdorm.codegraph._sync")

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileRec:
    file_path: str
    language_id: int = int(cg.LanguageType.PYTHON)
    content_hash: str
    size_bytes: int = 10
    mtime_ns: int = 1
    source_text: str = ""


def test_codegraph_schema_registry_and_type_tables() -> None:
    assert cg.CODEGRAPH_SCHEMA == "_pgdc"
    assert _schema.CODEGRAPH_SCHEMA_VERSION == 5
    assert cg.BASE_WORKSPACE == "main"
    assert len(cg.CODEGRAPH_REGISTRY.tables) == 10
    assert cg.QueryLog in cg.CODEGRAPH_REGISTRY.tables
    for tbl in cg.CODEGRAPH_REGISTRY.tables:
        assert tbl.__pg_schema__ == cg.CODEGRAPH_SCHEMA
    for cache_tbl in (cg.CodeRepo, cg.CodeWorkspace, cg.GraphFile, cg.SymbolNode, cg.SymbolEdge):
        assert cache_tbl.__pg_unlogged__ is True
        assert cache_tbl.__pg_resolved_checks__
    for durable_tbl in (
        cg.LanguageType,
        cg.NodeKindType,
        cg.EdgeKindType,
        cg.ProvenanceType,
        cg.QueryLog,
    ):
        assert durable_tbl.__pg_unlogged__ is False
    assert any("gin_trgm_ops" in ix.opclasses for ix in cg.SymbolNode.__pg_resolved_indexes__)
    assert cg.SymbolNode.__pg_columns__["line_span"].generated is not None
    assert cg.SymbolNode.__pg_columns__["line_span"].generated.stored is False
    assert cg.SymbolNode.__pg_columns__["search_tsv"].generated is not None
    assert cg.SymbolNode.__pg_columns__["search_tsv"].generated.stored is True
    assert cg.QueryLog.__pg_columns__["total_ms"].generated is not None
    assert cg.QueryLog.__pg_columns__["total_ms"].generated.stored is False
    assert [m.value for m in cg.LanguageType] == [1, 2]
    assert cg.LanguageType.PYTHON == 1
    assert cg.LanguageType.MARKDOWN == 2
    assert not hasattr(cg.LanguageType, "RUST")
    assert not hasattr(cg.NodeKindType, "STRUCT")
    assert not hasattr(cg.NodeKindType, "TRAIT")
    assert not hasattr(cg.EdgeKindType, "FFI_BINDS")
    assert not hasattr(cg.EdgeKindType, "IMPLEMENTS")
    assert not hasattr(cg.ProvenanceType, "FFI_ATTR")
    assert cg.NodeKindType.PG_TABLE == 9
    assert cg.NodeKindType.DOC_SECTION == 10
    assert cg.NodeKindType.PG_COLUMN == 11
    assert cg.NodeKindType.PG_CONSTRAINT == 12
    assert cg.NodeKindType.ENTRYPOINT == 13
    assert cg.NodeKindType.SQL_SHAPE == 14
    assert cg.EdgeKindType.READS_TABLE == 7
    assert cg.EdgeKindType.DOCUMENTS == 8
    assert cg.EdgeKindType.WRITES_TABLE == 9
    assert cg.EdgeKindType.TYPE_ONLY_IMPORT == 17
    assert cg.ProvenanceType.DOC_LINK == 3
    assert cg.ProvenanceType.HEURISTIC == 7


def test_resolve_dsn_explicit_env_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cg.ENV_DSN_VAR, raising=False)
    assert _sync.resolve_dsn("  postgresql://u:p@h:5432/db  ") == "postgresql://u:p@h:5432/db"

    monkeypatch.setenv(cg.ENV_DSN_VAR, "postgresql://env@localhost:5432/cg")
    assert _sync.resolve_dsn() == "postgresql://env@localhost:5432/cg"

    monkeypatch.delenv(cg.ENV_DSN_VAR, raising=False)
    with pytest.raises(ValueError, match=cg.ENV_DSN_VAR):
        _sync.resolve_dsn()

    with pytest.raises(ValueError, match=cg.ENV_DSN_VAR):
        _sync.resolve_dsn("   ")


def test_compute_base_diff_tracks_adds_updates_unchanged_and_deletes() -> None:
    existing = {"a.py": "h1", "b.py": "h2", "removed.py": "h3"}
    incoming = [
        _FileRec(file_path="a.py", content_hash="h1"),
        _FileRec(file_path="b.py", content_hash="h2-new"),
        _FileRec(file_path="added.py", content_hash="h4"),
    ]
    diff = _sync.compute_base_diff(existing, incoming)
    assert [f.file_path for f in diff.upsert_files] == ["b.py", "added.py"]
    assert diff.delete_files == ("removed.py",)
    assert diff.unchanged_count == 1


def test_compute_overlay_diff_handles_cow_tombstones_and_reverts() -> None:
    base_hashes = {
        "inherited.py": "h_inh",
        "reverted.py": "h_rev",
        "modified.py": "h_mod",
        "still_mod.py": "h_sm",
        "deleted.py": "h_del",
        "already_tomb.py": "h_at",
    }
    overlay_rows = {
        "reverted.py": ("h_old_ov", False),
        "still_mod.py": ("h_sm_ov", False),
        "already_tomb.py": ("", True),
        "ws_dropped.py": ("h_ws_old", False),
    }
    incoming = [
        _FileRec(file_path="inherited.py", content_hash="h_inh"),
        _FileRec(file_path="reverted.py", content_hash="h_rev"),
        _FileRec(file_path="modified.py", content_hash="h_mod_ov"),
        _FileRec(file_path="still_mod.py", content_hash="h_sm_ov"),
        _FileRec(file_path="ws_new.py", content_hash="h_ws_new"),
    ]
    diff = _sync.compute_overlay_diff(base_hashes, overlay_rows, incoming)
    assert [f.file_path for f in diff.upsert_files] == ["modified.py", "ws_new.py"]
    assert diff.tombstone_files == ("deleted.py",)
    assert diff.delete_overlay_files == ("reverted.py", "ws_dropped.py")
    # inherited.py + still_mod.py + already_tomb.py
    assert diff.unchanged_count == 3


def test_compute_delta_diffs_base_and_overlay() -> None:
    base_existing = {"a.py": "h1", "b.py": "h2", "removed.py": "h3"}
    base_present = frozenset({"a.py", "b.py", "added.py"})
    base_changed = [
        _FileRec(file_path="a.py", content_hash="h1"),
        _FileRec(file_path="b.py", content_hash="h2-new"),
        _FileRec(file_path="added.py", content_hash="h4"),
    ]
    bdiff = _sync.compute_base_delta_diff(base_existing, base_present, base_changed)
    assert [f.file_path for f in bdiff.upsert_files] == ["b.py", "added.py"]
    assert bdiff.delete_files == ("removed.py",)
    assert bdiff.unchanged_count == 1

    # Zero-change base delta produces zero writes.
    noop = _sync.compute_base_delta_diff(
        {"a.py": "h1", "b.py": "h2"}, frozenset({"a.py", "b.py"}), ()
    )
    assert noop.upsert_files == ()
    assert noop.delete_files == ()
    assert noop.unchanged_count == 2

    # Overlay delta: modify, revert-to-base, delete->tombstone, drop ws-only, skip unchanged.
    base_hashes = {
        "inherited.py": "h_inh",
        "reverted.py": "h_rev",
        "modified.py": "h_mod",
        "still_mod.py": "h_sm",
        "deleted.py": "h_del",
        "already_tomb.py": "h_at",
    }
    overlay_rows = {
        "reverted.py": ("h_old_ov", False),
        "still_mod.py": ("h_sm_ov", False),
        "already_tomb.py": ("", True),
        "ws_dropped.py": ("h_ws_old", False),
    }
    present = frozenset({"inherited.py", "reverted.py", "modified.py", "still_mod.py", "ws_new.py"})
    changed = [
        _FileRec(file_path="reverted.py", content_hash="h_rev"),
        _FileRec(file_path="modified.py", content_hash="h_mod_ov"),
        _FileRec(file_path="ws_new.py", content_hash="h_ws_new"),
    ]
    odiff = _sync.compute_overlay_delta_diff(base_hashes, overlay_rows, present, changed)
    assert [f.file_path for f in odiff.upsert_files] == ["modified.py", "ws_new.py"]
    assert odiff.tombstone_files == ("deleted.py",)
    assert odiff.delete_overlay_files == ("reverted.py", "ws_dropped.py")
    assert odiff.unchanged_count == 3


def test_codegraph_main_entrypoint() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pgdorm.codegraph"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "pgdorm-codegraph" in proc.stdout


def test_codegraph_public_all_excludes_internal_sync_protocols_and_diffs() -> None:
    trimmed = {
        "BaseDiff",
        "CODEGRAPH_SCHEMA_VERSION",
        "DeltaBatch",
        "DeltaBatchProto",
        "EdgeRecordProto",
        "ExistingFileMeta",
        "ExistingFileMetaProto",
        "ExtractionResultProto",
        "FileRecordProto",
        "IncrementalExtractionResult",
        "IncrementalExtractionResultProto",
        "IncrementalExtractorFn",
        "OverlayDiff",
        "SeedSymbol",
        "SeedSymbolProto",
        "SymbolRecordProto",
        "collect_vcs_churn",
        "compute_base_delta_diff",
        "compute_base_diff",
        "compute_overlay_delta_diff",
        "compute_overlay_diff",
        "ensure_database",
        "extract_incremental",
        "render_dot_graph",
        "resolve_dsn",
        "sync_delta_extraction",
    }
    assert trimmed.isdisjoint(cg.__all__)
    assert len(cg.__all__) == 75


def test_usage_stats_formatting_and_stat_cache(tmp_path: Any) -> None:
    usage = importlib.import_module("pgdorm.codegraph._sync._usage")
    fresh = importlib.import_module("pgdorm.codegraph._query._freshness")

    assert usage._percentile([], 0.5) == 0
    assert usage._percentile([10, 50, 20, 40, 30], 0.5) == 30
    assert usage._percentile([10, 50, 20, 40, 30], 0.95) == 40

    empty_rep = cg.UsageStatsReport(
        repo_key="demo",
        days=7,
        total_calls=0,
        mcp_calls=0,
        cli_calls=0,
        empty_calls=0,
        error_calls=0,
        tools=(),
        top_missed_queries=(),
        unused_tools=(),
    )
    empty_txt = usage.format_usage_stats(empty_rep)
    assert "total=0" in empty_txt
    assert "Per-Tool Breakdown" not in empty_txt

    pop_rep = cg.UsageStatsReport(
        repo_key="demo",
        days=30,
        total_calls=4,
        mcp_calls=3,
        cli_calls=1,
        empty_calls=1,
        error_calls=0,
        tools=(
            cg.ToolUsageRow(
                tool_name="pgdorm_cg_explore",
                calls=4,
                mcp_calls=3,
                cli_calls=1,
                empty_calls=1,
                error_calls=0,
                p50_sync_ms=2,
                p50_query_ms=14,
                p95_query_ms=22,
            ),
        ),
        top_missed_queries=(("pgdorm_cg_explore", "missing_sym", 1),),
        unused_tools=("pgdorm_cg_viz",),
    )
    pop_txt = usage.format_usage_stats(pop_rep)
    assert "Per-Tool Breakdown" in pop_txt
    assert "Top Zero-Hit Queries" in pop_txt
    assert "Unused Tools (1" in pop_txt

    # StatCache + workspace stat snapshot + freshness header formatting.
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    snap = fresh.snapshot_workspace_stats(tmp_path)
    assert "app.py" in snap
    cache = fresh.StatCache()
    assert cache.matches("demo", "main", snap) is False
    cache.update("demo", "main", snap)
    assert cache.matches("demo", "main", snap) is True
    cache.clear()
    assert cache.matches("demo", "main", snap) is False

    assert fresh._resolve_existing_dir(tmp_path) == tmp_path.resolve()
    assert fresh._resolve_existing_dir(tmp_path / "missing") is None

    fr_clean = cg.FreshnessResult(workspace="main", synced=False, files_changed=0, sync_ms=3)
    assert fresh.format_freshness_header(fr_clean) == "[cg: main | fresh (3ms)]"
    fr_dirty = cg.FreshnessResult(workspace="feat", synced=True, files_changed=2, sync_ms=42)
    assert fresh.format_freshness_header(fr_dirty) == "[cg: feat | synced 2 file(s) in 42ms]"
