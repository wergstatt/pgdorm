"""Targeted branch-coverage unit tests for `pgdorm.model`."""

import importlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from uuid import UUID

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pgd
from pgdorm.enums import (
    DeferMode,
    ExtractField,
    LexemeWeight,
    OnDelete,
    PolicyCmd,
)
from pgdorm.model import (
    Box,
    Create,
    CustomType,
    Exclude,
    Extension,
    ForeignKey,
    Index,
    IndexAccessMethod,
    Interval,
    PartitionBounds,
    PartitionBy,
    Patch,
    PgType,
    Point,
    Range,
    Registry,
    Role,
    SchemaLintError,
    SetNull,
    TemporalUnique,
    TypeDecorator,
    Unique,
)
from tests.test_support.dorm import (
    Booking,
    CardPayment,
    Dormitory,
    Guest,
    Region,
    Room,
    RoomCategory,
    Species,
)

pytestmark = pytest.mark.unit


def _mod(name: str) -> object:
    return importlib.import_module(f"pgdorm.model.{name}")


def test_ddl_sql_and_ddl_lit_emitters_and_walkers() -> None:
    ast_m = _mod("_expr._ast")
    ddl_m = _mod("_expr._ddl_sql")
    lit_m = _mod("_expr._ddl_lit")

    to_ddl = ddl_m.to_ddl_sql
    to_pol = ddl_m.to_policy_sql
    walk = ddl_m._walk_nodes
    pol_subs = ddl_m.policy_subqueries
    col_subs = ddl_m.collect_subquery_nodes

    c_a = ast_m.ColNode(table="t", name="a", pg_type="int8")
    c_b = ast_m.ColNode(table="t", name="b", pg_type="text")
    lit_1 = ast_m.LitNode(value=1, pg_type="int8")
    lit_2 = ast_m.LitNode(value=2, pg_type="int8")
    lit_s = ast_m.LitNode(value="x", pg_type="text")

    # Unary NOT & negated unary inside higher-precedence parent
    not_col = ast_m.UnaryOpNode(op="NOT", operand=c_a)
    assert to_ddl(not_col) == "NOT (a)"
    assert to_ddl(ast_m.BinaryOpNode(op="+", left=not_col, right=lit_1)) == "(NOT (a)) + 1"
    assert to_ddl(ast_m.UnaryOpNode(op="NOT", operand=ast_m.TupleNode(items=(c_a,)))) == "NOT (a)"

    # Like with ESCAPE, Between, IsDistinct, Extract, Case, Tuple, Collate, AtTimeZone, TableRow
    like_esc = ast_m.LikeNode(
        expr=c_b, pattern=lit_s, escape=ast_m.LitNode(value="\\", pg_type="text")
    )
    assert "ESCAPE" in to_ddl(like_esc)
    assert len(walk(like_esc)) == 4
    like_no_esc = ast_m.LikeNode(expr=c_b, pattern=lit_s)
    assert len(walk(like_no_esc)) == 3
    between = ast_m.BetweenNode(expr=c_a, low=lit_1, high=lit_2, negated=True)
    assert "NOT BETWEEN" in to_ddl(between)
    assert len(walk(between)) == 4
    distinct = ast_m.IsDistinctNode(left=c_a, right=lit_1, negated=True)
    assert "IS NOT DISTINCT FROM" in to_ddl(distinct)
    assert len(walk(distinct)) == 3
    extract_n = ast_m.ExtractNode(field=ExtractField.YEAR, expr=c_a)
    assert to_ddl(extract_n) == "extract(YEAR FROM a)"
    assert len(walk(extract_n)) == 2
    case_n = ast_m.CaseNode(
        whens=((ast_m.CompareNode(op="=", left=c_a, right=lit_1), lit_2),), else_expr=lit_1
    )
    assert "CASE WHEN" in to_ddl(case_n)
    assert "ELSE 1 END" in to_ddl(case_n)
    assert len(walk(case_n)) == 6
    case_no_else = ast_m.CaseNode(whens=((c_a, lit_1),), else_expr=None)
    assert len(walk(case_no_else)) == 3
    collate_n = ast_m.CollateNode(expr=c_b, collation='"C"')
    assert to_ddl(collate_n) == 'b COLLATE "C"'
    at_tz_n = ast_m.AtTimeZoneNode(expr=c_a, tz=ast_m.LitNode(value="UTC", pg_type="text"))
    assert to_ddl(at_tz_n) == "a AT TIME ZONE 'UTC'"
    assert len(walk(at_tz_n)) == 3
    assert to_ddl(ast_m.TableRowNode(table="guest")) == "guest"
    assert to_ddl(ast_m.FuncNode(name="CURRENT_USER", args=(), niladic=True)) == "CURRENT_USER"

    # Walk FilterNode, WindowNode, InSubqueryNode, ExistsNode, SubqueryNode
    filt_n = ast_m.FilterNode(agg=ast_m.FuncNode(name="count", args=(c_a,)), predicate=c_a)
    assert len(walk(filt_n)) == 4
    win_n = ast_m.WindowNode(expr=c_a, partition_by=(c_b,))
    assert len(walk(win_n)) == 3

    class _FakeSub:
        def _compile_policy_sql(self) -> tuple[str, tuple[object, ...]]:
            chk = ast_m.PolicySubqueryCheck(schema="public", table="t", is_correlated=True)
            return "SELECT 1", (chk,)

    ex_n = ast_m.ExistsNode(payload=_FakeSub())
    assert to_pol(ex_n) == "EXISTS (SELECT 1)"
    assert len(pol_subs(ex_n)) == 1
    assert col_subs(ex_n) == (ex_n,)
    in_sub = ast_m.InSubqueryNode(left=c_a, payload=_FakeSub(), negated=True)
    assert to_pol(in_sub) == "a NOT IN (SELECT 1)"
    assert len(walk(in_sub)) == 2
    sub_n = ast_m.SubqueryNode(payload=_FakeSub())
    assert to_pol(sub_n) == "(SELECT 1)"
    with pytest.raises(ValueError, match="subqueries are not valid"):
        to_ddl(sub_n)
    with pytest.raises(ValueError, match="subqueries are not valid"):
        to_ddl(in_sub)

    # Pre-compiled policy_checks & missing compiler fallback
    chk0 = ast_m.PolicySubqueryCheck(schema="public", table="t", is_correlated=False)
    ex_pre = ast_m.ExistsNode(payload=None, policy_sql="SELECT 1", policy_checks=(chk0,))
    assert pol_subs(ex_pre) == (chk0,)
    ex_empty = ast_m.ExistsNode(payload=None, policy_sql="SELECT 1")
    assert pol_subs(ex_empty) == ()

    old_comp = ddl_m._POLICY_SUBQUERY_COMPILER
    try:
        ddl_m._POLICY_SUBQUERY_COMPILER = None
        with pytest.raises(ValueError, match="missing compiled policy SQL"):
            ddl_m._compile_subquery_for_policy(object())
    finally:
        ddl_m._POLICY_SUBQUERY_COMPILER = old_comp

    # Unsupported node type & aggregate/window in DDL
    with pytest.raises(ValueError, match="window and aggregate"):
        to_ddl(ast_m.FuncNode(name="count", args=(), is_aggregate=True))
    with pytest.raises(ValueError, match="Unsupported expression node"):
        to_ddl(ast_m.ExprNode())

    # _ddl_lit: temporal without pg_type, Interval, Point, Box, fallback object
    emit_lit = lit_m.emit_lit_ddl
    assert (
        emit_lit(ast_m.LitNode(value=datetime(2026, 1, 1, 12, 0, tzinfo=UTC)))
        == "'2026-01-01 12:00:00+00'::timestamptz"
    )
    assert (
        emit_lit(ast_m.LitNode(value=datetime(2026, 1, 1, 12, 0)))
        == "'2026-01-01 12:00:00'::timestamp"
    )
    assert emit_lit(ast_m.LitNode(value=date(2026, 1, 1))) == "'2026-01-01'::date"
    assert emit_lit(ast_m.LitNode(value=time(8, 30))) == "'08:30:00'::time"
    assert emit_lit(ast_m.LitNode(value=timedelta(days=1))) == "'0 mon 1 day 0 us'::interval"
    assert (
        emit_lit(ast_m.LitNode(value=Interval(months=1, days=2, microseconds=3)))
        == "'1 months 2 days 3 us'::interval"
    )
    assert emit_lit(ast_m.LitNode(value=Point(1, 2))) == "'(1.0,2.0)'::point"
    assert (
        emit_lit(ast_m.LitNode(value=Box.from_bounds(0, 0, 1, 1))) == "'((1.0,1.0),(0.0,0.0))'::box"
    )
    assert emit_lit(ast_m.LitNode(value=object())).startswith("'<object object")


