"""Unit tests for telemetry helpers, SymbolMeta, audit/schema formatting, and DOT/SVG viz."""

import importlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

import pgdorm.codegraph as cg

_schema: Any = importlib.import_module("pgdorm.codegraph._schema")
_tel: Any = importlib.import_module("pgdorm.codegraph._sync._telemetry")
_viz: Any = importlib.import_module("pgdorm.codegraph._query._viz")
_fmt: Any = importlib.import_module("pgdorm.codegraph._cli._format")
_fmt_audit: Any = importlib.import_module("pgdorm.codegraph._cli._format_audit")
_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")
_qtypes: Any = importlib.import_module("pgdorm.codegraph._query._types")
_audit: Any = importlib.import_module("pgdorm.codegraph._query._audit")

pytestmark = pytest.mark.unit


def _make_exec_shim(bin_dir: Path, name: str, body: str) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / name
    script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def test_symbol_meta_hydration_and_health_badges() -> None:
    meta = cg.SymbolMeta(sql_type="bigint", is_pk=True, executions=5)
    assert _schema.symbol_meta_from_raw(meta) is meta
    assert _schema.symbol_meta_from_raw("invalid") == cg.SymbolMeta()
    hydrated = _schema.symbol_meta_from_raw(
        {"sql_type": "text", "is_fk": True, "total_branches": 4, "covered_branches": True}
    )
    assert hydrated.sql_type == "text"
    assert hydrated.is_fk is True
    assert hydrated.total_branches == 4
    assert hydrated.covered_branches == 0

    sym = cg.SymbolMatch(
        symbol_key="py:app.fn",
        name="fn",
        qualified_name="app.fn",
        kind="FUNCTION",
        language="PYTHON",
        file_path="app.py",
        start_line=1,
        end_line=5,
        signature="def fn(x)",
        is_exported=True,
        cognitive_complexity=6,
        param_count=1,
        hotspot_score=18,
    )
    shape = cg.SymbolMatch(
        symbol_key="sql:abc",
        name="select:abc",
        qualified_name="sql.select.abc",
        kind="SQL_SHAPE",
        language="PYTHON",
        file_path="__telemetry__/sql_cov",
        start_line=2,
        end_line=2,
        signature="1/2 branches",
        is_exported=True,
        metadata=cg.SymbolMeta(
            total_branches=2, covered_branches=1, missed_branches=1, executions=3
        ),
    )
    hatch = cg.EscapeHatchRef(target_key="hatch:allow_seq_scan", detail="small table", line=3)
    badges = _qtypes.format_health_badges(sym, sql_shapes=(shape,), escape_hatches=(hatch,))
    assert "complexity=6" in badges
    assert "params=1" in badges
    assert "hotspot=18" in badges
    assert "sql_shapes=1" in badges
    assert "escape_hatches=1" in badges

    det = cg.NodeDetail(
        symbol=sym,
        snippet="   1| def fn(x): return x",
        members=(),
        callers=(),
        callees=(),
        is_container=False,
        sql_shapes=(shape,),
        escape_hatches=(hatch,),
    )
    block = _qtypes.format_explore_block(det)
    assert "health: complexity=6" in block
    node_md = _fmt.format_node_detail(det, symbol="fn", repo_key="demo")
    assert "## SQL Shapes (1)" in node_md
    assert "## Escape Hatches (1)" in node_md
    assert "small table" in node_md


