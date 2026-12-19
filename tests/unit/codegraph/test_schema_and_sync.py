import subprocess
import sys
from dataclasses import dataclass

import pytest

import pgdorm as pg
import pgdorm.codegraph as cg
import pgdorm.migrate as pgm
import pgdorm.migrate._catalog as pgm_catalog

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileRec:
    file_path: str
    language_id: int = int(cg.LanguageType.PYTHON)
    content_hash: str
    size_bytes: int = 10
    mtime_ns: int = 1
    source_text: str = ""


def test_reserved_schema_rejects_user_models_extensions_and_migrations() -> None:
    with pytest.raises(pg.SchemaLintError, match="'_pgdorm_codegraph' is reserved"):

        class UserGraphTable(pg.Table, schema="_pgdorm_codegraph"):
            user_graph_table_id: pg.Col[int] = pg.pk()

    with pytest.raises(pg.SchemaLintError, match="'_pgdorm_codegraph' is reserved"):

        class UserGraphType(pg.TypeTable, schema="_pgdorm_codegraph"):
            ALPHA = 1

    with pytest.raises(pg.SchemaLintError, match="extension schema '_pgdorm_codegraph'"):
        pg.Extension("pg_trgm", schema="_pgdorm_codegraph")

    with pytest.raises(ValueError, match="'_pgdorm_codegraph' is reserved"):
        pgm_catalog.normalize_managed_schemas(["_pgdorm_codegraph"])

    with pytest.raises(ValueError, match="'_pgdorm_codegraph' is reserved"):
        pgm.MigrationApp(schemas=("_pgdorm_codegraph",), tables=())


def test_codegraph_schema_registry_and_type_tables() -> None:
    assert cg.CODEGRAPH_SCHEMA == "_pgdorm_codegraph"
    assert cg.CODEGRAPH_SCHEMA_VERSION == 1
    assert cg.BASE_WORKSPACE == "main"
    assert len(cg.CODEGRAPH_REGISTRY.tables) == 9
    for tbl in cg.CODEGRAPH_REGISTRY.tables:
        assert tbl.__pg_schema__ == cg.CODEGRAPH_SCHEMA
    assert [m.value for m in cg.LanguageType] == [1, 2, 3]
    assert cg.LanguageType.PYTHON == 1
    assert cg.LanguageType.RUST == 2
    assert cg.LanguageType.MARKDOWN == 3
    assert cg.NodeKindType.PG_TABLE == 11
    assert cg.NodeKindType.DOC_SECTION == 12
    assert cg.EdgeKindType.QUERIES_TABLE == 9
    assert cg.EdgeKindType.DOCUMENTS == 10
    assert cg.ProvenanceType.DOC_LINK == 4


def test_resolve_dsn_explicit_env_and_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(cg.ENV_DSN_VAR, raising=False)
    assert cg.resolve_dsn("  postgresql://u:p@h:5432/db  ") == "postgresql://u:p@h:5432/db"

    monkeypatch.setenv(cg.ENV_DSN_VAR, "postgresql://env@localhost:5432/cg")
    assert cg.resolve_dsn() == "postgresql://env@localhost:5432/cg"

    monkeypatch.delenv(cg.ENV_DSN_VAR, raising=False)
    with pytest.raises(ValueError, match=cg.ENV_DSN_VAR):
        cg.resolve_dsn()

    with pytest.raises(ValueError, match=cg.ENV_DSN_VAR):
        cg.resolve_dsn("   ")


def test_compute_base_diff_tracks_adds_updates_unchanged_and_deletes() -> None:
    existing = {"a.py": "h1", "b.py": "h2", "removed.py": "h3"}
    incoming = [
        _FileRec(file_path="a.py", content_hash="h1"),
        _FileRec(file_path="b.py", content_hash="h2-new"),
        _FileRec(file_path="added.py", content_hash="h4"),
    ]
    diff = cg.compute_base_diff(existing, incoming)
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
    diff = cg.compute_overlay_diff(base_hashes, overlay_rows, incoming)
    assert [f.file_path for f in diff.upsert_files] == ["modified.py", "ws_new.py"]
    assert diff.tombstone_files == ("deleted.py",)
    assert diff.delete_overlay_files == ("reverted.py", "ws_dropped.py")
    # inherited.py + still_mod.py + already_tomb.py
    assert diff.unchanged_count == 3


def test_codegraph_main_placeholder() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pgdorm.codegraph"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "not yet installed" in proc.stderr
