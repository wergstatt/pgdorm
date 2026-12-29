"""Unit tests for extension type registry, SQL compilation metadata, and adapter sync."""

import importlib
from dataclasses import dataclass
from typing import Any, cast

import psycopg
import pytest
from psycopg.adapt import AdaptersMap
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.types import CustomType
from tests.test_support.dorm import Dormitory, Region
from tests.test_support.ext_fixtures import (
    CITEXT_CUSTOM_SCHEMA_EXT,
    COSINE_DIST,
    LTREE_CONCAT,
    ByteaColTable,
    ExtSchemaAccount,
    GisLandmark,
    GisZone,
    GisZoneWithLandmarks,
    KnowledgeChunk,
    LtreeItem,
    PathStrDto,
    Vector3,
)

_op_specs = importlib.import_module("pgdorm.model._expr._op_specs")
_compile_core = importlib.import_module("pgdorm.query._compile._compile_core")
_compile_wire = importlib.import_module("pgdorm.runtime._exec._compile_wire")
_ddl_ops = importlib.import_module("pgdorm.runtime._exec._ddl_ops")
oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_ext_mod = importlib.import_module("pgdorm.runtime._primitives._ext_types")
_codecs_mod = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
_wt_mod = importlib.import_module("pgdorm.runtime._primitives._wire_types")

is_string_pg_type = _op_specs.is_string_pg_type
_collect_into_str_indices = _compile_core._collect_into_str_indices
compile_ast_statement = _compile_core.compile_ast_statement
is_stale_plan_error = _compile_wire.is_stale_plan_error
_ext_search_path_wire = _ddl_ops._ext_search_path_wire
ExtensionTypeRegistry = _ext_mod.ExtensionTypeRegistry
PgTypeMeta = _ext_mod.PgTypeMeta
ensure_conn_ext_types = _ext_mod.ensure_conn_ext_types
fetch_extension_types_by_names = _ext_mod.fetch_extension_types_by_names
fetch_extension_types_by_oids = _ext_mod.fetch_extension_types_by_oids
normalize_custom_type_key = _ext_mod.normalize_custom_type_key
refresh_cursor_loaders = _ext_mod.refresh_cursor_loaders
sync_unknown_result_oids = _ext_mod.sync_unknown_result_oids
validate_str_result_cols = _ext_mod.validate_str_result_cols
_format_pg_text_array = _codecs_mod._format_pg_text_array
normalize_params = _codecs_mod.normalize_params
ColumnDesc = _wt_mod.ColumnDesc
PgErrorFields = _wt_mod.PgErrorFields
PgWireError = _wt_mod.PgWireError


@dataclass(frozen=True, kw_only=True, slots=True)
class _NestedRegionDto:
    region_id: int
    name: str
    dormitories: list[Dormitory]


@dataclass(frozen=True, kw_only=True, slots=True)
class _SecretDto:
    secret: str


def test_normalize_custom_type_key_and_markers() -> None:
    assert normalize_custom_type_key("custom:ext.citext[]") == ("ext", "citext")
    assert normalize_custom_type_key("geometry(Point, 4326)[]") == (None, "geometry")
    assert normalize_custom_type_key('"My""Sch"."MyType"') == ('My"Sch', "MyType")
    assert normalize_custom_type_key("ltree") == (None, "ltree")

    ext_custom = pgd.Extension("citext", schema="ext_tools")
    ext_pub = pgd.Extension("citext", schema="public")
    assert CustomType("citext", extension=ext_custom).pg_type == "ext_tools.citext"
    assert CustomType("ext_tools.citext", extension=ext_custom).pg_type == "ext_tools.citext"
    assert CustomType("citext", extension=ext_pub).pg_type == "citext"
    assert CustomType("ltree").pg_type == "ltree"

    with pytest.raises(TypeError, match="Extension"):
        CustomType("citext", extension=cast(Any, "not-an-ext"))

    assert is_string_pg_type("custom:ext_tools.citext")
    assert is_string_pg_type("ext_tools.citext")
    assert not is_string_pg_type("custom:gis.geometry")
    # Schema-qualified ltree/citext expressions pass receiver type validation
    assert ExtSchemaAccount.email.ilike("ada%") is not None
    assert pgd.lit("a.b", pg_type="custom:ext_tools.ltree").ltree_concat("c") is not None

    # TypeDecorator impl qualified by sibling CustomType extension schema
    assert ByteaColTable.scoped.pg_type == "ext_tools.citext"