def test_vcs_churn_parsing_and_hermetic_shims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _tel.detect_vcs_churn_command(tmp_path)[0] == "git"
    (tmp_path / ".jj").mkdir()
    assert _tel.detect_vcs_churn_command(tmp_path)[0] == "jj"

    jj_out = (
        "commit abc\nM python/app/a.py\nA python/app/b.py\n"
        "R python/{old => new}/c.py\nD python/app/a.py\n   "
    )
    assert _tel.parse_churn_output(jj_out, is_jj=True) == {
        "python/app/a.py": 2,
        "python/app/b.py": 1,
        "python/new/c.py": 1,
    }
    git_out = "./python/app/a.py\n\npython/app/a.py\npython/app/b.py\n"
    assert _tel.parse_churn_output(git_out, is_jj=False) == {
        "python/app/a.py": 2,
        "python/app/b.py": 1,
    }

    # Hermetic shim for `jj` in tmp_path/bin.
    bin_dir = tmp_path / "bin"
    _make_exec_shim(bin_dir, "jj", 'print("M python/app/mod.py")')
    monkeypatch.setenv("PATH", str(bin_dir))
    assert _tel.collect_vcs_churn(tmp_path) == {"python/app/mod.py": 1}

    # Non-zero exit returns empty dict cleanly.
    _make_exec_shim(bin_dir, "jj", "import sys; sys.exit(1)")
    assert _tel.collect_vcs_churn(tmp_path) == {}

    # Missing binary (OSError) returns empty dict cleanly.
    monkeypatch.setenv("PATH", str(tmp_path / "empty_bin"))
    assert _tel.collect_vcs_churn(tmp_path) == {}


def test_sql_coverage_payload_helpers(tmp_path: Path) -> None:
    payload = {"queries": []}
    assert _tel.load_sql_coverage_payload(payload) is payload

    p = tmp_path / "cov.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    assert _tel.load_sql_coverage_payload(p) == payload

    p.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(TypeError, match="Expected JSON object"):
        _tel.load_sql_coverage_payload(p)

    p.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="Failed to load SQL coverage JSON"):
        _tel.load_sql_coverage_payload(p)

    assert _tel._extract_branch_counts({"branches": [1, 2], "hit_mask_hex": "1"}) == (2, 1, 1)
    assert _tel._extract_branch_counts({"branches": [1, 2], "hit_mask_hex": "zz"}) == (2, 0, 2)
    assert _tel._extract_branch_counts({"branches": [1]}) == (1, 0, 1)
    assert _tel._extract_callsites({"callsites": "bad"}, "") == []
    assert _tel.parse_churn_output("M ./\nM python/app/a.py\n", is_jj=True) == {
        "python/app/a.py": 1
    }
    assert _tel._extract_callsites(
        {"callsites": ["bad", {"file": "", "line": 2}, {"file": "/repo/a.py", "line": 4}]}, "/repo"
    ) == [("a.py", 4)]
    assert _tel._find_enclosing_symbol([(1, 20, "outer"), (5, 10, "inner")], 7) == "inner"
    assert _tel._find_enclosing_symbol([(1, 5, "a")], 99) is None


def test_graphviz_dot_and_hermetic_svg_shims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nodes = (
        _viz.DotNode(node_id="a", label='Guest\n"pk"', kind="PG_TABLE"),
        _viz.DotNode(node_id="b", label="fn", kind="ENTRYPOINT"),
    )
    edges = (
        _viz.DotEdge(source_id="b", target_id="a", label="READS_TABLE"),
        _viz.DotEdge(source_id="b", target_id="a", label="READS_TABLE"),
    )
    dot = _viz.render_dot_graph("demo", nodes, edges)
    assert 'digraph "demo"' in dot
    assert dot.count("READS_TABLE") == 1

    # Hermetic shims for `tred` and `dot`.
    bin_dir = tmp_path / "bin"
    _make_exec_shim(bin_dir, "tred", "import sys; sys.stdout.write(sys.stdin.read())")
    _make_exec_shim(bin_dir, "dot", 'print("<svg>ok</svg>")')
    monkeypatch.setenv("PATH", str(bin_dir))
    assert "<svg>ok</svg>" in _viz.render_svg_from_dot(dot)

    # Non-zero exit raises ValueError.
    _make_exec_shim(bin_dir, "dot", 'import sys; sys.stderr.write("bad dot"); sys.exit(1)')
    with pytest.raises(ValueError, match="bad dot"):
        _viz.render_svg_from_dot(dot)

    # Missing binary raises clean ValueError.
    monkeypatch.setenv("PATH", str(tmp_path / "no_graphviz"))
    with pytest.raises(ValueError, match="not available"):
        _viz.render_svg_from_dot(dot)


