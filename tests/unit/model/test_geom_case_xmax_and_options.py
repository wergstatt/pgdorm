"""Unit tests for native geometric codecs, `case` NULL handling, `xmax`, and FK/Table options."""

import importlib
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import (
    DeferMode,
    FrameBoundKind,
    FrameOffsetDir,
    IndexMethod,
    OnCommit,
    OnDelete,
    UniqueNulls,
)
from pgdorm.model import (
    SYSTEM_XID_COLS,
    Box,
    FkOptions,
    FuncCallOptions,
    NamedExpr,
    Point,
    Range,
    SlotBinder,
    build_func_expr,
    resolve_pg_type,
    xmax,
    xmin,
)
from tests.test_support.dorm import Booking, Email, Guest, Region, Room
from tests.test_support.external_fk_fixtures import LegacyCustomer
from tests.test_support.model_fixtures import AuditTag, EventPayload, ProfilePrefs

_DEFAULTS_MOD = importlib.import_module("pgdorm.model._expr._defaults")
_GEOM_MOD = importlib.import_module("pgdorm.model._expr._geom")


def test_point_and_box_validation_canonicalization_and_codecs() -> None:
    pt = Point(1, -2.5)
    assert pt.x == 1.0
    assert pt.y == -2.5
    assert isinstance(pt.x, float)
    assert str(pt) == "(1.0,-2.5)"

    for bad_coord in (True, False, "1", None):
        with pytest.raises(TypeError, match=r"Point\.x must be a finite int or float"):
            Point(bad_coord, 0)  # ty: ignore[invalid-argument-type]
    for non_finite in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match=r"Point\.y must be finite"):
            Point(0, non_finite)

    box = Box(Point(0, 20), Point(10, -5))
    assert box.high == Point(10.0, 20.0)
    assert box.low == Point(0.0, -5.0)
    assert box == Box.from_bounds(10, -5, 0, 20)
    assert str(box) == "((10.0,20.0),(0.0,-5.0))"

    with pytest.raises(TypeError, match=r"Box corners must be pgd\.types\.Point"):
        Box((1, 2), Point(0, 0))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"Box corners must be pgd\.types\.Point"):
        Box(Point(0, 0), (1, 2))  # ty: ignore[invalid-argument-type]

    assert _GEOM_MOD.parse_pg_point(" ( 1.5 , -2.25 ) ") == Point(1.5, -2.25)
    assert _GEOM_MOD.parse_pg_point("(1e2,-3.5E-1)") == Point(100.0, -0.35)
    with pytest.raises(ValueError, match="Invalid PostgreSQL point literal"):
        _GEOM_MOD.parse_pg_point("not-a-point")

    assert _GEOM_MOD.parse_pg_box("(10,20),(0,0)") == Box.from_bounds(0, 0, 10, 20)
    assert _GEOM_MOD.parse_pg_box("((0,20),(10,0))") == Box.from_bounds(0, 0, 10, 20)
    with pytest.raises(ValueError, match="Invalid PostgreSQL box literal"):
        _GEOM_MOD.parse_pg_box("(1,2)")

    pt_codec: Any = _GEOM_MOD._POINT_CODEC
    bx_codec: Any = _GEOM_MOD._BOX_CODEC
    assert pt_codec.process_bind_param(pt) == "(1.0,-2.5)"
    assert pt_codec.process_result_value(pt) is pt
    assert pt_codec.process_result_value("(1,-2.5)") == pt
    with pytest.raises(TypeError, match=r"Expected pgd\.types\.Point"):
        pt_codec.process_bind_param("(1,2)")
    with pytest.raises(TypeError, match="Expected PostgreSQL point text"):
        pt_codec.process_result_value(123)

    assert bx_codec.process_bind_param(box) == "((10.0,20.0),(0.0,-5.0))"
    assert bx_codec.process_result_value(box) is box
    assert bx_codec.process_result_value("(10,20),(0,-5)") == box
    with pytest.raises(TypeError, match=r"Expected pgd\.types\.Box"):
        bx_codec.process_bind_param("(10,20),(0,0)")
    with pytest.raises(TypeError, match="Expected PostgreSQL box text"):
        bx_codec.process_result_value(123)