def test_extension_type_registry_lifecycle_and_adapters() -> None:
    reg = ExtensionTypeRegistry()
    # Invalidate on empty registry is a no-op
    reg.invalidate()
    assert reg.unloaded_keys(["custom:ext.citext[]", "ext.citext", ""]) == [("ext", "citext")]
    assert reg.delimiter_for("ext.citext") == ","
    assert not reg.has_oid(20001)

    # Register empty rows is a no-op
    reg.register_rows([])
    assert not reg.has_oid(20001)

    # Register two schemas for same name (first wins unqualified), plus 0 array_oid & empty delim
    reg.register_rows(
        [
            ("ext", "geometry", 20001, 20002, ":"),
            ("other", "geometry", 20003, 0, ""),
        ]
    )
    assert reg.has_oid(20001)
    assert reg.has_oid(20002)
    assert reg.has_oid(20003)
    assert reg.delimiter_for("ext.geometry[]") == ":"
    assert reg.delimiter_for("geometry") == ":"
    assert reg.delimiter_for("other.geometry") == ","
    assert reg.delimiter_for("missing_schema.geometry") == ":"
    assert reg.unloaded_keys(["ext.geometry", "geometry"]) == []

    # Replacing an existing (schema, name) with new OID evicts old OIDs and updates unqualified
    reg.register_rows([("ext", "geometry", 30001, 30002, ":")])
    assert not reg.has_oid(20001)
    assert not reg.has_oid(20002)
    assert reg.has_oid(30001)
    assert reg.has_oid(30002)

    # Same OID re-registration keeps OID intact
    reg.register_rows([("ext", "geometry", 30001, 30002, ":")])
    assert reg.has_oid(30001)

    # Adapter sync registers TypeInfo and returns incremented version; repeat is fast no-op
    amap = AdaptersMap(psycopg.adapters)
    ver = reg.sync_adapters(amap, 0)
    assert ver > 0
    assert reg.sync_adapters(amap, ver) == ver
    tinfo = amap.types.get(30001)
    assert tinfo is not None
    assert tinfo.delimiter == ":"

    # Meta dataclass fields
    meta = PgTypeMeta(name="ltree", schema="public", oid=1, array_oid=2)
    assert meta.delimiter == ","
    assert meta.base_oid == 0

    # Invalidate clears caches and bumps version
    reg.invalidate()
    assert not reg.has_oid(30001)
    assert reg.delimiter_for("ext.geometry") == ","


def test_domain_base_oid_registration_and_array_loaders() -> None:
    import struct
    from decimal import Decimal
    from uuid import UUID

    from psycopg import pq
    from psycopg.adapt import Transformer

    _loaders_mod = importlib.import_module("pgdorm.runtime._primitives._pg_loaders")

    reg = ExtensionTypeRegistry()
    reg.register_rows(
        [
            ("public", "pos_int_dom", 25001, 25002, ",", oids.OID_INT4),
            ("public", "pos_num_dom", 25003, 25004, ",", oids.OID_NUMERIC),
            ("public", "uuid_dom", 25005, 25006, ",", oids.OID_UUID),
            ("ext", "box_domain", 25007, 25008, ";", oids.OID_BOX),
            ("public", "ext_backed_dom", 25009, 25010, ",", 20050),
        ]
    )
    amap = AdaptersMap(psycopg.adapters)
    _loaders_mod.register_pgdorm_loaders(amap)
    ver = reg.sync_adapters(amap, 0)
    assert ver == 1

    tx = Transformer(amap)
    # Built-in integer, numeric, and uuid domains decode scalar + array elements natively
    assert tx.get_loader(25001, pq.Format.TEXT).load(b"42") == 42
    int_arr = tx.get_loader(25002, pq.Format.TEXT).load(b"{1,2,NULL}")
    assert int_arr == [1, 2, None]
    assert [type(x) for x in int_arr[:2]] == [int, int]

    bin_arr = (
        struct.pack("!iiiii", 1, 0, 25001, 2, 1)
        + struct.pack("!ii", 4, 7)
        + struct.pack("!ii", 4, 9)
    )
    assert tx.get_loader(25002, pq.Format.BINARY).load(bin_arr) == [7, 9]

    assert tx.get_loader(25004, pq.Format.TEXT).load(b"{12.34,56.78}") == [
        Decimal("12.34"),
        Decimal("56.78"),
    ]
    sample_u = UUID("12345678-1234-5678-1234-567812345678")
    assert tx.get_loader(25006, pq.Format.TEXT).load(f"{{{sample_u}}}".encode()) == [sample_u]

    # box_domain preserves ';' delimiter and text element fallback when no text loader is set
    assert tx.get_loader(25008, pq.Format.TEXT).load(b'{"(2,2),(0,0)";"(5,5),(1,1)"}') == [
        "(2,2),(0,0)",
        "(5,5),(1,1)",
    ]
    # Domain over extension OID >= 16384 sets base_oid=0 and falls back to str elements
    assert tx.get_loader(25010, pq.Format.TEXT).load(b"{alpha,beta}") == ["alpha", "beta"]