def test_fts_builders_expr_base_and_builders_edge_cases() -> None:
    expr_base_m = _mod("_expr._expr_base")
    builders_m = _mod("_expr._builders")
    arith_m = _mod("_expr._expr_arith")
    domain_m = _mod("_expr._expr_domain")
    ops_m = _mod("_expr._expr_ops")
    cond_m = _mod("_expr._cond_builders")
    guc_m = _mod("_expr._guc")

    # FTS positional config, error checks, ts_headline, setweight, tsvector_concat, templates
    assert "to_tsvector" in pgd.to_tsvector("english", Guest.first_name).to_ddl_sql()
    assert "to_tsvector" in pgd.to_tsvector(Guest.first_name).to_ddl_sql()
    with pytest.raises(TypeError, match="both positional"):
        pgd.to_tsvector("english", Guest.first_name, config="simple")
    with pytest.raises(TypeError, match="config must be"):
        pgd.to_tsvector(123, Guest.first_name)  # ty: ignore[invalid-argument-type]

    assert "to_tsquery" in pgd.to_tsquery("english", "a & b").to_ddl_sql()
    assert "plainto_tsquery" in pgd.plainto_tsquery("a b").to_ddl_sql()
    assert "phraseto_tsquery" in pgd.phraseto_tsquery("english", "a b").to_ddl_sql()
    assert "websearch_to_tsquery" in pgd.websearch_to_tsquery("a b").to_ddl_sql()
    with pytest.raises(TypeError, match="both positional"):
        pgd.to_tsquery("english", "a", config="simple")
    with pytest.raises(TypeError, match="config must be"):
        pgd.to_tsquery(123, "a")  # ty: ignore[invalid-argument-type]

    hl1 = pgd.ts_headline(
        Guest.first_name, pgd.plainto_tsquery("a"), config="english", options="MaxWords=5"
    )
    hl2 = pgd.ts_headline(Guest.first_name, pgd.plainto_tsquery("a"))
    assert "ts_headline" in hl1.to_ddl_sql()
    assert "ts_headline" in hl2.to_ddl_sql()
    assert (
        "ts_rank"
        in pgd.ts_rank(pgd.to_tsvector(Guest.first_name), pgd.plainto_tsquery("a")).to_ddl_sql()
    )
    assert (
        "ts_rank_cd"
        in pgd.ts_rank_cd(pgd.to_tsvector(Guest.first_name), pgd.plainto_tsquery("a")).to_ddl_sql()
    )
    assert (
        "setweight" in pgd.setweight(pgd.to_tsvector(Guest.first_name), LexemeWeight.A).to_ddl_sql()
    )
    with pytest.raises(ValueError, match="setweight"):
        pgd.setweight(pgd.to_tsvector(Guest.first_name), "Z")
    v1 = pgd.to_tsvector(Guest.first_name)
    assert "tsvector_concat" in pgd.tsvector_concat(v1, v1, v1).to_ddl_sql()
    with pytest.raises(ValueError, match="at least 2"):
        pgd.tsvector_concat(v1)

    # row_to_json / to_jsonb on alias, table, expr
    g_alias = Guest.alias("g_json")
    assert "row_to_json" in pgd.row_to_json(g_alias).to_ddl_sql()
    assert "to_jsonb" in pgd.to_jsonb(Guest).to_ddl_sql()
    assert "to_jsonb" in pgd.to_jsonb(Guest.first_name).to_ddl_sql()
    assert "to_jsonb" in pgd.to_jsonb("plain").to_ddl_sql()

    # concat_template empty & with enum / literal
    assert pgd.concat_template(t"").to_ddl_sql() == "concat('')"
    assert "concat(" in pgd.concat_template(t"{Species.SAVANNA}-{Guest.first_name}").to_ddl_sql()
    with pytest.raises(TypeError, match="Template"):
        pgd.concat_template("nope")  # ty: ignore[invalid-argument-type]

    # ExprBase abstract methods
    raw_base = expr_base_m.ExprBase()
    with pytest.raises(NotImplementedError):
        raw_base._as_expr_node()
    with pytest.raises(NotImplementedError):
        _ = raw_base & raw_base
    with pytest.raises(NotImplementedError):
        _ = raw_base | raw_base
    with pytest.raises(NotImplementedError):
        _ = ~raw_base
    with pytest.raises(NotImplementedError):
        raw_base.alias("x")
    assert Guest.guest_id._tuple_types == ()

    # _builders / _expr_arith / _expr_domain / _expr_ops / _cond_builders / _guc
    with pytest.raises(TypeError, match="expected str for pg_lsn"):
        pgd.lit(123, pg_type="pg_lsn")
    with pytest.raises(TypeError):
        builders_m._resolve_param_type_and_binder(object, _jsonb_resolver=None)
    types_m = _mod("_expr._types")
    assert (
        builders_m._binder_from_resolved(
            types_m.ResolvedType(pg_type="text", py_type=str, type_decorator=object())
        )
        is None
    )
    flat_and = pgd.and_(Guest.guest_id == 1, pgd.and_(Guest.guest_id == 2, Guest.guest_id == 3))
    assert "AND" in flat_and.to_ddl_sql()
    with pytest.raises(ValueError, match="at least one element"):
        pgd.tuple_()

    ast_m = _mod("_expr._ast")
    raw_node = ast_m.LitNode(value=1, pg_type="int8")
    assert arith_m.to_expr_node(raw_node) == (raw_node, ())
    assert arith_m.to_expr_node({"k": 1})[0].pg_type == "jsonb"

    assert domain_m.resolve_named_name(ast_m.ColNode(table="t", name="x"), None, None) == "x"
    assert domain_m.resolve_named_name(raw_node, None, None) == ""
    with pytest.raises(TypeError, match="PARTITION BY"):
        domain_m._normalize_partition_by((123,))
    assert domain_m._normalize_partition_by(None) == ()
    with pytest.raises(TypeError, match="ORDER BY"):
        domain_m._normalize_order_by((123,))
    assert domain_m._normalize_order_by(None) == ()

    assert "= ANY" in Guest.guest_id.in_any(pgd.lit([1, 2], pg_type="int8[]")).to_ddl_sql()
    with pytest.raises(TypeError, match="case_sensitive"):
        Guest.first_name.contains("a", case_sensitive="yes")  # ty: ignore[invalid-argument-type]
    assert "@>" in Booking.stay.contains(date(2026, 1, 1)).to_ddl_sql()
    assert cond_m._infer_sibling_pg_type((object(),)) is None
    assert guc_m.Setting(name="app.sp", value_type=Species).encode(Species.SAVANNA) == "1"
    assert (
        ops_m.build_like_template_node(
            Guest.first_name._as_expr_node(), t"abc", ilike=False
        ).pattern.value
        == "abc"
    )


