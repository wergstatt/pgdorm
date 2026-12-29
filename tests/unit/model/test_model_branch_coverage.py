"""Targeted branch-coverage unit tests for `pgdorm.model`."""

import importlib
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel, TypeAdapter

import pgdorm as pgd
from pgdorm.enums import DeferMode, ExtractField, LexemeWeight, OnDelete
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
    TableInfo,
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


def _mod(name: str) -> Any:
    return importlib.import_module(f"pgdorm.model.{name}")


class _PassDec(TypeDecorator[str, str]):
    impl = "text"


class _StrE(Enum):
    A = "a"


class _Bm(BaseModel):
    a: int


class _AbstractTarget:
    __pg_meta__ = TableInfo(table="abs_tbl", abstract=True)


class _NoSchemaTarget:
    __pg_meta__ = TableInfo(table="no_schema_tbl", schema=None)


def test_ddl_sql_and_ddl_lit_emitters_and_walkers() -> None:
    ast_m, ddl_m, lit_m = _mod("_expr._ast"), _mod("_expr._ddl_sql"), _mod("_expr._ddl_lit")
    to_ddl, to_pol, walk = ddl_m.to_ddl_sql, ddl_m.to_policy_sql, ddl_m._walk_nodes
    c_a, c_b = (
        ast_m.ColNode(table="t", name="a", pg_type="int8"),
        ast_m.ColNode(table="t", name="b", pg_type="text"),
    )
    lit_1, lit_2, lit_s = (
        ast_m.LitNode(value=1, pg_type="int8"),
        ast_m.LitNode(value=2, pg_type="int8"),
        ast_m.LitNode(value="x", pg_type="text"),
    )

    not_col = ast_m.UnaryOpNode(op="NOT", operand=c_a)
    assert (
        to_ddl(not_col),
        to_ddl(ast_m.BinaryOpNode(op="+", left=not_col, right=lit_1)),
        to_ddl(ast_m.UnaryOpNode(op="NOT", operand=ast_m.TupleNode(items=(c_a,)))),
    ) == ("NOT (a)", "(NOT (a)) + 1", "NOT (a)")
    like_esc = ast_m.LikeNode(
        expr=c_b, pattern=lit_s, escape=ast_m.LitNode(value="\\", pg_type="text")
    )
    assert "ESCAPE" in to_ddl(like_esc)
    assert len(walk(like_esc)) == 4
    assert len(walk(ast_m.LikeNode(expr=c_b, pattern=lit_s))) == 3
    between = ast_m.BetweenNode(expr=c_a, low=lit_1, high=lit_2, negated=True)
    distinct = ast_m.IsDistinctNode(left=c_a, right=lit_1, negated=True)
    assert "NOT BETWEEN" in to_ddl(between)
    assert len(walk(between)) == 4
    assert "IS NOT DISTINCT FROM" in to_ddl(distinct)
    assert len(walk(distinct)) == 3
    extract_n = ast_m.ExtractNode(field=ExtractField.YEAR, expr=c_a)
    case_n = ast_m.CaseNode(
        whens=((ast_m.CompareNode(op="=", left=c_a, right=lit_1), lit_2),), else_expr=lit_1
    )
    assert to_ddl(extract_n) == "extract(YEAR FROM a)"
    assert len(walk(extract_n)) == 2
    assert "CASE WHEN" in to_ddl(case_n)
    assert "ELSE 1 END" in to_ddl(case_n)
    assert len(walk(case_n)) == 6
    assert len(walk(ast_m.CaseNode(whens=((c_a, lit_1),), else_expr=None))) == 3
    assert to_ddl(ast_m.CollateNode(expr=c_b, collation='"C"')) == 'b COLLATE "C"'
    at_tz_n = ast_m.AtTimeZoneNode(expr=c_a, tz=ast_m.LitNode(value="UTC", pg_type="text"))
    assert to_ddl(at_tz_n) == "a AT TIME ZONE 'UTC'"
    assert len(walk(at_tz_n)) == 3
    assert (
        to_ddl(ast_m.TableRowNode(table="guest")),
        to_ddl(ast_m.FuncNode(name="CURRENT_USER", args=(), niladic=True)),
    ) == ("guest", "CURRENT_USER")
    assert (
        len(walk(ast_m.FilterNode(agg=ast_m.FuncNode(name="count", args=(c_a,)), predicate=c_a)))
        == 4
    )
    assert len(walk(ast_m.WindowNode(expr=c_a, partition_by=(c_b,)))) == 3

    class _FakeSub:
        def _compile_policy_sql(self) -> tuple[str, tuple[object, ...]]:
            return "SELECT 1", (
                ast_m.PolicySubqueryCheck(schema="public", table="t", is_correlated=True),
            )

    ex_n, in_sub, sub_n = (
        ast_m.ExistsNode(payload=_FakeSub()),
        ast_m.InSubqueryNode(left=c_a, payload=_FakeSub(), negated=True),
        ast_m.SubqueryNode(payload=_FakeSub()),
    )
    assert (
        to_pol(ex_n),
        len(ddl_m.policy_subqueries(ex_n)),
        ddl_m.collect_subquery_nodes(ex_n),
    ) == ("EXISTS (SELECT 1)", 1, (ex_n,))
    assert (to_pol(in_sub), len(walk(in_sub)), to_pol(sub_n)) == (
        "a NOT IN (SELECT 1)",
        2,
        "(SELECT 1)",
    )
    for bad_node, match in [
        (sub_n, "subqueries are not valid"),
        (in_sub, "subqueries are not valid"),
        (ast_m.FuncNode(name="count", args=(), is_aggregate=True), "window and aggregate"),
        (ast_m.ExprNode(), "Unsupported expression node"),
    ]:
        with pytest.raises(ValueError, match=match):
            to_ddl(bad_node)
    chk0 = ast_m.PolicySubqueryCheck(schema="public", table="t", is_correlated=False)
    assert ddl_m.policy_subqueries(
        ast_m.ExistsNode(payload=None, policy_sql="SELECT 1", policy_checks=(chk0,))
    ) == (chk0,)
    assert ddl_m.policy_subqueries(ast_m.ExistsNode(payload=None, policy_sql="SELECT 1")) == ()

    emit_lit = lit_m.emit_lit_ddl
    for val, expected in [
        (datetime(2026, 1, 1, 12, 0, tzinfo=UTC), "'2026-01-01 12:00:00+00'::timestamptz"),
        (datetime(2026, 1, 1, 12, 0), "'2026-01-01 12:00:00'::timestamp"),
        (date(2026, 1, 1), "'2026-01-01'::date"),
        (time(8, 30), "'08:30:00'::time"),
        (timedelta(days=1), "'0 mon 1 day 0 us'::interval"),
        (Interval(months=1, days=2, microseconds=3), "'1 months 2 days 3 us'::interval"),
        (Point(1, 2), "'(1.0,2.0)'::point"),
        (Box.from_bounds(0, 0, 1, 1), "'((1.0,1.0),(0.0,0.0))'::box"),
    ]:
        assert emit_lit(ast_m.LitNode(value=val)) == expected
    assert emit_lit(ast_m.LitNode(value=object())).startswith("'<object object")