def test_schema_audit_telemetry_formatters_and_cli_parsing() -> None:
    t_str = _fmt_audit.format_telemetry_stats(
        cg.TelemetryStats(sql_shapes_upserted=2, sql_edges_written=3, hotspots_updated=4),
        repo_key="demo",
        workspace="main",
    )
    assert "sql_shapes=2 sql_edges=3 hotspots=4" in t_str

    unindexed_schema = cg.SchemaInspectResult(
        repo_key="demo", workspace="main", indexed=False, tables=()
    )
    assert "not indexed yet" in _fmt_audit.format_schema_inspect(unindexed_schema, surface="cli")
    assert "Sync the repository" in _fmt_audit.format_schema_inspect(
        unindexed_schema, surface="mcp"
    )

    empty_schema = cg.SchemaInspectResult(
        repo_key="demo", workspace="main", indexed=True, tables=()
    )
    assert "matching 'Ghost'" in _fmt_audit.format_schema_inspect(empty_schema, target="Ghost")

    def _tbl_info(idx: int) -> Any:
        t = cg.SymbolMatch(
            symbol_key=f"py:m.T{idx}",
            name=f"T{idx}",
            qualified_name=f"m.T{idx}",
            kind="PG_TABLE",
            language="PYTHON",
            file_path="m.py",
            start_line=idx + 1,
            end_line=idx + 5,
            signature=f"class T{idx}(Table)",
            is_exported=True,
            metadata=cg.SymbolMeta(
                schema_name="dorm",
                is_read_only=idx == 0,
                comment="Primary room records." if idx == 0 else "",
            ),
        )
        col = cg.SymbolMatch(
            symbol_key=f"py:m.T{idx}.id",
            name="id",
            qualified_name=f"m.T{idx}.id",
            kind="PG_COLUMN",
            language="PYTHON",
            file_path="m.py",
            start_line=idx + 2,
            end_line=idx + 2,
            signature="id: Col[int]",
            is_exported=True,
            metadata=cg.SymbolMeta(
                sql_type="bigint",
                is_pk=True,
                comment="Surrogate key." if idx == 0 else "",
            ),
        )
        con = cg.SymbolMatch(
            symbol_key=f"py:m.T{idx}.uq",
            name="uq",
            qualified_name=f"m.T{idx}.uq",
            kind="PG_CONSTRAINT",
            language="PYTHON",
            file_path="m.py",
            start_line=idx + 3,
            end_line=idx + 3,
            signature="Unique(cls.id)",
            is_exported=True,
            metadata=cg.SymbolMeta(constraint_kind="unique"),
        )
        return cg.TableSchemaInfo(
            table=t,
            columns=(col,),
            constraints=(con,),
            outgoing_fks=(
                cg.ForeignKeyInfo(
                    column_name="ref_id",
                    source_table=f"T{idx}",
                    target_table="Other",
                    detail="CASCADE",
                ),
            ),
            incoming_fks=(
                cg.ForeignKeyInfo(
                    column_name="t_id", source_table="Child", target_table=f"T{idx}", detail=""
                ),
            ),
            readers=(t,),
            writers=(t,),
            escape_hatches=(cg.EscapeHatchRef(target_key="hatch:read_only", detail="ro", line=1),),
        )

    big_schema = cg.SchemaInspectResult(
        repo_key="demo",
        workspace="main",
        indexed=True,
        tables=tuple(_tbl_info(i) for i in range(22)),
    )
    rendered_schema = _fmt_audit.format_schema_inspect(big_schema)
    assert "[read_only]" in rendered_schema
    assert "comment: Primary room records." in rendered_schema
    assert "- id (bigint) [PK] — Surrogate key." in rendered_schema
    assert "fks_out: ref_id->Other (CASCADE)" in rendered_schema
    assert "fks_in: Child.t_id" in rendered_schema
    assert "(+2 more tables)" in rendered_schema

    unindexed_audit = cg.AuditReport(
        repo_key="demo",
        workspace="main",
        indexed=False,
        untransacted_writes=(),
        escape_hatches=(),
        unreferenced_columns=(),
        uncovered_sql_shapes=(),
        top_hotspots=(),
    )
    assert "not indexed yet" in _fmt_audit.format_audit_report(unindexed_audit, surface="cli")
    assert "Sync the repository" in _fmt_audit.format_audit_report(unindexed_audit, surface="mcp")

    hot_sym = cg.SymbolMatch(
        symbol_key="py:app.hot",
        name="hot",
        qualified_name="app.hot",
        kind="FUNCTION",
        language="PYTHON",
        file_path="app.py",
        start_line=1,
        end_line=10,
        signature="",
        is_exported=True,
        cognitive_complexity=12,
        hotspot_score=60,
    )
    many_hatches = tuple(
        cg.EscapeHatchFinding(
            source_name=f"app.f{i}",
            file_path="app.py",
            line=i + 1,
            hatch_target="hatch:allow_seq_scan",
            reason="ok",
        )
        for i in range(22)
    )
    full_audit = cg.AuditReport(
        repo_key="demo",
        workspace="main",
        indexed=True,
        untransacted_writes=(
            cg.UntransactedWriteFinding(source=hot_sym, target_table="app.Guest", line=5),
        ),
        escape_hatches=many_hatches,
        unreferenced_columns=(hot_sym,),
        uncovered_sql_shapes=(hot_sym,),
        top_hotspots=(hot_sym,),
    )
    audit_text = _fmt_audit.format_audit_report(full_audit)
    assert "Untransacted Table Writes (1)" in audit_text
    assert "(+2 more)" in audit_text
    assert "Top Complexity & Churn Hotspots (1)" in audit_text

    empty_col_tbl = cg.TableSchemaInfo(
        table=_tbl_info(0).table,
        columns=(),
        constraints=(),
        outgoing_fks=(),
        incoming_fks=(),
        readers=(),
        writers=(),
        escape_hatches=(),
    )
    assert "columns" not in _fmt_audit.format_schema_inspect(
        cg.SchemaInspectResult(
            repo_key="demo", workspace="main", indexed=True, tables=(empty_col_tbl,)
        )
    )
    clean_audit = cg.AuditReport(
        repo_key="demo",
        workspace="main",
        indexed=True,
        untransacted_writes=(),
        escape_hatches=(),
        unreferenced_columns=(),
        uncovered_sql_shapes=(),
        top_hotspots=(),
    )
    assert "untransacted_writes=0" in _fmt_audit.format_audit_report(clean_audit)

    # CLI parser smoke for new commands & flags.
    p_sync = _cli._parse_cli_args(["sync", "--with-metrics", "--sql-cov", "cov.json"])
    assert p_sync.name == "sync"
    assert p_sync.with_metrics is True
    assert p_sync.sql_cov == Path("cov.json")
    p_tel = _cli._parse_cli_args(["ingest-telemetry", "--sql-cov", "cov.json"])
    assert p_tel.name == "ingest-telemetry"
    assert p_tel.sql_cov == Path("cov.json")
    p_sch = _cli._parse_cli_args(["schema", "Guest"])
    assert p_sch.name == "schema"
    assert p_sch.target == "Guest"
    p_aud = _cli._parse_cli_args(["audit"])
    assert p_aud.name == "audit"
    p_viz = _cli._parse_cli_args(
        ["viz", "--mode", "schema", "--target", "Guest", "--format", "dot"]
    )
    assert p_viz.name == "viz"
    assert p_viz.viz_mode == "schema"
    assert p_viz.viz_format == "dot"
    assert os.fspath(p_sync.sql_cov) == "cov.json"

    # Snake-case table filter matches PascalCase table name in schema inspection.
    _audit_mod = importlib.import_module("pgdorm.codegraph._query._audit")
    sym_tbl = cg.SymbolMatch(
        symbol_key="py:app.models.KvCache",
        name="KvCache",
        qualified_name="app.models.KvCache",
        kind="PG_TABLE",
        language="PYTHON",
        file_path="app/models.py",
        start_line=1,
        end_line=10,
        signature="class KvCache(Table)",
        is_exported=True,
    )
    assert _audit_mod._matches_table_filter(sym_tbl, "kv_cache") is True
    assert _audit_mod._matches_table_filter(sym_tbl, "KvCache") is True
    assert _audit_mod._matches_table_filter(sym_tbl, "other_table") is False


