"""Edge-case unit tests for bind coercion, SqlWriter, PreparedQuery, CompiledQuery, row extract."""

import importlib
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from ipaddress import IPv4Address
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits
from pgdorm.model import (
    ColNode,
    EncodedJsonBytes,
    ExprNode,
    InAnyNode,
    LitNode,
    ParamNode,
    QueryBuildError,
    Range,
    UnaryOpNode,
    UnsetType,
    UntypedParamRef,
    WindowFrame,
)
from tests.test_support.dorm import Booking, Dormitory, Guest, Region, Room

_bind_mod = importlib.import_module("pgdorm.query._compile._bind")
_writer_mod = importlib.import_module("pgdorm.query._compile._writer")
_prepare_mod = importlib.import_module("pgdorm.query._compile._prepare")
_compiled_mod = importlib.import_module("pgdorm.query._compile._compiled")
_compile_mod = importlib.import_module("pgdorm.query._compile._compile")
_row_extract_mod = importlib.import_module("pgdorm.query._compile._row_extract")


class _SampleEnum(IntEnum):
    ONE = 1


class _IntSub(int):
    pass


class _BytesHolder:
    def __init__(self, raw: bytes) -> None:
        self.bytes = raw


class _MiniModel(BaseModel):
    label: str


class _CallableBuilder:
    def __call__(self, gid: int) -> pgd.query.Select[Guest]:
        return pgd.select(Guest).where(Guest.guest_id == gid)


class _UnknownExprNode(ExprNode):
    pass


def test_bind_infer_pg_type_from_value_all_branches() -> None:
    infer = _bind_mod.infer_pg_type_from_value
    cases: list[tuple[object, str]] = [
        (None, "text"),
        (_SampleEnum.ONE, "int8"),
        (datetime(2026, 1, 1, tzinfo=UTC), "timestamptz"),
        (datetime(2026, 1, 1), "timestamp"),
        (Range(datetime(2026, 1, 1, tzinfo=UTC), None), "tstzrange"),
        (Range(None, datetime(2026, 1, 1)), "tsrange"),
        (Range(date(2026, 1, 1), date(2026, 1, 2)), "daterange"),
        (Range(Decimal("1.0"), Decimal("2.0")), "numrange"),
        (Range(1, 5), "int8range"),
        (Range(None, None), "int8range"),
        ({"k": "v"}, "jsonb"),
        ([None, 1], "int8[]"),
        ([[1, 2]], "int8[]"),
        ([None, None], "text[]"),
        ((), "text[]"),
        (_IntSub(7), "int8"),
        (object(), "text"),
    ]
    for val, expected in cases:
        assert infer(val) == expected


@pytest.mark.parametrize(
    ("value", "pg_type", "exc", "match"),
    [
        (_BytesHolder(b"short"), "uuid", TypeError, "16 bytes"),
        (123, "uuid", TypeError, r"expected uuid\.UUID"),
        ("true", "bool", TypeError, "expected bool"),
        (True, "float8", TypeError, "expected float"),
        (True, "numeric", TypeError, "expected Decimal"),
        (time(12, 0, tzinfo=UTC), "time", TypeError, r"naive datetime\.time"),
        (datetime(2026, 1, 1), "timestamptz", TypeError, "timezone-aware datetime"),
        (123, "inet", TypeError, "network address"),
        (("a", 1), "record", TypeError, "RECORD"),
        (b"not valid json \xff", "jsonb", TypeError, ""),
        (object(), "jsonb", TypeError, ""),
        (True, "xid", TypeError, "boolean value"),
        ("42", "xid", TypeError, "expected int"),
        (-1, "xid", OverflowError, "too small"),
        (1 << 32, "xid", OverflowError, "too large"),
        (123, "pg_lsn", TypeError, "expected str"),
        ("no_slash", "pg_lsn", ValueError, "invalid pg_lsn"),
        ("ZZ/1", "pg_lsn", ValueError, "invalid pg_lsn"),
        ("100000000/1", "pg_lsn", ValueError, "out of range"),
        ("-1/1", "pg_lsn", ValueError, "out of range"),
        ([1, 2], "tid", TypeError, "expected 2-tuple"),
        ((1,), "tid", ValueError, "exactly 2 elements"),
        ((True, 1), "tid", TypeError, "boolean values"),
        (("a", 1), "tid", TypeError, "must be integers"),
        ((1 << 32, 0), "tid", OverflowError, "out of range"),
        ((0, 1 << 16), "tid", OverflowError, "out of range"),
    ],
)
def test_bind_coerce_errors(
    value: object, pg_type: str, exc: type[BaseException], match: str
) -> None:
    with pytest.raises(exc, match=match or None):
        _bind_mod.coerce_bind_value(value, pg_type)