def test_text_array_formatting_with_custom_delimiter() -> None:
    assert (
        _format_pg_text_array(["(1,1),(0,0)", "(2,2),(0,0)"], delim=";")
        == '{"(1,1),(0,0)";"(2,2),(0,0)"}'
    )
    assert _format_pg_text_array(["a:b", None, ["c", "d"]], delim=":") == '{"a:b":NULL:{"c":"d"}}'

    reg = ExtensionTypeRegistry()
    reg.register_rows([("ext", "geometry", 20001, 20002, ":")])
    norm = normalize_params(
        (["POINT(0 0)", "POINT(1 1)"],),
        (0,),
        param_types=("custom:ext.geometry[]",),
        ext_types=reg,
    )
    assert norm == ('{"POINT(0 0)":"POINT(1 1)"}',)


def test_validate_str_result_cols_all_branches() -> None:
    cols = (
        ColumnDesc(name="txt", type_oid=oids.OID_TEXT, format_code=1),
        ColumnDesc(name="ext_txt", type_oid=20001, format_code=0),
        ColumnDesc(name="ext_bin", type_oid=20001, format_code=1),
        ColumnDesc(name="raw_bin", type_oid=oids.OID_BYTEA, format_code=1),
        ColumnDesc(name="zero_oid", type_oid=0, format_code=1),
    )
    # Safe columns + out-of-range index pass
    validate_str_result_cols(cols, (0, 1, 4, 99))
    with pytest.raises(TypeError, match="ext_bin"):
        validate_str_result_cols(cols, (2,))
    with pytest.raises(TypeError, match="raw_bin"):
        validate_str_result_cols(cols, (3,))


async def test_ext_type_async_helpers_edge_paths() -> None:
    reg = ExtensionTypeRegistry()
    amap = AdaptersMap(psycopg.adapters)

    # None registry short-circuits without touching raw_conn
    assert await ensure_conn_ext_types(None, amap, None, ["ltree"], 0) == 0
    assert await sync_unknown_result_oids(None, amap, None, (), None, 0) == 0
    assert await sync_unknown_result_oids(None, amap, reg, (), None, 0, can_query=False) == 0

    # Empty keys / OIDs short-circuit without querying
    await fetch_extension_types_by_names(None, reg, [])
    await fetch_extension_types_by_oids(None, reg, [])

    # can_query=False skips pg_type lookup and still syncs adapters
    assert await ensure_conn_ext_types(None, amap, reg, ["ltree"], 0, can_query=False) == 0

    # No unknown OIDs (built-in or binary or already cached) short-circuits
    reg.register_rows([("public", "ltree", 20010, 20011, ",")])
    cols = (
        ColumnDesc(name="a", type_oid=oids.OID_TEXT, format_code=0),
        ColumnDesc(name="b", type_oid=20010, format_code=0),
        ColumnDesc(name="c", type_oid=20099, format_code=1),
    )
    assert await sync_unknown_result_oids(None, amap, reg, cols, None, 1, can_query=True) == 1

    # refresh_cursor_loaders with pgresult=None is a safe no-op
    class _EmptyAsyncCursor(psycopg.AsyncCursor[object]):
        def __init__(self) -> None:
            self.pgresult = None

    empty_cur = _EmptyAsyncCursor()
    assert empty_cur.pgresult is None
    refresh_cursor_loaders(empty_cur, amap)