def test_geometric_array_codecs_and_type_resolution() -> None:
    p1, p2 = Point(1, 2), Point(3.5, -4)
    b1, b2 = Box.from_bounds(0, 0, 1, 1), Box.from_bounds(2, 2, 3, 3)
    pt_arr_codec: Any = _GEOM_MOD._POINT_ARRAY_CODEC
    bx_arr_codec: Any = _GEOM_MOD._BOX_ARRAY_CODEC

    assert pt_arr_codec.process_bind_param([p1, None, p2]) == [
        "(1.0,2.0)",
        None,
        "(3.5,-4.0)",
    ]
    assert pt_arr_codec.process_result_value("{}") == []
    assert pt_arr_codec.process_result_value('{"(1,2)",NULL,"(3.5,-4)"}') == [p1, None, p2]
    assert pt_arr_codec.process_result_value(["(1,2)", None, p2]) == [p1, None, p2]

    assert bx_arr_codec.process_bind_param([b1, None, b2]) == [
        "((1.0,1.0),(0.0,0.0))",
        None,
        "((3.0,3.0),(2.0,2.0))",
    ]
    assert bx_arr_codec.process_result_value("{(1,1),(0,0);NULL;(3,3),(2,2)}") == [
        b1,
        None,
        b2,
    ]
    assert bx_arr_codec.process_result_value(["(1,1),(0,0)", None, b2]) == [b1, None, b2]

    for bad_seq in ("(1,2)", b"abc", 42):
        with pytest.raises(TypeError, match="Expected sequence of geometric values"):
            pt_arr_codec.process_bind_param(bad_seq)
    with pytest.raises(ValueError, match="Invalid PostgreSQL geometric array literal"):
        pt_arr_codec.process_result_value("not-an-array")
    with pytest.raises(TypeError, match="Expected PostgreSQL geometric array text or list"):
        bx_arr_codec.process_result_value(42)

    assert _GEOM_MOD.geom_array_decorator(_GEOM_MOD._POINT_CODEC, array_dims=0) is pt_arr_codec
    assert _GEOM_MOD.geom_array_decorator(_GEOM_MOD._BOX_CODEC, array_dims=0) is bx_arr_codec
    assert _GEOM_MOD.geom_array_decorator(_GEOM_MOD._POINT_CODEC, array_dims=1) is None
    assert _GEOM_MOD.geom_array_decorator(None, array_dims=0) is None

    res_pt = resolve_pg_type(Point, col_origin=pgd.Col)
    res_bx = resolve_pg_type(Box, col_origin=pgd.Col)
    res_pts = resolve_pg_type(list[Point], col_origin=pgd.Col)
    res_bxs = resolve_pg_type(list[Box], col_origin=pgd.Col)
    res_nested = resolve_pg_type(list[list[Point]], col_origin=pgd.Col)
    assert res_pt.pg_type == "custom:point"
    assert res_bx.pg_type == "custom:box"
    assert res_pts.pg_type == "custom:point[]"
    assert res_pts.type_decorator is pt_arr_codec
    assert res_bxs.pg_type == "custom:box[]"
    assert res_bxs.type_decorator is bx_arr_codec
    assert res_nested.pg_type == "custom:point[][]"
    with pytest.raises(TypeError, match="Unsupported PostgreSQL Range element type"):
        resolve_pg_type(Range[str], col_origin=pgd.Col)