def test_bind_coerce_valid_and_writer_edge_cases() -> None:
    coerce = _bind_mod.coerce_bind_value
    u = UUID("12345678-1234-5678-1234-567812345678")
    assert coerce(_BytesHolder(u.bytes), "uuid")[0] == u
    assert coerce(IPv4Address("127.0.0.1"), "inet")[0] == IPv4Address("127.0.0.1")
    assert coerce({"a": 1}, "jsonb")[0] == {"a": 1}
    assert coerce(EncodedJsonBytes(b'{"a":1}'), "jsonb")[0] == b'{"a":1}'
    assert _writer_mod.format_inline_lit(EncodedJsonBytes(b'{"a":1}')) == "'{\"a\":1}'::jsonb"
    assert coerce(_MiniModel(label="ok"), "jsonb")[0] == {"label": "ok"}
    assert (coerce(42, "oid")[0], coerce(42, "xid8")[0]) == (42, 42)
    assert coerce("0/16b3748", "pg_lsn")[0] == "0/16B3748"
    assert coerce((10, 2), "tid")[0] == (10, 2)

    SqlWriter = _writer_mod.SqlWriter
    w = SqlWriter(inline_literals=True)
    for val, out in [
        (None, "NULL"),
        (True, "TRUE"),
        (False, "FALSE"),
        (42, "42"),
        (Decimal("3.5"), "3.5"),
        ("it's", "'it''s'"),
    ]:
        assert w.bind_value(val, None) == out

    w2 = SqlWriter()
    assert (
        w2.render_expr(
            InAnyNode(
                left=ColNode(table=None, name="x", pg_type="int4"),
                right=ColNode(table=None, name="arr", pg_type=None),
                negated=False,
            )
        )
        == "x = ANY(arr)"
    )
    assert w2.render_expr(Guest.email.is_distinct_from("a@b.c")) == "email IS DISTINCT FROM $1"
    assert (
        w2.render_expr(Guest.email.is_not_distinct_from("a@b.c")) == "email IS NOT DISTINCT FROM $2"
    )
    assert w2.render_expr(LitNode(value=None, pg_type=None, is_null_lit=True)) == "NULL"
    assert w2.render_expr(LitNode(value="hi", pg_type="text", is_inline=True)) == "'hi'"
    with pytest.raises(ValueError, match="not valid in RLS policy"):
        SqlWriter(forbid_params=True).render_expr(ParamNode(name="p", pg_type="int4"))
    with pytest.raises(QueryBuildError, match="missing bind parameter"):
        SqlWriter(bound_values={"other": 1}).render_expr(ParamNode(name="p", pg_type="int4"))

    c_node = ColNode(table=None, name="n", pg_type="int4")
    neg = UnaryOpNode(op="-", operand=c_node)
    assert (
        w2.render_expr(neg),
        w2.render_expr(UnaryOpNode(op="-", operand=neg)),
        w2.render_expr(UnaryOpNode(op="~", operand=c_node)),
    ) == ("-n", "-(-n)", "~ n")
    render_m = importlib.import_module("pgdorm.model._expr._render")
    with pytest.raises(QueryBuildError, match="Invalid window frame bound"):
        render_m._format_frame_bound(w2, "bad")
    assert "PRECEDING AND" in w2.write_window_frame(
        WindowFrame(
            units=FrameUnits.RANGE,
            start=(timedelta(days=1), FrameOffsetDir.PRECEDING),
            end=(Decimal("2.5"), FrameOffsetDir.FOLLOWING),
        )
    )
    assert "PRECEDING" in render_m._format_frame_bound(w2, (1.5, FrameOffsetDir.PRECEDING))
    assert (
        render_m._format_frame_bound(w2, ("1 day", FrameOffsetDir.FOLLOWING)) == "1 day FOLLOWING"
    )
    assert (
        w2.write_window_frame(
            WindowFrame(units=FrameUnits.ROWS, start=FrameBoundKind.CURRENT_ROW, end=None)
        )
        == "ROWS CURRENT ROW"
    )
    assert isinstance(_writer_mod.unwrap_expr_node(pgd.param("k", int)), ParamNode)
    assert isinstance(_writer_mod.unwrap_expr_node(UntypedParamRef(name="u")), ParamNode)
    with pytest.raises(TypeError, match="Unsupported ExprNode"):
        w2.render_expr(_UnknownExprNode())