@pytest.mark.parametrize(
    ("fn", "exc", "match"),
    [
        (
            lambda: pgd.fn.to_tsvector("english", Guest.first_name, config="simple"),
            TypeError,
            "both positional",
        ),
        (lambda: pgd.fn.to_tsvector(123, Guest.first_name), TypeError, "config must be"),  # ty: ignore[invalid-argument-type]
        (lambda: pgd.fn.to_tsquery("english", "a", config="simple"), TypeError, "both positional"),
        (lambda: pgd.fn.to_tsquery(123, "a"), TypeError, "config must be"),  # ty: ignore[invalid-argument-type]
        (
            lambda: pgd.fn.setweight(pgd.fn.to_tsvector(Guest.first_name), "Z"),
            ValueError,
            "setweight",
        ),
        (
            lambda: pgd.fn.tsvector_concat(pgd.fn.to_tsvector(Guest.first_name)),
            ValueError,
            "at least 2",
        ),
        (lambda: pgd.fn.concat_template("nope"), TypeError, "Template"),  # ty: ignore[invalid-argument-type]
        (lambda: pgd.lit(123, pg_type="pg_lsn"), TypeError, "expected str for pg_lsn"),
        (
            lambda: _mod("_expr._builders")._resolve_param_type_and_binder(
                object, _jsonb_resolver=None
            ),
            TypeError,
            "",
        ),
        (pgd.tuple_, ValueError, "at least one element"),
        (
            lambda: _mod("_expr._expr_domain")._normalize_partition_by((123,)),
            TypeError,
            "PARTITION BY",
        ),
        (lambda: _mod("_expr._expr_domain")._normalize_order_by((123,)), TypeError, "ORDER BY"),
        (lambda: Guest.first_name.contains("a", case_sensitive="yes"), TypeError, "case_sensitive"),  # ty: ignore[invalid-argument-type]
        (
            lambda: _mod("_expr._geom")._split_pg_geom_array('{"unterminated}', sep=","),
            ValueError,
            "Invalid PostgreSQL geometric array",
        ),
        (lambda: CustomType("vector(2)", extension="bad"), TypeError, "Extension"),  # ty: ignore[invalid-argument-type]
        (
            lambda: _mod("_expr._defaults")._validate_server_default_sql("'unterminated"),
            SchemaLintError,
            "",
        ),
        (lambda: _mod("_expr._defaults")._validate_server_default_sql("   "), SchemaLintError, ""),
        (lambda: pgd.ServerDefault(sql=None), SchemaLintError, ""),
        (
            lambda: _mod("_expr._defaults")._finalize_server_default(
                _mod("_expr._defaults")._FieldSpec(default_factory=list),
                pgd.uuidv7(client_generated=True),
            ),
            SchemaLintError,
            "",
        ),
        (lambda: _mod("_expr._idents").quote_ident("a\x00b"), ValueError, "NUL"),
        (lambda: _mod("_expr._idents").validate_schema_name("  "), SchemaLintError, ""),
        (lambda: PgType.parse("  "), ValueError, "non-empty"),
        (lambda: _mod("_expr._setting").ParamRefBase(name="  "), ValueError, "non-empty"),
        (lambda: _mod("_expr._types").resolve_pg_type(list), TypeError, "Unsupported Python type"),
        (lambda: _mod("_expr._types").resolve_pg_type(Range), TypeError, "Unsupported Python type"),
    ],
)
def test_expr_builders_and_types_errors(
    fn: Callable[[], object], exc: type[BaseException], match: str
) -> None:
    with pytest.raises(exc, match=match or None):
        fn()