def test_audit_guardrails_multiwrite_duplicate_tables_and_migrations() -> None:
    checks: Any = importlib.import_module("pgdorm.codegraph._query._audit_checks")

    def _mk_sym(
        key: str,
        name: str,
        *,
        kind: str,
        file_path: str,
        line: int = 1,
        schema_name: str = "",
    ) -> Any:
        return cg.SymbolMatch(
            symbol_key=key,
            name=name,
            qualified_name=key.removeprefix("py:"),
            kind=kind,
            language="PYTHON",
            file_path=file_path,
            start_line=line,
            end_line=line + 3,
            signature="",
            is_exported=True,
            metadata=cg.SymbolMeta(schema_name=schema_name),
        )

    def _mk_edge(
        file_path: str, src: str, tgt: str, kind: str, *, line: int = 1, detail: str = ""
    ) -> Any:
        return checks.EdgeView(
            file_path=file_path,
            source_key=src,
            target_key=tgt,
            edge_kind=kind,
            line=line,
            confidence=100,
            detail=detail,
        )

    assert _qtypes.is_migration_path("migrations/0001_init.py") is True
    assert _qtypes.is_migration_path("app/migrations/m0002.py") is True
    assert _qtypes.is_migration_path("app/migrations.py") is False
    assert _qtypes.is_migration_path("tests/integration/migrations/schema.py") is False
    assert _qtypes.is_migration_path("tests/migrations/helper.py") is False

    node_map = {
        "py:app.models.Dag": _mk_sym(
            "py:app.models.Dag",
            "Dag",
            kind="PG_TABLE",
            file_path="app/models.py",
            schema_name="ops",
        ),
        "py:app.models_v1.Dag": _mk_sym(
            "py:app.models_v1.Dag",
            "Dag",
            kind="PG_TABLE",
            file_path="app/models_v1.py",
            schema_name="ops",
        ),
        "py:app.other.UniqueTbl": _mk_sym(
            "py:app.other.UniqueTbl",
            "UniqueTbl",
            kind="PG_TABLE",
            file_path="app/other.py",
            schema_name="other",
        ),
        "py:app.stage.TempRow": _mk_sym(
            "py:app.stage.TempRow",
            "TempRow",
            kind="PG_TABLE",
            file_path="app/stage.py",
            schema_name="pg_temp",
        ),
        "py:app.cat_a.PgClass": _mk_sym(
            "py:app.cat_a.PgClass",
            "PgClass",
            kind="PG_TABLE",
            file_path="app/cat_a.py",
            schema_name="pg_catalog",
        ),
        "py:app.cat_b.PgClass": _mk_sym(
            "py:app.cat_b.PgClass",
            "PgClass",
            kind="PG_TABLE",
            file_path="app/cat_b.py",
            schema_name="pg_catalog",
        ),
        "py:app.info_a.Tables": _mk_sym(
            "py:app.info_a.Tables",
            "Tables",
            kind="PG_TABLE",
            file_path="app/info_a.py",
            schema_name="information_schema",
        ),
        "py:app.info_b.Tables": _mk_sym(
            "py:app.info_b.Tables",
            "Tables",
            kind="PG_TABLE",
            file_path="app/info_b.py",
            schema_name="information_schema",
        ),
        "py:tests.test_support.fixtures.Dag": _mk_sym(
            "py:tests.test_support.fixtures.Dag",
            "Dag",
            kind="PG_TABLE",
            file_path="tests/test_support/fixtures.py",
            schema_name="ops",
        ),
        "py:tests.unit.test_x.Dag": _mk_sym(
            "py:tests.unit.test_x.Dag",
            "Dag",
            kind="PG_TABLE",
            file_path="tests/unit/test_x.py",
            schema_name="ops",
        ),
        "py:app.svc.single_write": _mk_sym(
            "py:app.svc.single_write", "single_write", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.multi_write": _mk_sym(
            "py:app.svc.multi_write", "multi_write", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.mixed_tx": _mk_sym(
            "py:app.svc.mixed_tx", "mixed_tx", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.pipe_write": _mk_sym(
            "py:app.svc.pipe_write", "pipe_write", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.tx_write": _mk_sym(
            "py:app.svc.tx_write", "tx_write", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.single_cte": _mk_sym(
            "py:app.svc.single_cte", "single_cte", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.two_ctes": _mk_sym(
            "py:app.svc.two_ctes", "two_ctes", kind="FUNCTION", file_path="app/svc.py"
        ),
        "py:app.svc.sync_builder": _mk_sym(
            "py:app.svc.sync_builder", "sync_builder", kind="FUNCTION", file_path="app/svc.py"
        ),
        "sql:abc": _mk_sym("sql:abc", "ins", kind="SQL_SHAPE", file_path="__telemetry__/sql_cov"),
    }
    edges = [
        # Single atomic write -> must NOT be flagged.
        _mk_edge(
            "app/svc.py", "py:app.svc.single_write", "py:app.models.Dag", "WRITES_TABLE", line=5
        ),
        # Multi-write (2 writes to same table + 1 to another) -> MUST be flagged.
        _mk_edge(
            "app/svc.py", "py:app.svc.multi_write", "py:app.models.Dag", "WRITES_TABLE", line=10
        ),
        _mk_edge(
            "app/svc.py", "py:app.svc.multi_write", "py:app.models.Dag", "WRITES_TABLE", line=11
        ),
        _mk_edge(
            "app/svc.py", "py:app.svc.multi_write", "py:ext.ExternalTbl", "WRITES_TABLE", line=12
        ),
        # Pipeline & transaction writes -> must NOT be flagged.
        _mk_edge(
            "app/svc.py",
            "py:app.svc.pipe_write",
            "ctx:pipeline",
            "WITHIN_CONTEXT",
            detail="pipeline",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.pipe_write",
            "py:app.models.Dag",
            "WRITES_TABLE",
            detail="pipeline",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.tx_write",
            "ctx:transaction",
            "WITHIN_CONTEXT",
            detail="transaction",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.tx_write",
            "py:app.models.Dag",
            "WRITES_TABLE",
            detail="transaction",
        ),
        # Mixed function: 1 transacted write + 2 untransacted writes -> MUST flag untransacted ones.
        _mk_edge(
            "app/svc.py",
            "py:app.svc.mixed_tx",
            "ctx:transaction",
            "WITHIN_CONTEXT",
            detail="transaction",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.mixed_tx",
            "py:app.other.UniqueTbl",
            "WRITES_TABLE",
            line=18,
            detail="transaction",
        ),
        _mk_edge("app/svc.py", "py:app.svc.mixed_tx", "py:app.models.Dag", "WRITES_TABLE", line=20),
        _mk_edge(
            "app/svc.py", "py:app.svc.mixed_tx", "py:ext.ExternalTbl", "WRITES_TABLE", line=21
        ),
        # Single atomic writable CTE (2 tables, same cte:30 unit) -> must NOT be flagged.
        _mk_edge(
            "app/svc.py",
            "py:app.svc.single_cte",
            "py:app.models.Dag",
            "WRITES_TABLE",
            line=30,
            detail="cte:30",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.single_cte",
            "py:ext.ExternalTbl",
            "WRITES_TABLE",
            line=32,
            detail="cte:30",
        ),
        # Two separate writable CTEs (cte:40 + cte:50) -> MUST be flagged.
        _mk_edge(
            "app/svc.py",
            "py:app.svc.two_ctes",
            "py:app.models.Dag",
            "WRITES_TABLE",
            line=40,
            detail="cte:40",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.two_ctes",
            "py:ext.ExternalTbl",
            "WRITES_TABLE",
            line=50,
            detail="cte:50",
        ),
        # Pure sync AST builder -> must NOT be flagged.
        _mk_edge(
            "app/svc.py",
            "py:app.svc.sync_builder",
            "py:app.models.Dag",
            "WRITES_TABLE",
            line=60,
            detail="builder",
        ),
        _mk_edge(
            "app/svc.py",
            "py:app.svc.sync_builder",
            "py:ext.ExternalTbl",
            "WRITES_TABLE",
            line=61,
            detail="builder",
        ),
        # SQL_SHAPE write -> ignored.
        _mk_edge("__telemetry__/sql_cov", "sql:abc", "py:app.models.Dag", "WRITES_TABLE"),
        # Registry registration.
        _mk_edge("app/models.py", "py:app.models.Dag", "py:app.models.REGISTRY", "REGISTERS_IN"),
        # Migration importing live table (twice -> deduped), live registry, runtime snapshot call,
        # and a harmless constant / CONTAINS edge (ignored).
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:app.models.Dag",
            "IMPORTS",
            line=4,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "py:app.migrations.0002_bad.backfill",
            "py:app.models.Dag",
            "READS_TABLE",
            line=20,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:app.models.REGISTRY",
            "IMPORTS",
            line=5,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:pgdorm.migrate.diff_snapshots",
            "CALLS",
            line=12,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:pgdorm.migrate.snapshot_from_tables",
            "CALLS",
            line=15,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:app.models.SCHEMA",
            "IMPORTS",
            line=2,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:pgdorm.migrate.Migration",
            "CALLS",
            line=8,
        ),
        _mk_edge(
            "app/migrations/0002_bad.py",
            "file:app/migrations/0002_bad.py",
            "py:app.migrations.0002_bad.backfill",
            "CONTAINS",
            line=10,
        ),
    ]

    untx = checks.find_untransacted_writes(node_map, edges)
    assert [(u.source.name, u.target_table, u.line) for u in untx] == [
        ("multi_write", "app.models.Dag", 10),
        ("multi_write", "py:ext.ExternalTbl", 12),
        ("mixed_tx", "app.models.Dag", 20),
        ("mixed_tx", "py:ext.ExternalTbl", 21),
        ("two_ctes", "app.models.Dag", 40),
        ("two_ctes", "py:ext.ExternalTbl", 50),
    ]

    dups = checks.find_duplicate_tables(node_map)
    assert len(dups) == 1
    assert dups[0].schema_name == "ops"
    assert dups[0].table_name == "dag"
    assert [s.file_path for s in dups[0].symbols] == ["app/models.py", "app/models_v1.py"]

    migs = checks.find_live_models_in_migrations(node_map, edges)
    assert [(m.kind, m.target, m.line) for m in migs] == [
        ("live_model_import", "app.models.Dag", 4),
        ("live_registry_import", "app.models.REGISTRY", 5),
        ("runtime_snapshot_call", "diff_snapshots", 12),
        ("runtime_snapshot_call", "snapshot_from_tables", 15),
    ]

    report = cg.AuditReport(
        repo_key="demo",
        workspace="main",
        indexed=True,
        untransacted_writes=untx,
        escape_hatches=(),
        unreferenced_columns=(),
        uncovered_sql_shapes=(),
        top_hotspots=(),
        duplicate_tables=dups,
        live_models_in_migrations=migs,
    )
    rendered = _fmt_audit.format_audit_report(report)
    assert "duplicate_tables=1 live_models_in_migrations=4" in rendered
    assert "## Duplicate PG Tables (1)" in rendered
    assert "ops.dag:" in rendered
    assert "## Live Models in Migrations (4)" in rendered
    assert "runtime_snapshot_call" in rendered
