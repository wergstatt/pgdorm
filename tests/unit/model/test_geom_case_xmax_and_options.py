"""Unit tests for native geometric codecs, `case` NULL handling, `xmax`, and FK/Table options."""

import importlib
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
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

    with pytest.raises(TypeError, match=r"Box corners must be pg\.Point"):
        Box((1, 2), Point(0, 0))  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match=r"Box corners must be pg\.Point"):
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
    with pytest.raises(TypeError, match=r"Expected pg\.Point"):
        pt_codec.process_bind_param("(1,2)")
    with pytest.raises(TypeError, match="Expected PostgreSQL point text"):
        pt_codec.process_result_value(123)

    assert bx_codec.process_bind_param(box) == "((10.0,20.0),(0.0,-5.0))"
    assert bx_codec.process_result_value(box) is box
    assert bx_codec.process_result_value("(10,20),(0,-5)") == box
    with pytest.raises(TypeError, match=r"Expected pg\.Box"):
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

    res_pt = resolve_pg_type(Point, col_origin=pg.Col)
    res_bx = resolve_pg_type(Box, col_origin=pg.Col)
    res_pts = resolve_pg_type(list[Point], col_origin=pg.Col)
    res_bxs = resolve_pg_type(list[Box], col_origin=pg.Col)
    res_nested = resolve_pg_type(list[list[Point]], col_origin=pg.Col)
    assert res_pt.pg_type == "custom:point"
    assert res_bx.pg_type == "custom:box"
    assert res_pts.pg_type == "custom:point[]"
    assert res_pts.type_decorator is pt_arr_codec
    assert res_bxs.pg_type == "custom:box[]"
    assert res_bxs.type_decorator is bx_arr_codec
    assert res_nested.pg_type == "custom:point[][]"
    with pytest.raises(TypeError, match="Unsupported PostgreSQL Range element type"):
        resolve_pg_type(Range[str], col_origin=pg.Col)