def test_geom_pg_values_markers_defaults_idents_and_types_edge_cases() -> None:
    defaults_m = _mod("_expr._defaults")
    geom_m = _mod("_expr._geom")
    idents_m = _mod("_expr._idents")
    setting_m = _mod("_expr._setting")
    types_m = _mod("_expr._types")

    # Point & Box immutability, eq, hash, repr, pydantic dict/error, array error
    p = Point(1, 2)
    b = Box.from_bounds(0, 0, 2, 2)
    with pytest.raises(AttributeError):
        p.x = 3  # ty: ignore[invalid-assignment]
    with pytest.raises(AttributeError):
        b.high = p  # ty: ignore[invalid-assignment]
    assert (p == "nope") is False
    assert (b == "nope") is False
    assert hash(p) == hash(Point(1.0, 2.0))
    assert hash(b) == hash(Box.from_bounds(0, 0, 2, 2))
    assert "Point(" in repr(p)
    assert "Box(" in repr(b)
    assert TypeAdapter(Point).validate_python({"x": 1.5, "y": 2.5}) == Point(1.5, 2.5)
    assert TypeAdapter(Box).validate_python({"high": p, "low": Point(0, 0)}) == Box(p, Point(0, 0))
    with pytest.raises(ValueError, match="Invalid PostgreSQL geometric array"):
        geom_m._split_pg_geom_array('{"unterminated}', sep=",")

    # Range immutability, eq NotImplemented, repr (empty & non-empty), pydantic empty dict
    r = Range(1, 5)
    r_empty: Range[int] = Range(empty=True)
    with pytest.raises(AttributeError):
        r.lower = 2  # ty: ignore[invalid-assignment]
    assert (r == "nope") is False
    assert repr(r_empty) == "Range(empty=True)"
    assert "Range(lower=1" in repr(r)
    assert TypeAdapter(Range[int]).validate_python({"empty": True}) == r_empty

    # Extension, IndexAccessMethod, CustomType, TypeDecorator defaults
    ext = Extension("pg_trgm")
    assert (ext == "nope") is False
    assert hash(ext) == hash(Extension("pg_trgm"))
    am = IndexAccessMethod("hnsw", extension=ext)
    assert am == IndexAccessMethod("hnsw", extension=ext)
    assert (am == "nope") is False
    assert hash(am) == hash(IndexAccessMethod("hnsw", extension=ext))
    with pytest.raises(TypeError, match="Extension"):
        CustomType("vector(2)", extension="bad")  # ty: ignore[invalid-argument-type]

    class _PassDec(TypeDecorator[str, str]):
        impl = "text"

    dec = _PassDec()
    assert dec.process_bind_param("x") == "x"
    assert dec.process_result_value("x") == "x"

    # _defaults: escaped quotes, unterminated string, bad SQL, UUID/datetime/date/timedelta/None,...
    assert defaults_m._validate_server_default_sql("'it''s ok'") == "'it''s ok'"
    with pytest.raises(SchemaLintError):
        defaults_m._validate_server_default_sql("'unterminated")
    with pytest.raises(SchemaLintError):
        defaults_m._validate_server_default_sql("   ")
    with pytest.raises(SchemaLintError):
        pgd.ServerDefault(sql=None)
    assert "::uuid" in defaults_m.scalar_default_sql(
        UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd"), "uuid"
    )
    assert "::timestamptz" in defaults_m.scalar_default_sql(
        datetime(2026, 1, 1, tzinfo=UTC), "timestamptz"
    )
    assert "::date" in defaults_m.scalar_default_sql(date(2026, 1, 1), "date")
    assert "::interval" in defaults_m.scalar_default_sql(timedelta(seconds=5), "interval")
    assert defaults_m.scalar_default_sql(None, "text") == "NULL"
    assert defaults_m._FieldSpec().fk is None
    with pytest.raises(SchemaLintError):
        defaults_m._finalize_server_default(
            defaults_m._FieldSpec(default_factory=list), pgd.uuidv7(client_generated=True)
        )

    # _idents / _pg_type / _setting / _types
    with pytest.raises(ValueError, match="NUL"):
        idents_m.quote_ident("a\x00b")
    assert idents_m.maybe_quote_ident("select") == '"select"'
    with pytest.raises(SchemaLintError):
        idents_m.validate_schema_name("  ")
    assert idents_m.auto_ix_ident("t", ["a"], column_orders=["ASC", ""]) == idents_m.auto_ix_ident(
        "t", ["a"], column_orders=["ASC"]
    )
    with pytest.raises(ValueError, match="non-empty"):
        PgType.parse("  ")

    sb = setting_m.SlotBinder(type_decorator=dec, is_array=True)
    assert sb.elementwise is True
    assert setting_m.SlotBinder().bind("v") == "v"
    setting_m._validate_range_unit_offset(5)
    with pytest.raises(ValueError, match="non-empty"):
        setting_m.ParamRefBase(name="  ")

    class _StrE(Enum):
        A = "a"

    assert types_m._inet_or_cidr_union_pg_type(type(None) | pgd.enums.PgInfinity) is None
    with pytest.raises(TypeError, match="Unsupported Python type"):
        types_m.resolve_pg_type(list)
    with pytest.raises(TypeError, match="Unsupported Python type"):
        types_m.resolve_pg_type(Range)
    assert types_m.infer_scalar_pg_type(_StrE.A) == "text"
    assert types_m.infer_scalar_pg_type(object()) is None