def test_case_null_emission_func_options_and_subquery_recompile() -> None:
    q_else_null = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.marketing_opt_in, pgd.fn.now()), else_=None))
    )
    assert "CASE WHEN" in q_else_null.sql
    assert "THEN now() ELSE $1 END" in q_else_null.sql
    assert q_else_null.params == (None,)
    assert q_else_null.param_types == ("TIMESTAMPTZ",)

    q_then_null = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.marketing_opt_in, None), else_=pgd.fn.now()))
    )
    assert "THEN $1 ELSE now() END" in q_then_null.sql
    assert q_then_null.params == (None,)
    assert q_then_null.param_types == ("TIMESTAMPTZ",)

    q_lit_null = pgd.compile(
        pgd.select(Guest).columns(
            pgd.case((Guest.marketing_opt_in, pgd.fn.now()), else_=pgd.lit(None))
        )
    )
    assert "THEN now() ELSE NULL END" in q_lit_null.sql
    assert q_lit_null.params == ()

    q_no_else = pgd.compile(pgd.select(Guest).columns(pgd.case((Guest.marketing_opt_in, 1))))
    assert "ELSE" not in q_no_else.sql

    with pytest.raises(ValueError, match="at least one"):
        pgd.case()

    # Subquery carrier inside pg.case, build_func_expr, between, and .alias()
    sub = pgd.exists(pgd.select(Room).where(Room.dormitory_id == Guest.guest_id))
    case_sub = pgd.case((sub, pgd.fn.now()), else_=None)
    c_sub = pgd.compile(pgd.select(Guest).columns(case_sub.alias("flag")))
    assert "ELSE $1 END" in c_sub.sql
    assert c_sub.param_types == ("TIMESTAMPTZ",)

    fn_sub = build_func_expr(
        "coalesce",
        (sub, True),
        options=FuncCallOptions(pg_type="bool", filter_expr=sub),
    )
    assert fn_sub.alias("co").name == "co"
    assert "coalesce(" in pgd.compile(pgd.select(Guest).columns(fn_sub)).sql

    fn_plain = build_func_expr(
        "lower", (Guest.first_name,), options=FuncCallOptions(pg_type="text")
    )
    assert "lower(" in pgd.compile(pgd.select(Guest).columns(fn_plain)).sql

    between_sub = sub.between(False, True)
    assert "BETWEEN" in pgd.compile(pgd.select(Guest).where(between_sub)).sql
    assert "BETWEEN" in pgd.compile(pgd.select(Guest).where(between_sub), search_path="ops").sql

    with pytest.raises(ValueError, match="Invalid SQL function name"):
        build_func_expr("bad;name", ())
    with pytest.raises(pgd.errors.QueryBuildError, match="at least two arguments"):
        pgd.fn.coalesce(Guest.first_name)
    assert pgd.fn.greatest(1, 2)._pg_type is None
    assert Guest.first_name.alias("fn").name == "fn"
    named_col = NamedExpr(Guest.first_name._as_expr_node(), col_ref=("guest", "first_name"))
    assert named_col.name == "first_name"
    assert repr(pgd.UNSET) == "UNSET"
    assert (
        "NOT BETWEEN" in pgd.compile(pgd.select(Guest).where(Guest.guest_id.not_between(1, 5))).sql
    )
    assert (
        "IS NOT TRUE"
        in pgd.compile(pgd.select(Guest).where(Guest.marketing_opt_in.is_not_true())).sql
    )
    assert (
        "IS NOT FALSE"
        in pgd.compile(pgd.select(Guest).where(Guest.marketing_opt_in.is_not_false())).sql
    )
    assert pgd.fn.rows_between((1, FrameOffsetDir.PRECEDING)).end is None
    assert (
        pgd.fn.groups_between((0, FrameOffsetDir.PRECEDING), FrameBoundKind.CURRENT_ROW).end
        is FrameBoundKind.CURRENT_ROW
    )
    with pytest.raises(ValueError, match="arity mismatch"):
        _ = pgd.tuple_(Guest.guest_id, Guest.first_name) == (1,)
    with pytest.raises(TypeError, match="aggregate or window"):
        _ = (Guest.guest_id + 1).over()
    with pytest.raises(TypeError, match=r"typed pg\.WindowFrame"):
        _ = pgd.fn.count().over(frame="ROWS")  # ty: ignore[invalid-argument-type]


def test_xmax_xmin_aliases_and_col_helpers() -> None:
    xm = xmax(Guest)
    assert xm.name == "xmax"
    assert xm.pg_type == "xid"
    assert xm.server_managed is True
    assert xm.qualifier == "guest"

    g_alias = Guest.alias("g")
    xm_a = xmax(g_alias)
    xn_a = xmin(g_alias)
    assert xm_a.qualifier == "g"
    assert xn_a.qualifier == "g"
    compiled = pgd.compile(
        pgd.select(g_alias).columns((xm_a == 0).alias("created"), xn_a.alias("ver"))
    )
    assert "g.xmax = $1 AS created" in compiled.sql
    assert "g.xmin AS ver" in compiled.sql

    assert hash(Guest.guest_id) == object.__hash__(Guest.guest_id)
    assert (
        "= ANY($1)"
        in pgd.compile(
            pgd.select(Guest).where(Guest.guest_id.in_any(pgd.param("ids", list[int])))
        ).sql
    )
    assert Guest.first_name.to(pgd.UNSET).value is pgd.UNSET
    assert Guest.first_name.to(Guest.last_name).value is Guest.last_name