def test_prepare_compiled_and_row_extract_edge_cases() -> None:
    pq_obj = pgd.prepare(_CallableBuilder())
    assert pq_obj.param_names == ("gid",)
    assert pq_obj in _prepare_mod.registered_prepared_queries()
    assert _prepare_mod._find_external_frame(None) is None
    bq = pq_obj.bind(gid=1)
    assert bq._bound_hydrate_cls is Guest
    assert _compile_mod.compile_statement(pq_obj).sql == pq_obj.sql
    assert _compile_mod.compile_statement(bq).params == (1,)
    assert _compile_mod.hydration_target(pq_obj) is Guest
    with pytest.raises(QueryBuildError, match="unexpected bind parameter"):
        pgd.compile(pq_obj.bind(gid=1, extra=2))
    for i in range(66):
        pq_obj._template(search_path=f"s_{i}")
    assert len(pq_obj._cache) == _prepare_mod._CACHE_MAX
    for fn, match in [
        (lambda: pgd.prepare(lambda _x: "not a query"), "callable must return a query"),  # ty: ignore[no-matching-overload]
        (lambda: pgd.prepare(123), "expects a query or callable"),  # ty: ignore[no-matching-overload]
    ]:
        with pytest.raises(TypeError, match=match):
            fn()

    cq_dml = pgd.compile(
        pgd.delete(Booking).where(Booking.booking_id == 1).returning(Booking.booking_id)
    )
    assert "row_to_json" in cq_dml.wrap_server_json(single=True).sql
    assert "json_agg" in cq_dml.wrap_server_json(single=False).sql
    cq_tag = _compiled_mod.CompiledQuery(sql="SELECT 1", op_tag="custom_tag")
    assert "row_to_json" in cq_tag.wrap_server_json(single=True).sql
    cq_inc = _compiled_mod.CompiledQuery(
        sql="SELECT room_id FROM room",
        stmt_ast=replace(pgd.select(Room).columns(Room.room_id), includes=("dummy_include",)),
    )
    with pytest.raises(QueryBuildError, match=r"JsonMode\.SERVER requires \.into"):
        cq_inc.wrap_server_json(single=False)

    orig_inspect, orig_attach = _compiled_mod._INSPECT_HOOK, _compiled_mod._ATTACH_HOOK
    try:
        _compiled_mod.register_coverage_hooks(
            cast(Any, lambda q, s: ("inspected", q.sql, s)),
            cast(Any, lambda q, s: (q, ("attached", s))),
        )
        assert cq_tag.inspect_coverage("sp") == ("inspected", "SELECT 1", "sp")
        assert cq_tag.attach_coverage_probe("sp") == (cq_tag, ("attached", "sp"))
    finally:
        _compiled_mod._INSPECT_HOOK, _compiled_mod._ATTACH_HOOK = orig_inspect, orig_attach

    @dataclass
    class _GuestObj:
        first_name: object = "Dumbo"
        last_name: object = UnsetType()
        full_name: str = "ignored_generated"
        email: str = "dumbo@example.com"

    assert _row_extract_mod.extract_row_dict(
        Guest, _GuestObj(), by_name=True, exclude=("email",), overrides=()
    )[0] == {"first_name": "Dumbo"}
    assert _row_extract_mod.extract_row_dict(
        Guest, {"guest_id": 99, "first_name": "Dumbo"}, by_name=True, exclude=(), overrides=()
    )[0] == {"first_name": "Dumbo"}
    assert Guest.email.type_decorator is not None
    arr_dec = importlib.import_module("pgdorm.model._expr._setting")._ArrayDecorator(
        Guest.email.type_decorator
    )
    arr_col = SimpleNamespace(pg_type="text[]", type_decorator=arr_dec)
    assert _row_extract_mod.apply_col_decorator(arr_col, ["A@B.C", None]) == ["a@b.c", None]
    pq_plain = pgd.prepare(
        lambda fn: pgd.insert(Guest).values(
            {"first_name": fn, "last_name": "Elephant", "email": "b@e.com"}, by_name=True
        )
    )
    assert "$1" in pq_plain.sql
    assert pgd.compile(pq_plain.bind(fn="Babar")).params[1] == "Babar"