@pytest.mark.parametrize(
    ("fn", "exc", "match"),
    [
        (SetNull, SchemaLintError, ""),
        (lambda: SetNull("bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (
            lambda: _mod("_fields._specifiers")._validate_fk_target(
                Species, allow_type_table=False
            ),
            SchemaLintError,
            "",
        ),
        (lambda: _mod("_fields._specifiers")._validate_fk_target(123), TypeError, ""),
        (lambda: pgd.logical_fk(Guest, auto_index="yes"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: pgd.discriminator(Species, auto_index="yes"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: pgd.discriminator(Guest), SchemaLintError, ""),
        (Unique, SchemaLintError, ""),
        (lambda: Unique(Guest.email, nulls="bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (Index, SchemaLintError, ""),
        (lambda: Index("bad"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: Index(Guest.email, using="btree"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: Exclude(("bad", "=")), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: Exclude((Guest.email, "="), using="gist"), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: TemporalUnique("bad", range=Booking.stay), TypeError, ""),  # ty: ignore[invalid-argument-type, unknown-argument]
        (lambda: ForeignKey(("bad",), (Guest.guest_id,)), TypeError, ""),  # ty: ignore[invalid-argument-type, missing-argument]
        (lambda: ForeignKey((Booking.primary_guest_id,), ("bad",)), TypeError, ""),  # ty: ignore[invalid-argument-type, missing-argument]
        (
            lambda: PartitionBy(strategy=pgd.enums.PartitionStrategy.RANGE, columns=()),
            SchemaLintError,
            "",
        ),
        (lambda: PartitionBounds.range((), (1,)), ValueError, "empty"),
        (lambda: _mod("_rules._fk_lint").resolve_target_owner_and_col(123), TypeError, ""),
        (
            lambda: _mod("_rules._policy_resolve")._validate_rls_flags(
                CardPayment,
                effective_rls=True,
                force_rls=False,
                has_policies=True,
                is_temp=False,
                is_read_only=False,
                is_sti_variant=True,
            ),
            SchemaLintError,
            "",
        ),
        (
            lambda: _mod("_rules._policy_resolve")._check_rls_bool_args(Guest, "yes", None),
            TypeError,
            "",
        ),
        (
            lambda: _mod("_rules._policy_resolve")._check_rls_bool_args(Guest, None, "yes"),
            TypeError,
            "",
        ),
        (
            lambda: _mod("_rules._policy_resolve")._validate_policy_items("Guest", 123),
            TypeError,
            "",
        ),
        (
            lambda: pgd.Grant.table(
                type("_NoSchema", (), {"__pg_schema__": None, "__pg_table__": "x"}),
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            SchemaLintError,
            "",
        ),
        (
            lambda: pgd.Grant(
                kind="table",
                schema_name="core",
                table_name="Bad; DROP TABLE x",
                privileges=(pgd.enums.Privilege.SELECT,),
            ),
            SchemaLintError,
            "lowercase snake_case",
        ),
        (lambda: Registry(123), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (lambda: Registry(Region, Dormitory).freeze().get("missing", schema="core"), KeyError, ""),
        (lambda: Patch(Guest).set("bad", 1), TypeError, ""),  # ty: ignore[invalid-argument-type]
        (
            lambda: pgd.fk(cast(Any, _AbstractTarget), on_delete=OnDelete.RESTRICT),
            TypeError,
            "Foreign key target",
        ),
        (lambda: pgd.Grant.table(_NoSchemaTarget), SchemaLintError, "requires a schema"),
    ],
)
def test_fields_rules_and_schema_errors(
    fn: Callable[[], object], exc: type[BaseException], match: str
) -> None:
    with pytest.raises(exc, match=match or None):
        fn()


def test_expr_geom_defaults_fields_and_schema_edge_cases() -> None:
    ast_m, defaults_m, idents_m, setting_m, types_m = (
        _mod("_expr._ast"),
        _mod("_expr._defaults"),
        _mod("_expr._idents"),
        _mod("_expr._setting"),
        _mod("_expr._types"),
    )
    v1 = pgd.fn.to_tsvector(Guest.first_name)
    assert all(
        k in sql
        for k, sql in [
            ("to_tsvector", pgd.fn.to_tsvector("english", Guest.first_name).to_ddl_sql()),
            ("to_tsvector", v1.to_ddl_sql()),
            ("to_tsquery", pgd.fn.to_tsquery("english", "a & b").to_ddl_sql()),
            ("plainto_tsquery", pgd.fn.plainto_tsquery("a b").to_ddl_sql()),
            ("phraseto_tsquery", pgd.fn.phraseto_tsquery("english", "a b").to_ddl_sql()),
            ("websearch_to_tsquery", pgd.fn.websearch_to_tsquery("a b").to_ddl_sql()),
            (
                "ts_headline",
                pgd.fn.ts_headline(
                    Guest.first_name,
                    pgd.fn.plainto_tsquery("a"),
                    config="english",
                    options="MaxWords=5",
                ).to_ddl_sql(),
            ),
            (
                "ts_headline",
                pgd.fn.ts_headline(Guest.first_name, pgd.fn.plainto_tsquery("a")).to_ddl_sql(),
            ),
            ("ts_rank", pgd.fn.ts_rank(v1, pgd.fn.plainto_tsquery("a")).to_ddl_sql()),
            ("ts_rank_cd", pgd.fn.ts_rank_cd(v1, pgd.fn.plainto_tsquery("a")).to_ddl_sql()),
            ("setweight", pgd.fn.setweight(v1, LexemeWeight.A).to_ddl_sql()),
            ("tsvector_concat", pgd.fn.tsvector_concat(v1, v1, v1).to_ddl_sql()),
            ("row_to_json", pgd.fn.row_to_json(Guest.alias("g_json")).to_ddl_sql()),
            ("to_jsonb", pgd.fn.to_jsonb(Guest).to_ddl_sql()),
            ("to_jsonb", pgd.fn.to_jsonb(Guest.first_name).to_ddl_sql()),
            ("to_jsonb", pgd.fn.to_jsonb("plain").to_ddl_sql()),
            (
                "concat(",
                pgd.fn.concat_template(t"{Species.SAVANNA}-{Guest.first_name}").to_ddl_sql(),
            ),
        ]
    )
    assert pgd.fn.concat_template(t"").to_ddl_sql() == "concat('')"
    assert Guest.guest_id._tuple_types == ()
    assert (
        "AND"
        in pgd.and_(
            Guest.guest_id == 1, pgd.and_(Guest.guest_id == 2, Guest.guest_id == 3)
        ).to_ddl_sql()
    )
    raw_node = ast_m.LitNode(value=1, pg_type="int8")
    assert _mod("_expr._expr_ops").to_expr_node(raw_node) == (raw_node, ())
    assert _mod("_expr._expr_ops").to_expr_node({"k": 1})[0].pg_type == "jsonb"
    assert (
        _mod("_expr._expr_domain").resolve_named_name(
            ast_m.ColNode(table="t", name="x"), None, None
        ),
        _mod("_expr._expr_domain").resolve_named_name(raw_node, None, None),
    ) == ("x", "")
    assert _mod("_expr._expr_domain")._normalize_partition_by(None) == ((), ())
    assert _mod("_expr._expr_domain")._normalize_order_by(None) == ()
    assert "= ANY" in Guest.guest_id.in_any(pgd.lit([1, 2], pg_type="int8[]")).to_ddl_sql()
    assert "@>" in Booking.stay.contains(date(2026, 1, 1)).to_ddl_sql()
    assert _mod("_expr._cond_builders")._infer_sibling_pg_type((object(),)) is None
    assert (
        _mod("_expr._guc").Setting(name="app.sp", value_type=Species).encode(Species.SAVANNA) == "1"
    )
    assert (
        _mod("_expr._expr_ops")
        .build_like_template_node(Guest.first_name._as_expr_node(), t"abc", ilike=False)
        .pattern.value
        == "abc"
    )

    p, b, r, r_empty = Point(1, 2), Box.from_bounds(0, 0, 2, 2), Range(1, 5), Range(empty=True)
    for obj, attr in [(p, "x"), (b, "high"), (r, "lower")]:
        with pytest.raises(AttributeError):
            setattr(obj, attr, 3)
    assert all(
        (obj == "nope") is False
        for obj in (
            p,
            b,
            r,
            Extension("pg_trgm"),
            IndexAccessMethod("hnsw", extension=Extension("pg_trgm")),
            Role("app_ro"),
        )
    )
    assert hash(p) == hash(Point(1.0, 2.0))
    assert hash(b) == hash(Box.from_bounds(0, 0, 2, 2))
    assert "Point(" in repr(p)
    assert "Box(" in repr(b)
    assert repr(r_empty) == "Range(empty=True)"
    assert "Range(lower=1" in repr(r)
    assert TypeAdapter(Point).validate_python({"x": 1.5, "y": 2.5}) == Point(1.5, 2.5)
    assert TypeAdapter(Box).validate_python({"high": p, "low": Point(0, 0)}) == Box(p, Point(0, 0))
    assert TypeAdapter(Range[int]).validate_python({"empty": True}) == r_empty
    ext = Extension("pg_trgm")
    am = IndexAccessMethod("hnsw", extension=ext)
    assert hash(ext) == hash(Extension("pg_trgm"))
    assert am == IndexAccessMethod("hnsw", extension=ext)
    assert hash(am) == hash(IndexAccessMethod("hnsw", extension=ext))
    dec = _PassDec()
    assert (dec.process_bind_param("x"), dec.process_result_value("x")) == ("x", "x")
    assert defaults_m._validate_server_default_sql("'it''s ok'") == "'it''s ok'"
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
    assert idents_m.maybe_quote_ident("select") == '"select"'
    assert idents_m.auto_ix_ident("t", ["a"], column_orders=["ASC", ""]) == idents_m.auto_ix_ident(
        "t", ["a"], column_orders=["ASC"]
    )
    assert setting_m.SlotBinder(type_decorator=dec, is_array=True).elementwise is True
    assert setting_m.SlotBinder().bind("v") == "v"
    setting_m._validate_range_unit_offset(5)
    assert types_m._inet_or_cidr_union_pg_type(type(None) | pgd.enums.PgInfinity) is None
    assert (types_m.infer_scalar_pg_type(_StrE.A), types_m.infer_scalar_pg_type(object())) == (
        "text",
        None,
    )

    col_m, jb_m = _mod("_fields._col"), _mod("_fields._jsonb")
    assert (
        col_m.FkRef(
            ref_schema="public",
            ref_table="t",
            ref_column="id",
            on_delete=OnDelete.RESTRICT,
            ref_owner=123,
        ).defer
        is DeferMode.NOT_DEFERRABLE
    )
    assert (
        col_m.FkRef(
            ref_schema="public",
            ref_table="t",
            ref_column="id",
            on_delete=OnDelete.RESTRICT,
            deferrable=True,
        ).defer
        is DeferMode.IMMEDIATE
    )
    assert (
        col_m.FkRef(
            ref_schema="public",
            ref_table="t",
            ref_column="id",
            on_delete=OnDelete.RESTRICT,
            deferrable=True,
            initially_deferred=True,
        ).defer
        is DeferMode.DEFERRED
    )
    assert (
        Guest.email._bind_value(None),
        Guest.email._bind_value("a@b"),
        Guest.email.to("x").value,
    ) == (None, "a@b", "x")
    pad = jb_m._PydanticJsonbAdapter(_Bm)
    assert pad == jb_m._PydanticJsonbAdapter(_Bm)
    assert hash(pad) == hash(jb_m._PydanticJsonbAdapter(_Bm))
    assert jb_m._is_valid_jsonb_arm(123) is False
    assert jb_m._strip_none_from_target(int | str | None) == (int | str)
    assert jb_m._strip_none_from_target(int) is int
    assert _mod("_rules._ext").required_extensions((Region, Registry(Dormitory), [Room])) == ()
    assert _mod("_rules._policy_resolve")._validate_policy_items("T", iter(())) == []
    sp_a = Species.alias("sp_a")
    assert (sp_a.code.table_alias, sp_a.alias_name, sp_a.__name__) == (
        "sp_a",
        "sp_a",
        "SpeciesType(sp_a)",
    )
    with pytest.raises(AttributeError):
        _ = sp_a.missing_col
    assert Guest.alias("g_str").alias_name == "g_str"
    assert Registry(Region, Dormitory).freeze().get("region") is Region
    assert Registry().freeze().schemas(default_schema="app") == ("app",)
    with pytest.raises(AttributeError):
        _ = Create(Guest, email="a@b.c", first_name="A", last_name="B", phone=pgd.UNSET)._nope
    assert Patch(Guest).target is Guest
    assert Region.code.alias("c_lbl").alias_name == "c_lbl"
    _mod("_schema._dto_cache").invalidate_dto_caches(Guest)
    assert "<svg" in pgd.to_svg_erd(Region, Dormitory, Room, RoomCategory, focus=(Region,))
    assert _mod("_schema._erd")._iter_erd_tables((Region, "ignored_non_table")) == [Region]
    assert pgd.table_row(object())._node == _mod("_expr._ast").TableRowNode(table="", schema=None)