def test_case_null_emission_func_options_and_subquery_recompile() -> None:
    q_else_null = pg.compile(
        pg.select(Guest).columns(pg.case((Guest.marketing_opt_in, pg.now()), else_=None))
    )
    assert "CASE WHEN" in q_else_null.sql
    assert "THEN now() ELSE NULL END" in q_else_null.sql
    assert q_else_null.params == ()

    q_then_null = pg.compile(
        pg.select(Guest).columns(pg.case((Guest.marketing_opt_in, None), else_=pg.now()))
    )
    assert "THEN NULL ELSE now() END" in q_then_null.sql
    assert q_then_null.params == ()

    q_no_else = pg.compile(pg.select(Guest).columns(pg.case((Guest.marketing_opt_in, 1))))
    assert "ELSE" not in q_no_else.sql

    with pytest.raises(ValueError, match="at least one"):
        pg.case()

    # Subquery carrier inside pg.case, build_func_expr, between, and .alias()
    sub = pg.exists(pg.select(Room).where(Room.dormitory_id == Guest.guest_id))
    case_sub = pg.case((sub, pg.now()), else_=None)
    assert "ELSE NULL END" in pg.compile(pg.select(Guest).columns(case_sub.alias("flag"))).sql

    fn_sub = build_func_expr(
        "coalesce",
        (sub, True),
        options=FuncCallOptions(pg_type="bool", filter_expr=sub),
    )
    assert fn_sub.alias("co").name == "co"
    assert "coalesce(" in pg.compile(pg.select(Guest).columns(fn_sub)).sql

    fn_plain = build_func_expr(
        "lower", (Guest.first_name,), options=FuncCallOptions(pg_type="text")
    )
    assert "lower(" in pg.compile(pg.select(Guest).columns(fn_plain)).sql

    between_sub = sub.between(False, True)
    assert "BETWEEN" in pg.compile(pg.select(Guest).where(between_sub)).sql
    assert between_sub._rust_for_search_path("ops") is not None

    with pytest.raises(ValueError, match="Invalid SQL function name"):
        build_func_expr("bad;name", ())
    with pytest.raises(pg.QueryBuildError, match="at least two arguments"):
        pg.coalesce(Guest.first_name)
    assert pg.greatest(1, 2)._pg_type is None
    assert Guest.first_name.alias("fn").name == "fn"
    named_col = NamedExpr(Guest.first_name._rust_col(), col_ref=("guest", "first_name"))
    assert named_col.name == "first_name"
    assert repr(pg.UNSET) == "UNSET"
    assert "NOT BETWEEN" in pg.compile(pg.select(Guest).where(Guest.guest_id.not_between(1, 5))).sql
    assert (
        "IS NOT TRUE"
        in pg.compile(pg.select(Guest).where(Guest.marketing_opt_in.is_not_true())).sql
    )
    assert (
        "IS NOT FALSE"
        in pg.compile(pg.select(Guest).where(Guest.marketing_opt_in.is_not_false())).sql
    )
    assert pg.rows_between((1, FrameOffsetDir.PRECEDING)).end is None
    assert (
        pg.groups_between((0, FrameOffsetDir.PRECEDING), FrameBoundKind.CURRENT_ROW).end
        is FrameBoundKind.CURRENT_ROW
    )
    with pytest.raises(ValueError, match="arity mismatch"):
        _ = pg.tuple_(Guest.guest_id, Guest.first_name) == (1,)
    with pytest.raises(TypeError, match="aggregate or window"):
        _ = (Guest.guest_id + 1).over()
    with pytest.raises(TypeError, match=r"typed pg\.WindowFrame"):
        _ = pg.count().over(frame="ROWS")  # ty: ignore[invalid-argument-type]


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
    compiled = pg.compile(
        pg.select(g_alias).columns((xm_a == 0).alias("created"), xn_a.alias("ver"))
    )
    assert "g.xmax = $1 AS created" in compiled.sql
    assert "g.xmin AS ver" in compiled.sql

    assert hash(Guest.guest_id) == object.__hash__(Guest.guest_id)
    assert (
        "= ANY($1)"
        in pg.compile(pg.select(Guest).where(Guest.guest_id.in_any(pg.param("ids", list[int])))).sql
    )
    assert Guest.first_name.to(pg.UNSET).value is pg.UNSET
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
        pg.fk(Region, on_delete=OnDelete.CASCADE, options=bad_opts)
    with pytest.raises(TypeError, match=r"options must be a pg\.FkOptions instance"):
        pg.self_fk(on_delete=OnDelete.SET_NULL, options=bad_opts)

    with pytest.raises(pg.SchemaLintError, match="Cannot combine ServerDefault"):
        pg.jsonb(
            default=pg.ServerDefault(sql="'{}'::jsonb", client_factory=ProfilePrefs),
            default_factory=ProfilePrefs,
        )

    assert pg.current_date().sql == "CURRENT_DATE"
    assert pg.uuidv4().sql == "gen_random_uuid()"
    assert pg.uuidv4(client_generated=True).client_factory is not None
    assert pg.uuidv7().sql == "uuidv7()"
    assert pg.uuidv7(client_generated=True).client_factory is not None
    assert isinstance(pg.new_uuidv7(), UUID)
    assert pg.ServerDefault(sql="coalesce(a, (1 + 2))").sql == "coalesce(a, (1 + 2))"
    assert _DEFAULTS_MOD.scalar_default_sql(1.5, "float8") == "1.5"
    assert _DEFAULTS_MOD.scalar_default_sql([], "text[]") == "'{}'"
    with pytest.raises(ValueError, match="finite Decimal"):
        _DEFAULTS_MOD.scalar_default_sql(Decimal("NaN"), "numeric")
    with pytest.raises(ValueError, match="finite float"):
        _DEFAULTS_MOD.scalar_default_sql(float("inf"), "float8")
    fin = _DEFAULTS_MOD.finalize_field_defaults(_DEFAULTS_MOD._FieldSpec(default=[]), "text[]")
    assert fin.default is pg.UNSET
    assert fin.default_factory is not None
    assert fin.default_factory() == []
    assert fin.default_sql == "'{}'"

    assert pg.Table.__preserved_constraints__() == ()

    with pytest.raises(pg.SchemaLintError, match=r"__preserved_constraints__.*non-empty str"):

        class BadPreservedEntry(pg.Table, schema="public"):
            bad_preserved_entry_id: pg.Col[int] = pg.pk()

            @classmethod
            def __preserved_constraints__(cls) -> tuple[str, ...]:
                return ("   ",)

    with pytest.raises(pg.SchemaLintError, match=r"must be declared as a .*@classmethod"):

        class BadPreservedAttr(pg.Table, schema="public"):
            bad_preserved_attr_id: pg.Col[int] = pg.pk()
            __preserved_constraints__ = ("ck_old",)

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*temporary tables"):

        class BadUnloggedTemp(pg.Table, unlogged=True, temp=OnCommit.DROP):
            label: pg.Col[str]

    with pytest.raises(pg.SchemaLintError, match=r"unlogged=True.*PartitionBy"):

        class BadUnloggedPart(pg.Table, schema="public", unlogged=True):
            bad_unlogged_part_id: pg.Col[int] = pg.pk()
            part_k: pg.Col[int] = pg.partition_key()

            @classmethod
            def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
                return (pg.PartitionBy.list(cls.part_k),)

    with pytest.raises(pg.SchemaLintError, match=r"pg\.created_at\(\) requires"):

        class BadCreatedAt(pg.Table, schema="public"):
            bad_created_at_id: pg.Col[int] = pg.pk()
            created_at: pg.Col[str] = pg.created_at()

    with pytest.raises(TypeError, match=r"temp must be a OnCommit"):

        class BadTempMode(pg.Table, temp=True):  # ty: ignore[invalid-argument-type]
            label: pg.Col[str]

    with pytest.raises(TypeError, match="bool or UniqueNulls"):
        pg.Index(Region.code, unique="distinct")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="bool or UniqueNulls"):
        pg.logical_fk(Region, unique="distinct")  # ty: ignore[invalid-argument-type]
    assert pg.logical_fk(LegacyCustomer, unique=UniqueNulls.DISTINCT).nulls is UniqueNulls.DISTINCT