def _all_subclasses(base: type[object]) -> set[type[object]]:
    out: set[type[object]] = set()
    for sub in base.__subclasses__():
        out.add(sub)
        out.update(_all_subclasses(sub))
    return out


def test_compiler_and_coverage_dispatch_tables_are_closed_world_exhaustive() -> None:
    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    core_m = importlib.import_module("pgdorm.query._compile._compile_core")
    null_m = importlib.import_module("pgdorm.query._compile._coverage_nullability")
    sources_m = importlib.import_module("pgdorm.query._ast._sources")

    render_m = importlib.import_module("pgdorm.model._expr._render")
    concrete_expr_nodes = {c for c in _all_subclasses(ExprNode) if c.__module__ == ast_m.__name__}
    assert set(render_m._EXPR_DISPATCH) == concrete_expr_nodes
    assert set(render_m.DDL_MODE.forbidden) <= concrete_expr_nodes
    assert set(render_m.POLICY_MODE.forbidden) <= concrete_expr_nodes
    assert set(null_m._NON_NULL_DISPATCH) == concrete_expr_nodes
    abstract_or_wrappers = {
        sources_m.ReadQuery,
        _prepare_mod.BoundQuery,
        _prepare_mod.ReadBoundQuery,
    }
    concrete_ast_stmts = {
        c
        for c in _all_subclasses(sources_m.Executable)
        if c.__module__.startswith("pgdorm.query.") and c not in abstract_or_wrappers
    }
    assert set(core_m._STMT_RENDERERS) == concrete_ast_stmts
    # Every concrete statement overrides Executable.children() (or inherits Select/Insert/Truncate).
    ast_mod = importlib.import_module("pgdorm.query._ast")
    for cls in concrete_ast_stmts:
        assert issubclass(cls, sources_m.Executable)
        if cls is ast_mod.Truncate:
            assert cls.children is sources_m.Executable.children
        elif issubclass(cls, ast_mod.FuncSelect):
            assert cls.children is ast_mod.Select.children
        elif issubclass(cls, ast_mod.InsertFromSelect):
            assert cls.children is ast_mod.Insert.children
        else:
            assert cls.children is not sources_m.Executable.children, (
                f"{cls.__name__} missing children()"
            )