def test_fields_rules_and_schema_edge_cases() -> None:
    col_m = _mod("_fields._col")
    jdc_m = _mod("_fields._jsonb_dc")
    jb_m = _mod("_fields._jsonb")
    spec_m = _mod("_fields._specifiers")
    ext_m = _mod("_rules._ext")
    fk_m = _mod("_rules._fk_lint")
    pol_m = _mod("_rules._policy_resolve")
    dto_cache_m = _mod("_schema._dto_cache")
    pyd_m = _mod("_schema._pydantic")

    # _fields/_col: FkRef non-weakrefable owner, defer property, SetNull errors, _bind_value, Bou...
    fk_non_weak = col_m.FkRef(
        ref_schema="public",
        ref_table="t",
        ref_column="id",
        on_delete=OnDelete.RESTRICT,
        ref_owner=123,
    )
    assert fk_non_weak.defer is DeferMode.NOT_DEFERRABLE
    fk_imm = col_m.FkRef(
        ref_schema="public",
        ref_table="t",
        ref_column="id",
        on_delete=OnDelete.RESTRICT,
        deferrable=True,
    )
    assert fk_imm.defer is DeferMode.IMMEDIATE
    fk_def = col_m.FkRef(
        ref_schema="public",
        ref_table="t",
        ref_column="id",
        on_delete=OnDelete.RESTRICT,
        deferrable=True,
        initially_deferred=True,
    )
    assert fk_def.defer is DeferMode.DEFERRED
    with pytest.raises(SchemaLintError):
        SetNull()
    with pytest.raises(TypeError):
        SetNull("bad")  # ty: ignore[invalid-argument-type]
    assert Guest.email._bind_value(None) is None
    assert Guest.email._bind_value("a@b") == "a@b"
    assert Guest.email.to("x").value == "x"

    # _fields/_jsonb_dc & _fields/_jsonb edge paths
    @dataclass(frozen=True, kw_only=True, slots=True)
    class _DcItem:
        s: str
        d: date
        dec: Decimal
        n: None

    ad = jdc_m._DataclassJsonbAdapter(_DcItem)
    assert ad == jdc_m._DataclassJsonbAdapter(_DcItem)
    assert hash(ad) == hash(jdc_m._DataclassJsonbAdapter(_DcItem))
    inst = _DcItem(s="a", d=date(2026, 1, 1), dec=Decimal("1.5"), n=None)
    assert ad.validate_value(inst) is inst
    with pytest.raises(TypeError):
        jdc_m._dec_str(123, "s")
    with pytest.raises(TypeError):
        jdc_m._dec_date(123, "d")
    with pytest.raises(TypeError):
        jdc_m._dec_decimal(object(), "dec")
    with pytest.raises(TypeError):
        jdc_m._encode_dc_value(1, type(None), "n")
    with pytest.raises(TypeError):
        jdc_m._encode_dc_value(1, object(), "x")
    with pytest.raises(TypeError):
        jdc_m._decode_dc_value(1, type(None), "n")
    with pytest.raises(TypeError):
        jdc_m._decode_dc_value(1, object(), "x")

    class _Bm(BaseModel):
        a: int

    pyd_pkg = importlib.import_module("pydantic")
    pad = jb_m._PydanticJsonbAdapter(_Bm, pyd_pkg)
    assert pad == jb_m._PydanticJsonbAdapter(_Bm, pyd_pkg)
    assert hash(pad) == hash(jb_m._PydanticJsonbAdapter(_Bm, pyd_pkg))
    assert jb_m._is_pydantic_root_model(123) is False
    assert jb_m._is_pydantic_base_model_subclass(123) is False
    assert jb_m._is_valid_jsonb_arm(123) is False
    assert jb_m._strip_none_from_target(int | str | None) == (int | str)
    assert jb_m._strip_none_from_target(int) is int

    # _fields/_specifiers
    with pytest.raises(SchemaLintError):
        spec_m._validate_fk_target(Species, allow_type_table=False)
    with pytest.raises(TypeError):
        spec_m._validate_fk_target(123)
    with pytest.raises(TypeError):
        pgd.logical_fk(Guest, auto_index="yes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        pgd.discriminator(Species, auto_index="yes")  # ty: ignore[invalid-argument-type]
    with pytest.raises(SchemaLintError):
        pgd.discriminator(Guest)  # ty: ignore[invalid-argument-type]

    # _rules/_constraints, _partitions, _ext, _fk_lint, _policy_resolve, _rbac
    with pytest.raises(SchemaLintError):
        Unique()
    with pytest.raises(TypeError):
        Unique(Guest.email, nulls="bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(SchemaLintError):
        Index()
    with pytest.raises(TypeError):
        Index("bad")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        Index(Guest.email, using="btree")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        Exclude(("bad", "="))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        Exclude((Guest.email, "="), using="gist")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        TemporalUnique("bad", range=Booking.stay)  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        ForeignKey(("bad",), (Guest.guest_id,))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError):
        ForeignKey((Booking.primary_guest_id,), ("bad",))  # ty: ignore[invalid-argument-type]
    with pytest.raises(SchemaLintError):
        PartitionBy(strategy=pgd.enums.PartitionStrategy.RANGE, columns=())
    with pytest.raises(ValueError, match="empty"):
        PartitionBounds.range((), (1,))
    assert ext_m.required_extensions((Region, Registry(Dormitory), [Room])) == ()
    with pytest.raises(TypeError):
        fk_m.resolve_target_owner_and_col(123)
    assert pol_m._validate_policy_items("T", iter(())) == []
    with pytest.raises(SchemaLintError):
        pol_m._validate_rls_flags(
            CardPayment,
            effective_rls=True,
            force_rls=False,
            has_policies=True,
            is_temp=False,
            is_read_only=False,
            is_sti_variant=True,
        )
    with pytest.raises(TypeError):
        pol_m._check_rls_bool_args(Guest, "yes", None)
    with pytest.raises(TypeError):
        pol_m._check_rls_bool_args(Guest, None, "yes")
    role = Role("app_ro")
    assert (role == "nope") is False
    with pytest.raises(SchemaLintError):
        pgd.Grant.table(
            type("_NoSchema", (), {"__pg_schema__": None, "__pg_table__": "x"}),  # ty: ignore[invalid-argument-type]
            privileges=(pgd.enums.Privilege.SELECT,),
        )
    rbac_m = _mod("_rules._rbac")
    pol_rep = rbac_m.ResolvedPolicy(name="p", cmd=PolicyCmd.SELECT)
    assert rbac_m.replace_policy(pol_rep, name="p2").name == "p2"

    # _schema: TypeTableAlias, TableAlias, Registry, Create/Patch, _dto_cache, _pydantic, _erd
    sp_a = Species.alias("sp_a")
    assert sp_a.code.table_alias == "sp_a"
    assert sp_a.alias_name == "sp_a"
    assert sp_a.__name__ == "SpeciesType(sp_a)"
    with pytest.raises(AttributeError):
        _ = sp_a.missing_col
    assert Guest.alias("g_str").alias_name == "g_str"
    with pytest.raises(TypeError):
        Registry(123)  # ty: ignore[invalid-argument-type]
    freg = Registry(Region, Dormitory).freeze()
    with pytest.raises(KeyError):
        freg.get("missing", schema="core")
    assert freg.get("region") is Region
    assert Registry().freeze().schemas(default_schema="app") == ("app",)
    c_dto = Create(Guest, email="a@b.c", first_name="A", last_name="B", phone=pgd.UNSET)
    with pytest.raises(AttributeError):
        _ = c_dto._nope
    p_dto = Patch(Guest)
    assert p_dto.target is Guest
    with pytest.raises(TypeError):
        p_dto.set("bad", 1)  # ty: ignore[invalid-argument-type]
    dto_cache_m.invalidate_dto_caches(Guest)
    pyd_m._apply_js_descriptions({}, None, {"a": "b"})
    pyd_m._apply_js_descriptions({"properties": {"a": 1}}, None, {"a": "b"})
    assert "<svg" in pgd.to_svg_erd(Region, Dormitory, Room, RoomCategory, focus=(Region,))