def test_case_pg_type_inference_and_geom_containment() -> None:
    box_expr = pg.cast(pg.lit("((10,10),(0,0))"), Box)
    case_box = pg.case((Region.region_id > 0, box_expr), else_=None)
    assert case_box._pg_type == "box"
    compiled_box = pg.compile(pg.select(Region).where(case_box.contains(Point(5, 5))))
    assert "cast($3 AS point)" in compiled_box.sql

    pt_expr = pg.cast(pg.lit("(5,5)"), Point)
    case_pt = pg.case((Region.region_id > 0, pt_expr), else_=None)
    assert case_pt._pg_type == "point"
    compiled_pt = pg.compile(
        pg.select(Region).where(case_pt.contained_by(Box.from_bounds(0, 0, 10, 10)))
    )
    assert "cast($3 AS box)" in compiled_pt.sql

    case_range = pg.case((Booking.booking_id > 0, None), else_=Booking.stay)
    assert case_range._pg_type == "daterange"
    compiled_range = pg.compile(pg.select(Booking).where(case_range.contains(date(2026, 6, 15))))
    assert "@>" in compiled_range.sql

    case_param = pg.case((Region.region_id > 0, pg.param("bx", Box)), else_=None)
    assert case_param._pg_type == "custom:box"
    assert (
        "cast($3 AS point)"
        in pg.compile(pg.select(Region).where(case_param.contains(pg.param("pt", Point)))).sql
    )

    assert pg.case((Region.region_id > 0, 1), else_=2)._pg_type is None
    assert pg.case((Region.region_id > 0, 1))._pg_type is None
    assert pg.case((Region.region_id > 0, 1), pg_type=Box)._pg_type == "box"


def test_server_default_array_literals_and_historical_table_roundtrip() -> None:
    valid_exprs = (
        "ARRAY['a', 'b']::text[]",
        "ARRAY[ARRAY[1, 2], ARRAY[3, 4]]::int[][]",
        "coalesce(ARRAY['a', 'b'], ARRAY[]::text[])",
        "ARRAY[(1, 2)]",
    )
    for sql_expr in valid_exprs:
        assert pg.ServerDefault(sql=sql_expr).sql == sql_expr

    invalid_exprs = (
        "ARRAY['a', 'b'",
        "ARRAY['a']]",
        "ARRAY[(1]",
        "(ARRAY[1)",
        "ARRAY['a']::text[], evil text",
        "ARRAY['a']; DROP TABLE x",
    )
    for bad_expr in invalid_exprs:
        with pytest.raises(pg.SchemaLintError, match="ServerDefault requires"):
            pg.ServerDefault(sql=bad_expr)

    snap = pgm.TableSnapshot(
        schema="public",
        name="tagged_note",
        columns=(
            pgm.ColumnSnapshot(
                name="tagged_note_id", pg_type="int8", primary_key=True, identity=True
            ),
            pgm.ColumnSnapshot(
                name="tags", pg_type="text[]", default_sql="ARRAY['a', 'b']::text[]"
            ),
        ),
        excludes=(
            pgm.ExcludeSnapshot(
                name="ex_tagged_note_id",
                using=IndexMethod.GIST,
                elements=(("tagged_note_id", "="),),
            ),
        ),
    )
    hist_cls = pgm.historical_table(snap)
    assert hist_cls.__pg_columns__["tags"].default_sql == "ARRAY['a', 'b']::text[]"

    op_base_mod = importlib.import_module("pgdorm.migrate._plan._op_base")
    ctx = op_base_mod.CompileContext(
        schema="public", online=False, is_new_table=True, op_hazards=()
    )
    steps = pgm.CreateTable(table=snap).compile_steps(ctx)
    assert len(steps) == 1
    assert steps[0].sql is not None
    assert "EXCLUDE USING gist" in steps[0].sql