def test_coverage_walk_nullability_safety_and_meta_branch_edges() -> None:
    from pgdorm.testing import inspect_coverage
    from pgdorm.typing import UntypedParamRef as TypingUntyped

    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    walk_m = importlib.import_module("pgdorm.query._compile._coverage_expr")
    null_m = importlib.import_module("pgdorm.query._compile._coverage_nullability")
    safety_m = importlib.import_module("pgdorm.query._compile._coverage_safety")
    cov_meta_m = importlib.import_module("pgdorm.query._compile._cov_meta")
    grp_m = importlib.import_module("pgdorm.query._clauses._grouping")

    c_id = ColNode(table="g", name="guest_id", pg_type="int8")
    assert walk_m.contains_aggregate_or_window(ast_m.WindowNode(expr=c_id)) == (False, True)
    assert walk_m.contains_aggregate_or_window(
        ast_m.FilterNode(agg=c_id, predicate=LitNode(value=True, pg_type="bool"))
    ) == (True, False)

    ctx = null_m.NullContext(not_null_cols={"g": frozenset({"guest_id"})}, default_table="g")
    for node, expected in [
        (ast_m.FuncNode(name="nullif", args=(c_id, c_id)), False),
        (ast_m.FuncNode(name="concat_ws", args=(c_id,)), True),
        (ast_m.FuncNode(name="substr", args=(c_id,)), True),
        (ast_m.WindowNode(expr=ast_m.FuncNode(name="row_number", is_window=True)), True),
        (
            ast_m.CaseNode(whens=((LitNode(value=True, pg_type="bool"), c_id),), else_expr=c_id),
            True,
        ),
    ]:
        assert null_m.is_non_null_expr(node, ctx) is expected

    q_full = pgd.select(Room).full_join(Booking, on=Room.dormitory_id == Booking.dormitory_id)
    assert null_m.compute_join_nullified_tables(q_full) == frozenset({"room", "booking"})
    for kind, expect_in in [
        (pgd.enums.LateralJoinKind.LEFT, True),
        (pgd.enums.LateralJoinKind.INNER, False),
    ]:
        ql = pgd.select(Dormitory).join_lateral(
            pgd.lateral(
                pgd.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id), alias="lr"
            ),
            kind=kind,
        )
        qa = (
            pgd.select(Booking)
            .allow_seq_scan(reason="test")
            .asof_join(Room, on_at=(Booking.dormitory_id, Room.dormitory_id), kind=kind)
        )
        qk = (
            pgd.select(Booking)
            .allow_seq_scan(reason="test")
            .knn_join(Room, on_at=(Booking.dormitory_id, Room.dormitory_id), kind=kind)
        )
        assert ("lr" in null_m.compute_join_nullified_tables(ql)) is expect_in
        assert ("room" in null_m.compute_join_nullified_tables(qa)) is expect_in
        assert ("room" in null_m.compute_join_nullified_tables(qk)) is expect_in

    assert ("room", "dormitory_id") in null_m.compute_grouping_nullified_cols(
        pgd.select(Room).group_by(pgd.fn.grouping_sets((Room.dormitory_id,), ()))
    )
    assert ("room", "dormitory_id") in null_m.compute_grouping_nullified_cols(
        pgd.select(Room).group_by(pgd.fn.rollup(Room.dormitory_id))
    )
    assert (
        null_m._grouping_item_nulls(
            grp_m.GroupByItem(kind=pgd.enums.GroupByKind.GROUPING_SETS, sets=())
        )
        == set()
    )
    rec = pgd.recursive_cte(
        "tree",
        pgd.select(Region).columns(Region.region_id, Region.code),
        lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.parent_region_id, "region_id")
            .columns(Region.region_id, Region.code)
        ),
        search=pgd.SearchClause(
            order=pgd.enums.SearchOrder.DEPTH, by=(Region.region_id,), set_col="ord_col"
        ),
    )
    assert "ord_col" in null_m.infer_cte_not_null_cols(
        rec, null_m.NullContext(not_null_cols={"region": frozenset({"region_id", "code"})})
    )
    assert null_m._projected_col_name(pgd.lit(1), 0, ()) is None
    assert null_m._infer_query_not_null_cols(q_full, ctx, ()) == frozenset()

    assert safety_m.check_probe_safety(None) == "no_ast"
    for name, expected in [
        ("regexp_split_to_table", "set_returning_expr:regexp_split_to_table"),
        ("generate_series", "set_returning_expr:generate_series"),
        ("array_length", None),
        ("pg_catalog.ts_debug", "set_returning_expr:ts_debug"),
    ]:
        assert safety_m._check_func_node(ast_m.FuncNode(name=name), frozenset()) == expected
    unsafe_ord = pgd.func("my_volatile_fn", Guest.guest_id).asc()
    assert (
        safety_m._check_expr(
            ast_m.WindowNode(expr=c_id, order_by=(unsafe_ord,)),
            frozenset(),
            set(),
        )
        == "volatile_function:my_volatile_fn"
    )
    assert (
        safety_m._check_expr(
            ast_m.FuncNode(name="array_agg", args=(c_id,), order_by=(unsafe_ord,)),
            frozenset(),
            set(),
        )
        == "volatile_function:my_volatile_fn"
    )
    assert (
        safety_m._check_expr(
            ast_m.CurrvalNode(schema=None, table="guest", column="guest_id"), frozenset(), set()
        )
        == "volatile_function:currval"
    )
    assert (
        safety_m.check_probe_safety(
            pgd.merge(Region)
            .using(pgd.select(Region))
            .on(Region.code)
            .when_matched_update(
                where=pgd.func("my_volatile_cond", Region.region_id, returns=bool),
                name=pgd.lit("X"),
            )
        )
        == "volatile_function:my_volatile_cond"
    )
    assert (
        safety_m.check_probe_safety(pgd.insert(Region).values(Region(code="ZZ", name="Z"))) is None
    )
    assert (
        safety_m.check_probe_safety(
            pgd.insert(Region).from_select(
                pgd.select(Region).columns(Region.code, Region.name),
                columns=(Region.code, Region.name),
            )
        )
        is None
    )
    assert (
        safety_m.check_probe_safety(
            pgd.insert(Region)
            .values(Region(code="ZZ", name="Z"))
            .on_conflict_do_update(
                Region.code,
                name=pgd.lit("Z2"),
                where=pgd.func("my_volatile_oc", Region.name, returns=str) != "",
            )
        )
        == "volatile_function:my_volatile_oc"
    )
    w_cte = pgd.cte(
        "w", pgd.delete(Region).where(Region.region_id == 1).returning(Region.region_id)
    )
    assert (
        safety_m.check_probe_safety(
            pgd.update(Region).from_(w_cte).set(name="X").where(Region.region_id == 1)
        )
        is None
    )
    assert (
        safety_m.check_probe_safety(
            pgd.update_many(
                Region, [Region(region_id=1, code="A", name="B")], fields=(Region.name,)
            )
        )
        is None
    )

    r_alias = Region.alias("ra")
    assert "cte:c_ra" in dict(
        cov_meta_m.extract_coverage_cols(
            pgd.select(pgd.cte("c_ra", pgd.select(r_alias).columns(r_alias.code)))
        )[0]
    )
    inc_m = importlib.import_module("pgdorm.query._compile._compile_select_inc")
    assert inc_m._resolve_source_col(pgd.cte("c_inc", pgd.select(Region)), "code") is not None
    on_refs: list[tuple[str, str]] = []
    inc_m._collect_on_expr_col_refs(LitNode(value="leaf", pg_type="text"), on_refs)
    assert on_refs == []

    ins_h_m = importlib.import_module("pgdorm.query._ast._insert_helpers")
    for fn, match in [
        (
            lambda: ins_h_m.collect_oc_update_cols(
                Region, Region.__pg_meta__.columns, cast(Any, [object()])
            ),
            "Unknown column",
        ),
        (lambda: ins_h_m.normalize_conflict_targets(Region, [object()]), "Table column"),
        (
            lambda: ins_h_m.normalize_conflict_targets(Region, [Region.code, Region.code]),
            "Duplicate conflict target",
        ),
    ]:
        with pytest.raises(QueryBuildError, match=match):
            fn()

    rec_join_cte = pgd.recursive_cte(
        "r_cov_j",
        base=pgd.select(Region).columns(Region.region_id),
        step=lambda r: (
            pgd.select(Region)
            .join_cte(r, Region.region_id, r[Region.region_id])
            .columns(Region.region_id)
        ),
        cycle=pgd.CycleClause(columns=(Region.region_id,), set_col="is_cyc", using_col="cyc_path"),
    )
    lat_lr = pgd.lateral(pgd.select(Room).order_by(Room.room_id.asc()).limit(1), alias="lr")
    for q in [
        pgd.select(Dormitory).right_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id),
        pgd.select(Dormitory).full_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id),
        pgd.select(Dormitory).join_lateral(
            lat_lr,
            kind=pgd.enums.LateralJoinKind.LEFT,
            on=lat_lr[Room.dormitory_id] == Dormitory.dormitory_id,
        ),
        pgd.with_(
            rec_join_cte, query=pgd.select(rec_join_cte).columns(rec_join_cte[Region.region_id])
        ),
    ]:
        assert inspect_coverage(q).probe_sql is not None
    assert (
        importlib.import_module("pgdorm.query._ast._into_bindings")._col_owner_alias(r_alias.code)
        == "ra"
    )
    assert (
        importlib.import_module("pgdorm.query._compile._compile_json")._build_distinct_col_map(
            pgd.select(r_alias).columns(r_alias.region_id, r_alias.code)
        )[("ra", "code")]
        == "_c1"
    )
    assert (
        importlib.import_module("pgdorm.query._compile._compile_select")._seek_pg_type(
            pgd.func("lower", Region.code, returns=str).asc()
        )
        == "text"
    )
    assert (
        "idx_stg_t_code_name"
        in importlib.import_module("pgdorm.query._compile._helpers")
        ._stage_index_ddls("stg_t", [(Region.code, Region.name)])[0]
        .sql
    )
    assert (
        importlib.import_module("pgdorm.model._expr._expr_ops").coerce_arith_rhs(
            "int4", TypingUntyped(name="delta")
        )[1]
        == "int4"
    )