def test_fk_options_defer_mode_defaults_and_negative_guardrails() -> None:
    assert DeferMode.NOT_DEFERRABLE.is_deferrable is False
    assert DeferMode.NOT_DEFERRABLE.is_initially_deferred is False
    assert DeferMode.IMMEDIATE.is_deferrable is True
    assert DeferMode.IMMEDIATE.is_initially_deferred is False
    assert DeferMode.DEFERRED.is_deferrable is True
    assert DeferMode.DEFERRED.is_initially_deferred is True

    bad_bool: Any = "yes"
    with pytest.raises(TypeError, match=r"FkOptions\(auto_index=\.\.\.\) must be a bool"):
        FkOptions(auto_index=bad_bool)
    with pytest.raises(TypeError, match=r"FkOptions\(enforced=\.\.\.\) must be a bool"):
        FkOptions(enforced=bad_bool)

    bad_opts: Any = {"auto_index": False}
    with pytest.raises(TypeError, match=r"options must be a pg\.FkOptions instance"):
        pgd.fk(Region, on_delete=OnDelete.CASCADE, options=bad_opts)
    with pytest.raises(TypeError, match=r"options must be a pg\.FkOptions instance"):
        pgd.self_fk(on_delete=OnDelete.SET_NULL, options=bad_opts)

    with pytest.raises(pgd.errors.SchemaLintError, match="Cannot combine ServerDefault"):
        pgd.jsonb(
            default=pgd.ServerDefault(sql="'{}'::jsonb", client_factory=ProfilePrefs),
            default_factory=ProfilePrefs,
        )

    assert pgd.fn.current_date().sql == "CURRENT_DATE"
    assert pgd.uuidv4().sql == "gen_random_uuid()"
    assert pgd.uuidv4(client_generated=True).client_factory is not None
    assert pgd.uuidv7().sql == "uuidv7()"
    assert pgd.uuidv7(client_generated=True).client_factory is not None
    assert isinstance(pgd.new_uuidv7(), UUID)
    assert pgd.ServerDefault(sql="coalesce(a, (1 + 2))").sql == "coalesce(a, (1 + 2))"
    assert _DEFAULTS_MOD.scalar_default_sql(1.5, "float8") == "1.5"
    assert _DEFAULTS_MOD.scalar_default_sql([], "text[]") == "'{}'"
    with pytest.raises(ValueError, match="finite Decimal"):
        _DEFAULTS_MOD.scalar_default_sql(Decimal("NaN"), "numeric")
    with pytest.raises(ValueError, match="finite float"):
        _DEFAULTS_MOD.scalar_default_sql(float("inf"), "float8")
    fin = _DEFAULTS_MOD.finalize_field_defaults(_DEFAULTS_MOD._FieldSpec(default=[]), "text[]")
    assert fin.default is pgd.UNSET
    assert fin.default_factory is not None
    assert fin.default_factory() == []
    assert fin.default_sql == "'{}'"

    assert pgd.Table.__preserved_constraints__() == ()

    with pytest.raises(
        pgd.errors.SchemaLintError, match=r"__preserved_constraints__.*non-empty str"
    ):

        class BadPreservedEntry(pgd.Table, schema="public"):
            bad_preserved_entry_id: pgd.Col[int] = pgd.pk()

            @classmethod
            def __preserved_constraints__(cls) -> tuple[str, ...]:
                return ("   ",)

    with pytest.raises(pgd.errors.SchemaLintError, match=r"must be declared as a .*@classmethod"):

        class BadPreservedAttr(pgd.Table, schema="public"):
            bad_preserved_attr_id: pgd.Col[int] = pgd.pk()
            __preserved_constraints__ = ("ck_old",)

    with pytest.raises(pgd.errors.SchemaLintError, match=r"unlogged=True.*temporary tables"):

        class BadUnloggedTemp(pgd.Table, unlogged=True, temp=OnCommit.DROP):
            label: pgd.Col[str]

    with pytest.raises(pgd.errors.SchemaLintError, match=r"unlogged=True.*PartitionBy"):

        class BadUnloggedPart(pgd.Table, schema="public", unlogged=True):
            bad_unlogged_part_id: pgd.Col[int] = pgd.pk()
            part_k: pgd.Col[int] = pgd.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
                return (pgd.PartitionBy.list(cls.part_k),)

    with pytest.raises(pgd.errors.SchemaLintError, match=r"pg\.created_at\(\) requires"):

        class BadCreatedAt(pgd.Table, schema="public"):
            bad_created_at_id: pgd.Col[int] = pgd.pk()
            created_at: pgd.Col[str] = pgd.created_at()

    with pytest.raises(TypeError, match=r"temp must be a OnCommit"):

        class BadTempMode(pgd.Table, temp=True):
            label: pgd.Col[str]

    with pytest.raises(TypeError, match="bool or UniqueNulls"):
        pgd.Index(Region.code, unique="distinct")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="bool or UniqueNulls"):
        pgd.logical_fk(Region, unique="distinct")  # ty: ignore[invalid-argument-type]
    assert pgd.logical_fk(LegacyCustomer, unique=UniqueNulls.DISTINCT).nulls is UniqueNulls.DISTINCT