def test_param_type_resolution_slot_binder_and_system_xid_cols() -> None:
    assert set(SYSTEM_XID_COLS) == {"xmin", "xmax"}

    p_prefs = pg.param("prefs", ProfilePrefs)
    assert p_prefs.pg_type == "jsonb"
    prefs_binder = p_prefs._slot_binder()
    assert prefs_binder is not None
    assert prefs_binder.bind(ProfilePrefs(theme="dark")) == {
        "theme": "dark",
        "alerts": True,
        "tags": [],
    }
    assert p_prefs == pg.param("prefs", ProfilePrefs)

    p_audit = pg.param("audit", AuditTag)
    assert p_audit.pg_type == "jsonb"
    audit_binder = p_audit._slot_binder()
    assert audit_binder is not None
    assert audit_binder.bind(AuditTag(source="cli", score=5)) == {
        "source": "cli",
        "score": 5,
    }

    p_event = pg.param("ev", EventPayload)
    assert p_event.pg_type == "jsonb"

    p_opt = pg.param("opt", ProfilePrefs | None)
    assert p_opt.pg_type == "jsonb"
    opt_binder = p_opt._slot_binder()
    assert opt_binder is not None
    assert opt_binder.bind(None) is None

    p_explicit = pg.param("raw", str, pg_type="citext")
    assert p_explicit.pg_type == "citext"
    assert p_explicit._slot_binder() is None

    p_explicit_email = pg.param("e_txt", Email, pg_type="text")
    assert p_explicit_email.pg_type == "text"
    explicit_email_binder = p_explicit_email._slot_binder()
    assert explicit_email_binder is not None
    assert explicit_email_binder.bind("UPPER@HERD.ORG") == "upper@herd.org"

    p_explicit_unknown = pg.param("custom", object, pg_type="text")
    assert p_explicit_unknown.pg_type == "text"
    assert p_explicit_unknown._slot_binder() is None

    p_pts = pg.param("pts", list[Point])
    assert p_pts.pg_type == "custom:point[]"
    pts_binder = p_pts._slot_binder()
    assert pts_binder is not None
    assert pts_binder.elementwise is False
    assert pts_binder.bind([Point(1, 2), None]) == ["(1.0,2.0)", None]

    p_emails = pg.param("es", list[Email])
    assert p_emails.pg_type == "text[]"
    es_binder = p_emails._slot_binder()
    assert es_binder is not None
    assert es_binder.elementwise is True
    assert es_binder.bind(["ALICE@HERD.ORG", None, "BOB@HERD.ORG"]) == [
        "alice@herd.org",
        None,
        "bob@herd.org",
    ]
    for bad_seq in ("not-a-list", b"bytes", 123):
        with pytest.raises(TypeError, match="Prepared array parameter expects a sequence"):
            es_binder.bind(bad_seq)

    assert isinstance(es_binder, SlotBinder)

    with pytest.raises(TypeError, match="Unsupported Python type"):
        pg.param("bad", object)
    with pytest.raises(pg.SchemaLintError):
        pg.param("bad_dict", dict[str, str])

    # Expr.in_any subquery recompile path + typed param binder propagation
    sub_flag = pg.exists(pg.select(Guest))
    in_sub = sub_flag.in_any(pg.param("flags", list[bool]))
    assert in_sub._rust_for_search_path("ops") is not None
    in_expr = pg.coalesce(Guest.email, "a@b.c").in_any(pg.param("es", list[Email]))
    assert len(in_expr._slot_binders) == 1

    # SlotBinder.from_col: scalar TypeDecorator, list[TypeDecorator], list[Point], plain col
    emails_col: pg.Col[list[Email]] = pg.Col(
        name="emails",
        resolved=resolve_pg_type(list[Email], col_origin=pg.Col),
        owner=Guest,
        spec=_DEFAULTS_MOD._FieldSpec(),
    )
    pts_col: pg.Col[list[Point]] = pg.Col(
        name="pts",
        resolved=resolve_pg_type(list[Point], col_origin=pg.Col),
        owner=Guest,
        spec=_DEFAULTS_MOD._FieldSpec(),
    )
    b_emails = SlotBinder.from_col(emails_col)
    b_pts = SlotBinder.from_col(pts_col)
    b_scalar = SlotBinder.from_col(Guest.email)
    assert b_emails is not None
    assert b_emails.elementwise is True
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
    assert eq_emails._slot_binders[0][1].elementwise is True
