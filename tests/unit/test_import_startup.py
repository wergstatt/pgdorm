"""Subprocess guard verifying cold `import pgdorm` skips heavy optional subsystems."""

import importlib
import json
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

import pytest


def test_cold_import_pgdorm_skips_heavy_subsystems() -> None:
    """Importing `pgdorm` in a fresh interpreter must not eagerly load optional subsystems."""
    code = (
        "import json, sys, pgdorm\n"
        "forbidden = (\n"
        "    'urllib.request',\n"
        "    'http.client',\n"
        "    'xml.sax.saxutils',\n"
        "    'pydantic',\n"
        "    'pydantic_core',\n"
        "    'psycopg',\n"
        "    'typer',\n"
        "    'rich',\n"
        "    'pgdorm.runtime._sql_cov',\n"
        "    'pgdorm.runtime._exec._probe_wire',\n"
        "    'pgdorm.runtime._exec._probe_pipeline',\n"
        "    'pgdorm.runtime._exec._probe_schema',\n"
        "    'pgdorm.runtime._pool._doctor',\n"
        "    'pgdorm.model._schema._erd',\n"
        "    'pgdorm.query._compile._coverage_extract',\n"
        ")\n"
        "loaded = [m for m in forbidden if m in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True)
    loaded = json.loads(out.strip())
    assert loaded == [], f"Unexpected modules eagerly loaded by `import pgdorm`: {loaded}"


def test_lazy_public_exports_resolve_cleanly() -> None:
    """Deferred exports (`doctor`, `to_svg_erd`, `pgdorm.runtime.SqlCoverageRecorder`) resolve."""
    import pgdorm as pgd
    import pgdorm.runtime as pgdr

    assert callable(pgd.doctor)
    assert callable(pgd.to_svg_erd)
    assert pgdr.SqlCoverageRecorder is not None
    assert callable(pgdr.inspect_coverage)


def test_optional_pydantic_absent_and_fastpath_edge_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise lazy pydantic/pydantic_core guards and compile/runtime helper edge branches."""
    import pgdorm as pgd

    ast_mod = importlib.import_module("pgdorm.model._expr._ast")
    pg_val_mod = importlib.import_module("pgdorm.model._expr._pg_values")
    jsonb_mod = importlib.import_module("pgdorm.model._fields._jsonb")
    dto_mod: Any = importlib.import_module("pgdorm.model._schema._dto")
    bind_mod = importlib.import_module("pgdorm.query._compile._bind")
    hydrate_mod = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    listen_mod = importlib.import_module("pgdorm.runtime._primitives._listen")
    pipe_mod = importlib.import_module("pgdorm.runtime._primitives._pipe_handle")
    exp_mod = importlib.import_module("pgdorm.runtime._sql_cov._export_formats")

    # ExprNode.map_children cache-miss path
    lit_node = pgd.lit(7)._node
    ast_mod._MAP_CACHE.pop(type(lit_node), None)
    assert lit_node.map_children(lambda n: n) == lit_node

    # Bind fast-path None passthrough
    assert bind_mod.coerce_bind_fast(None, "int4") is None

    # PipeHandle._resolve non-list sequence path
    handle = pipe_mod.PipeHandle()
    handle._resolve((1, 2), 2)
    assert handle.all() == [1, 2]

    # XML attribute quoting with embedded quotes
    assert exp_mod._quote_xml_attr('a"b') == "'a\"b'"
    assert exp_mod._quote_xml_attr("a\"b'c") == '"a&quot;b\'c"'

    @dataclass
    class _PlainPayload:
        x: int

    monkeypatch.delitem(sys.modules, "pydantic", raising=False)
    monkeypatch.delitem(sys.modules, "pydantic_core", raising=False)

    with pytest.raises(TypeError, match="not JSON serializable"):
        pg_val_mod._json_default(object())
    assert jsonb_mod._is_valid_jsonb_arm(_PlainPayload) is True
    assert dto_mod._is_unset_value("present") is False
    assert hydrate_mod._structured_to_json(_PlainPayload(1)) == {"x": 1}
    with pytest.raises(TypeError, match="NOTIFY payload must be"):
        listen_mod.encode_notify_payload(object())


async def test_describe_enrichment_without_type_oids_and_uncached_rf() -> None:
    """Exercise describe enrichment with empty type_oids and uncached row-factory fallback."""
    desc_mod: Any = importlib.import_module("pgdorm.runtime._exec._describe_runner")
    raw_mod = importlib.import_module("pgdorm.runtime._primitives._describe")
    wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")
    conn_mod = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    from tests.test_support.wire_stubs import HS_18, StubPrepMgr, StubRawConn

    class _FakeConn:
        async def execute_batch(self, stmts: list[object]) -> list[object]:
            assert len(stmts) == 1
            return [
                wt_mod.WireStmtResult(
                    rows=[(123, 1, True)],
                    columns=(),
                    rows_affected=1,
                    command_tag="SELECT 1",
                    prepared_hit=False,
                    sql="",
                    op_tag=None,
                )
            ]

    notnull, types = await desc_mod._fetch_describe_enrichment(
        _FakeConn(),
        [raw_mod.RawDescribeOutcome(params=(), columns=(("x", 0, 123, 1, -1),), error=None)],
    )
    assert notnull == {(123, 1): True}
    assert types == {}

    bare = conn_mod.PgConnection(
        StubRawConn(closed=False, pgconn=None), HS_18, prep_mgr=StubPrepMgr()
    )
    rf = bare._get_row_factory(lambda _cols: lambda row: row, (), (b"SELECT 1", ()))
    assert callable(rf)