def test_case_pg_type_inference_and_geom_containment() -> None:
    box_expr = pgd.cast(pgd.lit("((10,10),(0,0))"), Box)
    case_box = pgd.case((Region.region_id > 0, box_expr), else_=None)
    assert case_box._pg_type == "box"
    compiled_box = pgd.compile(pgd.select(Region).where(case_box.contains(Point(5, 5))))
    assert "cast($4 AS point)" in compiled_box.sql
    assert compiled_box.param_types == ("BIGINT", "TEXT", "box", "point")

    pt_expr = pgd.cast(pgd.lit("(5,5)"), Point)
    case_pt = pgd.case((Region.region_id > 0, pt_expr), else_=None)
    assert case_pt._pg_type == "point"
    compiled_pt = pgd.compile(
        pgd.select(Region).where(case_pt.contained_by(Box.from_bounds(0, 0, 10, 10)))
    )
    assert "cast($4 AS box)" in compiled_pt.sql
    assert compiled_pt.param_types == ("BIGINT", "TEXT", "point", "box")

    case_range = pgd.case((Booking.booking_id > 0, None), else_=Booking.stay)
    assert case_range._pg_type == "daterange"
    compiled_range = pgd.compile(pgd.select(Booking).where(case_range.contains(date(2026, 6, 15))))
    assert "@>" in compiled_range.sql
    assert compiled_range.param_types == ("BIGINT", "DATERANGE", "DATE")

    case_param = pgd.case((Region.region_id > 0, pgd.param("bx", Box)), else_=None)
    assert case_param._pg_type == "custom:box"
    assert (
        "cast($4 AS point)"
        in pgd.compile(pgd.select(Region).where(case_param.contains(pgd.param("pt", Point)))).sql
    )

    assert pgd.case((Region.region_id > 0, 1), else_=2)._pg_type is None
    assert pgd.case((Region.region_id > 0, 1))._pg_type is None
    assert pgd.case((Region.region_id > 0, 1), pg_type=Box)._pg_type == "box"


def test_sibling_pg_type_binding_for_none_in_coalesce_nullif_greatest_least_and_case() -> None:
    # Each multi-arg / conditional builder binds None with the sibling column's PG OID
    # and preserves O(1) ShapeHash parity with non-None scalar variables.
    for fn in (pgd.fn.coalesce, pgd.fn.nullif, pgd.fn.greatest, pgd.fn.least):
        expr_none = fn(None, Guest.peanut_points)
        expr_val = fn(42, Guest.peanut_points)
        assert expr_none._pg_type == "int8"
        c_none = pgd.compile(pgd.select(Guest).columns(expr_none))
        c_val = pgd.compile(pgd.select(Guest).columns(expr_val))
        assert c_none.params == (None,)
        assert c_none.param_types == ("BIGINT",)
        assert c_none.shape_hash == c_val.shape_hash

    c_case_bool = pgd.compile(
        pgd.select(Guest).columns(
            pgd.case((Guest.marketing_opt_in, None), else_=Guest.peanut_points)
        )
    )
    assert c_case_bool.params == (None,)
    assert c_case_bool.param_types == ("BIGINT",)

    c_case_none = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.guest_id == 1, None), else_=Guest.peanut_points))
    )
    c_case_val = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.guest_id == 1, 42), else_=Guest.peanut_points))
    )
    assert c_case_none.params == (1, None)
    assert c_case_none.param_types == ("BIGINT", "BIGINT")
    assert c_case_none.shape_hash == c_case_val.shape_hash

    # Non-integer sibling types (UUID, TIMESTAMPTZ) and scalar sibling inference
    assert pgd.compile(
        pgd.select(Guest).columns(pgd.fn.coalesce(None, Guest.public_id))
    ).param_types == ("UUID",)
    assert pgd.compile(
        pgd.select(Guest).columns(pgd.fn.coalesce(None, Guest.created_at))
    ).param_types == ("TIMESTAMPTZ",)
    assert pgd.compile(pgd.select_expr(pgd.fn.coalesce(None, 42))).param_types == (
        "BIGINT",
        "BIGINT",
    )
    assert pgd.compile(
        pgd.select(Guest).columns(pgd.fn.coalesce(None, None, Guest.peanut_points))
    ).param_types == ("BIGINT", "BIGINT")

    # All-None and untyped-expression fallbacks bind as TEXT
    for fn in (pgd.fn.coalesce, pgd.fn.nullif, pgd.fn.greatest, pgd.fn.least):
        c_all_none = pgd.compile(pgd.select_expr(fn(None, None)))
        assert c_all_none.params == (None, None)
        assert c_all_none.param_types == ("TEXT", "TEXT")
    assert pgd.compile(
        pgd.select(Guest).columns(pgd.fn.coalesce(None, pgd.func("abs", Guest.peanut_points)))
    ).param_types == ("TEXT",)
    c_case_all_none = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.marketing_opt_in, None), else_=None))
    )
    assert c_case_all_none.param_types == ("TEXT", "TEXT")
    c_case_no_else_none = pgd.compile(
        pgd.select(Guest).columns(pgd.case((Guest.marketing_opt_in, None)))
    )
    assert c_case_no_else_none.param_types == ("TEXT",)