def test_nested_include_parent_hint_and_correlated_subquery_coverage_branches() -> None:
    """Cover nested include parent-hint recursion, explicit via error, and corr-subquery probes."""
    from pgdorm.testing import inspect_coverage
    from tests.test_support.dorm import FrontDeskNote, RoomFixture
    from tests.test_support.model_fixtures import VectorDoc

    with pytest.raises(
        pgd.errors.JoinLintError,
        match=r"pg\.include\(Room\)\.include\(pg\.include\(RoomFixture\)\)",
    ):
        pgd.select(Region).include(
            pgd.include(Dormitory).include(pgd.include(FrontDeskNote), pgd.include(Room)),
            pgd.include(RoomFixture),
        )
    with pytest.raises(pgd.errors.JoinLintError):
        pgd.select(Region).include(pgd.include(Guest))
    with pytest.raises(pgd.errors.JoinLintError):
        pgd.select(Region).include(pgd.include(Dormitory, via=Room.dormitory_id))

    cte_reg = pgd.cte("c_reg_cov", pgd.select(Region).columns(Region.region_id))
    q_cte = pgd.with_(
        cte_reg,
        query=pgd.select(Dormitory).where(
            pgd.exists(pgd.select(cte_reg).where(cte_reg[Region.region_id] == Dormitory.region_id))
        ),
    )
    assert inspect_coverage(q_cte).probe_sql is not None

    q_df = pgd.select(Region).where(
        pgd.exists(pgd.select(VectorDoc).where(VectorDoc.vector_doc_id == Region.region_id))
    )
    assert inspect_coverage(q_df).probe_sql is not None