def test_compile_result_meta_branches_and_ddl_helpers() -> None:
    # 1. Bytea TypeDecorator column excluded from str_result_cols (direct & FlatIntoTarget)
    q_bytea = compile_ast_statement(pgd.select(ByteaColTable))
    assert 1 not in q_bytea.str_result_cols
    assert 2 in q_bytea.str_result_cols

    q_bytea_dto = compile_ast_statement(
        pgd.select(ByteaColTable).columns(ByteaColTable.secret).into(_SecretDto)
    )
    assert q_bytea_dto.str_result_cols == ()

    # 2. FlatIntoTarget / BaseModel / NestedIntoTarget str_result_cols collection
    class _RegionFlat(BaseModel):
        region_id: int
        name: str

    q_flat = compile_ast_statement(
        pgd.select(Region).columns(Region.region_id, Region.name).into(_RegionFlat)
    )
    assert q_flat.str_result_cols == (1,)

    q_nested = compile_ast_statement(
        pgd.select(Region)
        .include(pgd.include(Dormitory, alias="dormitories"))
        .into(_NestedRegionDto)
    )
    assert 1 in q_nested.str_result_cols

    # Non-row-model or Table target passed to _collect_into_str_indices is safely ignored
    out_none: list[int] = []
    _collect_into_str_indices(Region, [], out_none)
    _collect_into_str_indices(int, [], out_none)
    assert out_none == []

    # 3. SetOp merging: both binary, one text + one binary, and Returning with table + expr
    q_set_bin = compile_ast_statement(
        pgd.select(Region).columns(Region.code).union_all(pgd.select(Region).columns(Region.name))
    )
    assert q_set_bin.result_formats == []
    assert q_set_bin.str_result_cols == (0,)

    q_set_mix = compile_ast_statement(
        pgd.select(LtreeItem)
        .columns(LtreeItem.path)
        .union_all(pgd.select(Region).columns(Region.code))
    )
    assert q_set_mix.result_formats == [0]

    q_set_diff_w = compile_ast_statement(
        pgd.select(LtreeItem)
        .columns(LtreeItem.ltree_item_id, LtreeItem.path)
        .union_all(pgd.select(Region).columns(Region.region_id, Region.code))
    )
    assert q_set_diff_w.result_formats == [1, 0]

    q_ret = compile_ast_statement(
        pgd.insert(LtreeItem)
        .values(LtreeItem(path="a", paths=["a"], tags=["t"]))
        .returning(LtreeItem, LtreeItem.path.op(LTREE_CONCAT, "b").alias("cat"))
    )
    assert 0 in q_ret.result_formats

    # 4. Non-returning DML has empty result meta
    q_del = compile_ast_statement(pgd.delete(Region).where(Region.region_id == 1))
    assert q_del.result_formats == []
    assert q_del.str_result_cols == ()

    # 5. RecursiveCte & Select with source=None + WithQuery unwrapping
    rec = pgd.recursive_cte(
        "r_ltree",
        pgd.select(LtreeItem).columns(LtreeItem.path),
        lambda self_cte: pgd.select(self_cte).columns(self_cte.col("path")),
    )
    q_rec = compile_ast_statement(pgd.with_(rec, query=pgd.select(rec).columns(rec.col("path"))))
    assert q_rec.result_formats == [0]

    # 6. PathStrDto catches untyped expression in str_result_cols
    q_dto = compile_ast_statement(
        pgd.select_expr(pgd.func("text2ltree", "a.b").alias("path")).into(PathStrDto)
    )
    assert q_dto.str_result_cols == (0,)

    # 7. Stale type cache lookup error detection
    assert is_stale_plan_error(
        PgWireError(PgErrorFields(sqlstate="XX000", message="cache lookup failed for type 12345"))
    )
    assert not is_stale_plan_error(
        PgWireError(PgErrorFields(sqlstate="XX000", message="internal error"))
    )

    # 8. Custom-schema extension search_path wire statement
    assert _ext_search_path_wire([pgd.Extension("ltree")]) == []
    assert _ext_search_path_wire([pgd.Extension("citext", schema="public")]) == []
    sp_stmts = _ext_search_path_wire(
        [CITEXT_CUSTOM_SCHEMA_EXT, ExtSchemaAccount.__pg_meta__.extensions[0]]
    )
    assert len(sp_stmts) == 1
    assert sp_stmts[0].params == ('"ext_tools"',)

    # 9. PostGIS include() and pgvector Vector3/HNSW compilation invariants
    q_gis = compile_ast_statement(
        pgd.select(GisZone)
        .include(pgd.include(GisLandmark, alias="landmarks"))
        .into(GisZoneWithLandmarks)
    )
    assert "AS TEXT)" in q_gis.sql
    q_vec = compile_ast_statement(
        pgd.select(KnowledgeChunk).columns(
            KnowledgeChunk.title, KnowledgeChunk.embedding.op(COSINE_DIST, [1.0, 0.0, 0.0])
        )
    )
    assert q_vec.params == ("[1.0,0.0,0.0]",)
    assert Vector3().process_result_value("[1,2.5,3]") == [1.0, 2.5, 3.0]
    with pytest.raises(ValueError, match="3-dimensional"):
        Vector3().process_bind_param([1.0, 2.0])