def test_server_default_array_literals_and_historical_table_roundtrip() -> None:
    valid_exprs = (
        "ARRAY['a', 'b']::text[]",
        "ARRAY[ARRAY[1, 2], ARRAY[3, 4]]::int[][]",
        "coalesce(ARRAY['a', 'b'], ARRAY[]::text[])",
        "ARRAY[(1, 2)]",
    )
    for sql_expr in valid_exprs:
        assert pgd.ServerDefault(sql=sql_expr).sql == sql_expr

    invalid_exprs = (
        "ARRAY['a', 'b'",
        "ARRAY['a']]",
        "ARRAY[(1]",
        "(ARRAY[1)",
        "ARRAY['a']::text[], evil text",
        "ARRAY['a']; DROP TABLE x",
    )
    for bad_expr in invalid_exprs:
        with pytest.raises(pgd.errors.SchemaLintError, match="ServerDefault requires"):
            pgd.ServerDefault(sql=bad_expr)

    snap = pgdm.TableSnapshot(
        schema="public",
        name="tagged_note",
        columns=(
            pgdm.ColumnSnapshot(
                name="tagged_note_id", pg_type="int8", primary_key=True, identity=True
            ),
            pgdm.ColumnSnapshot(
                name="tags", pg_type="text[]", default_sql="ARRAY['a', 'b']::text[]"
            ),
        ),
        excludes=(
            pgdm.ExcludeSnapshot(
                name="ex_tagged_note_id",
                using=IndexMethod.GIST,
                elements=(("tagged_note_id", "="),),
            ),
        ),
    )
    hist_cls = pgdm.historical_table(snap)
    assert hist_cls.__pg_columns__["tags"].default_sql == "ARRAY['a', 'b']::text[]"

    steps = pgdm.CreateTable(table=snap).compile_steps("public", online=False, is_new_table=True)
    assert len(steps) == 1
    assert steps[0].sql is not None
    assert "EXCLUDE USING gist" in steps[0].sql