def test_sql_writer_scope_fast_noop_and_shared_param_sink_across_probe_writers() -> None:
    SqlWriter = _writer_mod.SqlWriter
    cov_expr_mod = importlib.import_module("pgdorm.query._compile._coverage_expr")
    SlotBinder = importlib.import_module("pgdorm.model").SlotBinder

    base = SqlWriter(is_template=True)
    # No-op scope returns `base` directly without allocating a scope guard.
    noop_guard = base.scope(qualify_cols=False, replace_remap=True, table_scope=None)
    assert noop_guard is base
    with noop_guard as entered:
        assert entered is base

    base.check_table_scope = False
    assert base.scope(table_scope={"guest": "desk"}) is base
    base.check_table_scope = True

    from types import MappingProxyType

    cs_mod = importlib.import_module("pgdorm.query._compile._compile_select")
    s1 = cs_mod._select_table_scope(pgd.select(Guest))
    s2 = cs_mod._select_table_scope(pgd.select(Guest))
    assert s1 is s2 == {"guest": "desk"}
    g_alias = Guest.alias("ga")
    assert cs_mod._select_table_scope(pgd.select(g_alias)) is cs_mod._select_table_scope(
        pgd.select(g_alias)
    )
    assert cs_mod._select_table_scope(pgd.select_expr(pgd.lit(1))) == {}
    with base.scope(table_scope=MappingProxyType({"guest": "desk"})):
        assert base.table_scope == {"guest": "desk"}
    with base.scope(table_scope=s1):
        # Single-table top-level Select reuses cached scope dict with zero copy.
        assert base.table_scope is s1

    sentinel_node = LitNode(value=1, pg_type="int4")
    base.expr_cache[sentinel_node] = "$cached"
    with base.scope(
        qualify_cols=True,
        alias_remap={"guest": "g"},
        table_scope={"guest": "desk"},
        reset_cache=True,
        allow_seq_scan=True,
        unfiltered=True,
        is_template=False,
    ) as scoped:
        assert scoped is base
        scoped.reuse_exprs = True
        assert (
            scoped.qualify_cols,
            scoped.alias_remap,
            scoped.table_scope,
            scoped.reuse_exprs,
            scoped.expr_cache,
            scoped.allow_seq_scan,
            scoped.unfiltered,
            scoped.is_template,
        ) == (True, {"guest": "g"}, {"guest": "desk"}, True, {}, True, True, False)
        scoped_fork = scoped.fork()
        assert scoped_fork.table_scope == {"guest": "desk"}
        with scoped.scope(table_scope={"room": "core"}):
            assert scoped.table_scope == {"guest": "desk", "room": "core"}
            with scoped.scope(table_scope=None):
                assert scoped.table_scope is None
            assert scoped.table_scope == {"guest": "desk", "room": "core"}
        with scoped.scope(alias_remap=None, replace_remap=True):
            assert scoped.alias_remap == {}
        assert scoped.alias_remap == {"guest": "g"}
        assert scoped.table_scope == {"guest": "desk"}
    assert (
        base.qualify_cols,
        base.alias_remap,
        base.table_scope,
        base.reuse_exprs,
        base.expr_cache,
        base.allow_seq_scan,
        base.unfiltered,
        base.is_template,
    ) == (False, {}, None, False, {sentinel_node: "$cached"}, False, False, True)

    binder = SlotBinder(is_jsonb=True, pg_type="jsonb")
    forked = cov_expr_mod.share_writer(base, qualify=True, alias_remap={"guest": "s"})
    direct_fork = base.fork()
    assert (forked.qualify_cols, forked.alias_remap, direct_fork.qualify_cols) == (
        True,
        {"guest": "s"},
        False,
    )
    assert (
        forked.render_expr(
            ParamNode(name="pt", pg_type="custom:point", binder=binder),
        )
        == "$1"
    )
    with base.scope(qualify_cols=True, alias_remap={"room": "r"}, replace_remap=True) as probe_w:
        assert (
            probe_w.render_expr(
                ParamNode(name="bx", pg_type="custom:box", binder=binder),
            )
            == "$2"
        )
    forked.requires_pg19 = True
    assert base.params == [None, None]
    assert base.param_types == ["point", "box"]
    assert base.param_oids == [600, 603]
    assert base.param_names == ["pt", "bx"]
    assert base.param_raw_types == ["custom:point", "custom:box"]
    assert base.param_binders == [binder, binder]
    assert base.custom_tags == ["custom:point", "custom:box"]
    assert base.requires_pg19 is True