def test_param_type_resolution_slot_binder_and_system_xid_cols() -> None:
    assert set(SYSTEM_XID_COLS) == {"xmin", "xmax"}

    p_prefs = pgd.param("prefs", ProfilePrefs)
    assert p_prefs.pg_type == "jsonb"
    prefs_binder = p_prefs._slot_binder()
    assert prefs_binder is not None
    assert prefs_binder.bind(ProfilePrefs(theme="dark")) == (
        b'{"theme":"dark","alerts":true,"tags":[]}'
    )
    assert p_prefs == pgd.param("prefs", ProfilePrefs)

    p_audit = pgd.param("audit", AuditTag)
    assert p_audit.pg_type == "jsonb"
    audit_binder = p_audit._slot_binder()
    assert audit_binder is not None
    assert audit_binder.bind(AuditTag(source="cli", score=5)) == b'{"source":"cli","score":5}'

    p_event = pgd.param("ev", EventPayload)
    assert p_event.pg_type == "jsonb"

    p_opt = pgd.param("opt", ProfilePrefs | None)
    assert p_opt.pg_type == "jsonb"
    opt_binder = p_opt._slot_binder()
    assert opt_binder is not None
    assert opt_binder.bind(None) is None

    p_explicit = pgd.param("raw", str, pg_type="citext")
    assert p_explicit.pg_type == "citext"
    assert p_explicit._slot_binder() is None

    p_explicit_email = pgd.param("e_txt", Email, pg_type="text")
    assert p_explicit_email.pg_type == "text"
    explicit_email_binder = p_explicit_email._slot_binder()
    assert explicit_email_binder is not None
    assert explicit_email_binder.bind("UPPER@HERD.ORG") == "upper@herd.org"

    p_explicit_unknown = pgd.param("custom", object, pg_type="text")
    assert p_explicit_unknown.pg_type == "text"
    assert p_explicit_unknown._slot_binder() is None

    p_pts = pgd.param("pts", list[Point])
    assert p_pts.pg_type == "custom:point[]"
    pts_binder = p_pts._slot_binder()
    assert pts_binder is not None
    assert pts_binder.elementwise is False
    assert pts_binder.bind([Point(1, 2), None]) == ["(1.0,2.0)", None]

    p_emails = pgd.param("es", list[Email])
    assert p_emails.pg_type == "text[]"
    es_binder = p_emails._slot_binder()
    assert es_binder is not None
    assert es_binder.elementwise is False
    assert es_binder.bind(["ALICE@HERD.ORG", None, "BOB@HERD.ORG"]) == [
        "alice@herd.org",
        None,
        "bob@herd.org",
    ]
    for bad_seq in ("not-a-list", b"bytes", 123):
        with pytest.raises(TypeError, match="Array parameter expects a list or tuple"):
            es_binder.bind(bad_seq)

    assert isinstance(es_binder, SlotBinder)

    with pytest.raises(TypeError, match="Unsupported Python type"):
        pgd.param("bad", object)
    with pytest.raises(pgd.errors.SchemaLintError):
        pgd.param("bad_dict", dict[str, str])

    # Expr.in_any subquery recompile path + typed param binder propagation
    sub_flag = pgd.exists(pgd.select(Guest))
    in_sub = sub_flag.in_any(pgd.param("flags", list[bool]))
    assert pgd.compile(pgd.select_expr(in_sub), search_path="ops").sql
    in_expr = pgd.fn.coalesce(Guest.email, "a@b.c").in_any(pgd.param("es", list[Email]))
    assert len(in_expr._slot_binders) == 1

    # SlotBinder.from_col: scalar TypeDecorator, list[TypeDecorator], list[Point], plain col
    emails_col: pgd.Col[list[Email]] = pgd.Col(
        name="emails",
        resolved=resolve_pg_type(list[Email], col_origin=pgd.Col),
        owner=Guest,
        spec=_DEFAULTS_MOD._FieldSpec(),
    )
    pts_col: pgd.Col[list[Point]] = pgd.Col(
        name="pts",
        resolved=resolve_pg_type(list[Point], col_origin=pgd.Col),
        owner=Guest,
        spec=_DEFAULTS_MOD._FieldSpec(),
    )
    b_emails = SlotBinder.from_col(emails_col)
    b_pts = SlotBinder.from_col(pts_col)
    b_scalar = SlotBinder.from_col(Guest.email)
    assert b_emails is not None
    assert b_emails.elementwise is False
    assert b_emails.bind(["A@B.COM", None]) == ["a@b.com", None]
    assert b_pts is not None
    assert b_pts.elementwise is False
    assert b_pts.bind([Point(1, 2)]) == ["(1.0,2.0)"]
    assert b_scalar is not None
    assert b_scalar.elementwise is False
    assert SlotBinder.from_col(Guest.guest_id) is None
    from pgdorm import typing as pgt

    eq_emails = emails_col == pgt.UntypedParamRef(name="es")
    assert len(eq_emails._slot_binders) == 1
    assert eq_emails._slot_binders[0][1].elementwise is False
    # Elementwise SlotBinder directly still rejects non-sequence values cleanly.
    raw_elem = SlotBinder(type_decorator=Guest.email.type_decorator, is_array=True)
    assert raw_elem.elementwise is True
    with pytest.raises(TypeError, match="Prepared array parameter expects a sequence"):
        raw_elem.bind("not-a-list")
    # bind_expr_node binds bare unbound ParamNode as well as LitNode.
    expr_ops = importlib.import_module("pgdorm.model._expr._expr_ops")
    ast_mod = importlib.import_module("pgdorm.model._expr._ast")
    bound_pn, pn_binders = expr_ops.bind_expr_node(
        ast_mod.ParamNode(name="e", pg_type="text", binder=None), b_scalar
    )
    assert isinstance(bound_pn, ast_mod.ParamNode)
    assert bound_pn.binder is b_scalar
    assert pn_binders == (("e", b_scalar),)


def test_server_default_rejected_in_queries_and_default_exprs_compile() -> None:
    # current_date(), uuidv4(), uuidv7() work both as SQL Expr and as column defaults
    q = pgd.compile(
        pgd.select_expr(pgd.fn.current_date(), pgd.uuidv4(), pgd.uuidv7(), pgd.fn.now())
    )
    assert "CURRENT_DATE" in q.sql
    assert "gen_random_uuid()" in q.sql
    assert "uuidv7()" in q.sql
    assert "now()" in q.sql
    assert pgd.fn.current_date()._pg_type == "date"
    assert pgd.uuidv4()._pg_type == "uuid"
    assert pgd.uuidv7()._pg_type == "uuid"
    # Bare ServerDefault is rejected immediately at query build time in every expression position
    sd: Any = pgd.ServerDefault(sql="CURRENT_DATE")
    expr_ops = importlib.import_module("pgdorm.model._expr._expr_ops")
    for bad_call in (
        lambda: Guest.first_name == sd,
        lambda: Guest.first_name != sd,
        lambda: Guest.first_name < sd,
        lambda: Guest.first_name.between(sd, "z"),
        lambda: Guest.first_name.is_distinct_from(sd),
        lambda: pgd.lit(sd),
        lambda: pgd.cast(sd, str),
        lambda: pgd.case((Guest.peanut_points > 0, sd), else_="x"),
        lambda: pgd.func("coalesce", sd, "x"),
        lambda: pgd.fn.coalesce(Guest.first_name, sd),
        lambda: pgd.fn.string_agg(Guest.first_name, sd),
        lambda: expr_ops._literal_to_node(sd, expected_pg_type="text", col_binder=None),
    ):
        with pytest.raises(TypeError, match="ServerDefault is only valid as a column DEFAULT"):
            bad_call()


def test_range_bounds_case_fold_guards_str_ann_and_infix_typeforms() -> None:
    types_mod = importlib.import_module("pgdorm.model._expr._types")
    is_range_pg_type = types_mod.is_range_pg_type
    range_element_pg_type = types_mod.range_element_pg_type

    # All 6 single range types + all 6 multirange types + custom:-prefixed multiranges
    for pg_t, elem in (
        ("int4range", "int4"),
        ("int8range", "int8"),
        ("numrange", "numeric"),
        ("tsrange", "timestamp"),
        ("tstzrange", "timestamptz"),
        ("daterange", "date"),
        ("int4multirange", "int4"),
        ("int8multirange", "int8"),
        ("nummultirange", "numeric"),
        ("tsmultirange", "timestamp"),
        ("tstzmultirange", "timestamptz"),
        ("datemultirange", "date"),
        ("custom:datemultirange", "date"),
    ):
        assert is_range_pg_type(pg_t) is True
        assert range_element_pg_type(pg_t) == elem
    assert is_range_pg_type("text") is False
    assert range_element_pg_type("text") is None

    # .lower_bound() / .upper_bound() on range & multirange vs rejected on non-range
    lo = Booking.stay.lower_bound()
    hi = Booking.stay.upper_bound()
    assert (lo._pg_type, hi._pg_type) == ("date", "date")
    mr_expr = pgd.lit([pgd.types.Range(1, 3)], pg_type="int4multirange")
    assert mr_expr.lower_bound()._pg_type == "int4"
    assert mr_expr.upper_bound()._pg_type == "int4"
    with pytest.raises(TypeError, match=r"\.lower_bound\(\) requires a PostgreSQL range"):
        Guest.first_name.lower_bound()  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match=r"\.upper_bound\(\) requires a PostgreSQL range"):
        pgd.func("mystery").upper_bound()  # ty: ignore[no-matching-overload]

    # fn.lower() / fn.upper() reject range/multirange (with bound hint), non-text, and non-Expr
    with pytest.raises(TypeError, match=r"use expr\.lower_bound\(\)"):
        pgd.fn.lower(Booking.stay)  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match=r"use expr\.upper_bound\(\)"):
        pgd.fn.upper(mr_expr)  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="requires a text/string expression"):
        pgd.fn.lower(Guest.peanut_points)  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="expects a text Expr or Col"):
        pgd.fn.upper("raw")  # ty: ignore[no-matching-overload]
    # Untyped Expr passes through fn.lower/upper cleanly
    assert pgd.fn.lower(pgd.func("mystery"))._pg_type == "text"  # ty: ignore[no-matching-overload]

    # Stringified annotation gives a clear PEP 649 / __future__ annotations error
    for str_ann in ("Col[int]", pgd.Col["int"], list["int"]):
        with pytest.raises(TypeError, match=r"from __future__ import annotations.*3\.14\+"):
            resolve_pg_type(str_ann, col_origin=pgd.Col)

    # InfixOp accepts TypeForms (generic, union, Annotated, TypeAliasType, bare list)
    op_mr = pgd.InfixOp("-", returns=list[pgd.types.Range[date]])
    op_opt = pgd.InfixOp("+", returns=int | None)
    op_ann = pgd.InfixOp("||", returns=Annotated[str, pgd.types.CustomType("ltree")])
    op_bare = pgd.InfixOp("||", returns=list)
    assert Booking.stay.op(op_mr, Booking.stay)._pg_type == "daterange[]"
    assert Guest.peanut_points.op(op_opt, 1)._pg_type == "int8"
    assert Guest.first_name.op(op_ann, "a")._pg_type == "custom:ltree"
    assert Guest.first_name.op(op_bare, "a")._pg_type is None
    with pytest.raises(TypeError, match="InfixOp returns= must be a Python type"):
        pgd.InfixOp("+", returns="int")
