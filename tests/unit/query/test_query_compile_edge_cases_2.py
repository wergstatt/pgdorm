"""Edge-case unit tests for bind coercion, SqlWriter, PreparedQuery, CompiledQuery, row extract."""

import importlib
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from ipaddress import IPv4Address
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import BaseModel

import pgdorm as pgd
from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits
from pgdorm.model import (
    ColNode,
    ExistsNode,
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
from tests.test_support.dorm import Booking, Guest, LowerEmail, Room

_bind_mod = importlib.import_module("pgdorm.query._compile._bind")
_writer_mod = importlib.import_module("pgdorm.query._compile._writer")
_writer_helpers_mod = importlib.import_module("pgdorm.query._compile._writer")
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


@dataclass(frozen=True, slots=True)
class _UnknownExprNode(ExprNode):
    tag: str = "x"


def test_bind_infer_pg_type_from_value_all_branches() -> None:
    infer = _bind_mod.infer_pg_type_from_value
    assert infer(None) == "text"
    assert infer(_SampleEnum.ONE) == "int8"
    assert infer(datetime(2026, 1, 1, tzinfo=UTC)) == "timestamptz"
    assert infer(datetime(2026, 1, 1)) == "timestamp"
    assert infer(Range(datetime(2026, 1, 1, tzinfo=UTC), None)) == "tstzrange"
    assert infer(Range(None, datetime(2026, 1, 1))) == "tsrange"
    assert infer(Range(date(2026, 1, 1), date(2026, 1, 2))) == "daterange"
    assert infer(Range(Decimal("1.0"), Decimal("2.0"))) == "numrange"
    assert infer(Range(1, 5)) == "int8range"
    assert infer(Range(None, None)) == "int8range"
    assert infer({"k": "v"}) == "jsonb"
    assert infer([None, 1]) == "int8[]"
    assert infer([[1, 2]]) == "int8[]"
    assert infer([None, None]) == "text[]"
    assert infer(()) == "text[]"
    assert infer(_IntSub(7)) == "int8"
    assert infer(object()) == "text"


def test_bind_coerce_all_scalar_and_system_types() -> None:
    coerce = _bind_mod.coerce_bind_value

    # UUID bytes holder (16 bytes vs wrong length vs invalid)
    u = UUID("12345678-1234-5678-1234-567812345678")
    assert coerce(_BytesHolder(u.bytes), "uuid")[0] == u
    with pytest.raises(TypeError, match="16 bytes"):
        coerce(_BytesHolder(b"short"), "uuid")
    with pytest.raises(TypeError, match=r"expected uuid\.UUID"):
        coerce(123, "uuid")

    # bool, float, numeric, time, timestamptz, network, record
    with pytest.raises(TypeError, match="expected bool"):
        coerce("true", "bool")
    with pytest.raises(TypeError, match="expected float"):
        coerce(True, "float8")
    with pytest.raises(TypeError, match="expected Decimal"):
        coerce(True, "numeric")
    with pytest.raises(TypeError, match=r"naive datetime\.time"):
        coerce(time(12, 0, tzinfo=UTC), "time")
    with pytest.raises(TypeError, match="timezone-aware datetime"):
        coerce(datetime(2026, 1, 1), "timestamptz")
    assert coerce(IPv4Address("127.0.0.1"), "inet")[0] == IPv4Address("127.0.0.1")
    with pytest.raises(TypeError, match="network address"):
        coerce(123, "inet")
    with pytest.raises(TypeError, match="RECORD"):
        coerce(("a", 1), "record")

    # JSON / JSONB coercion (dict, EncodedJsonBytes, BaseModel, raw invalid bytes rejection)
    from pgdorm.model import EncodedJsonBytes

    writer_mod = importlib.import_module("pgdorm.query._compile._writer")
    assert coerce({"a": 1}, "jsonb")[0] == {"a": 1}
    assert coerce(EncodedJsonBytes(b'{"a":1}'), "jsonb")[0] == b'{"a":1}'
    assert writer_mod.format_inline_lit(EncodedJsonBytes(b'{"a":1}')) == "'{\"a\":1}'::jsonb"
    assert coerce(_MiniModel(label="ok"), "jsonb")[0] == {"label": "ok"}
    with pytest.raises(TypeError):
        coerce(b"not valid json \xff", "jsonb")
    with pytest.raises(TypeError):
        coerce(object(), "jsonb")

    # Unsigned 32-bit and 64-bit system integer OID/XID types
    assert coerce(42, "oid")[0] == 42
    assert coerce(42, "xid8")[0] == 42
    with pytest.raises(TypeError, match="boolean value"):
        coerce(True, "xid")
    with pytest.raises(TypeError, match="expected int"):
        coerce("42", "xid")
    with pytest.raises(OverflowError, match="too small"):
        coerce(-1, "xid")
    with pytest.raises(OverflowError, match="too large"):
        coerce(1 << 32, "xid")

    # pg_lsn
    assert coerce("0/16b3748", "pg_lsn")[0] == "0/16B3748"
    with pytest.raises(TypeError, match="expected str"):
        coerce(123, "pg_lsn")
    with pytest.raises(ValueError, match="invalid pg_lsn"):
        coerce("no_slash", "pg_lsn")
    with pytest.raises(ValueError, match="invalid pg_lsn"):
        coerce("ZZ/1", "pg_lsn")
    with pytest.raises(ValueError, match="out of range"):
        coerce("100000000/1", "pg_lsn")
    with pytest.raises(ValueError, match="out of range"):
        coerce("-1/1", "pg_lsn")

    # tid
    assert coerce((10, 2), "tid")[0] == (10, 2)
    with pytest.raises(TypeError, match="expected 2-tuple"):
        coerce([1, 2], "tid")
    with pytest.raises(ValueError, match="exactly 2 elements"):
        coerce((1,), "tid")
    with pytest.raises(TypeError, match="boolean values"):
        coerce((True, 1), "tid")
    with pytest.raises(TypeError, match="must be integers"):
        coerce(("a", 1), "tid")
    with pytest.raises(OverflowError, match="out of range"):
        coerce((1 << 32, 0), "tid")
    with pytest.raises(OverflowError, match="out of range"):
        coerce((0, 1 << 16), "tid")


def test_writer_and_writer_helpers_edge_cases() -> None:
    SqlWriter = _writer_mod.SqlWriter
    w = SqlWriter(inline_literals=True)
    assert w.bind_value(None, None) == "NULL"
    assert w.bind_value(True, None) == "TRUE"
    assert w.bind_value(False, None) == "FALSE"
    assert w.bind_value(42, None) == "42"
    assert w.bind_value(Decimal("3.5"), None) == "3.5"
    assert w.bind_value("it's", None) == "'it''s'"

    # InAnyNode when rhs has no string pg_type
    w2 = SqlWriter()
    in_any = InAnyNode(
        left=ColNode(table=None, name="x", pg_type="int4"),
        right=ColNode(table=None, name="arr", pg_type=None),
        negated=False,
    )
    assert w2.render_expr(in_any) == "x = ANY(arr)"

    # IS DISTINCT FROM / IS NOT DISTINCT FROM
    assert w2.render_expr(Guest.email.is_distinct_from("a@b.c")) == "email IS DISTINCT FROM $1"
    assert (
        w2.render_expr(Guest.email.is_not_distinct_from("a@b.c")) == "email IS NOT DISTINCT FROM $2"
    )

    # Subquery without renderer raises QueryBuildError; unknown ExprNode raises TypeError
    with pytest.raises(QueryBuildError, match="requires a query compiler renderer"):
        w2.render_expr(ExistsNode(payload=None))
    with pytest.raises(TypeError, match="Unsupported ExprNode"):
        w2.render_expr(_UnknownExprNode())

    # LitNode NULL & inline
    assert w2.render_expr(LitNode(value=None, pg_type=None, is_null_lit=True)) == "NULL"
    assert w2.render_expr(LitNode(value="hi", pg_type="text", is_inline=True)) == "'hi'"

    # ParamNode forbid_params & missing bound value
    w_forbid = SqlWriter(forbid_params=True)
    with pytest.raises(ValueError, match="not valid in RLS policy"):
        w_forbid.render_expr(ParamNode(name="p", pg_type="int4"))
    w_bound = SqlWriter(bound_values={"other": 1})
    with pytest.raises(QueryBuildError, match="missing bind parameter"):
        w_bound.render_expr(ParamNode(name="p", pg_type="int4"))

    # Unary ops: double negation, single negation, other unary op
    c_node = ColNode(table=None, name="n", pg_type="int4")
    neg = UnaryOpNode(op="-", operand=c_node)
    assert w2.render_expr(neg) == "-n"
    assert w2.render_expr(UnaryOpNode(op="-", operand=neg)) == "-(-n)"
    assert w2.render_expr(UnaryOpNode(op="~", operand=c_node)) == "~ n"

    # Window frame bounds: invalid bound, timedelta, Decimal, float, fallback str
    with pytest.raises(QueryBuildError, match="Invalid window frame bound"):
        w2._format_frame_bound("bad")
    wf_td = WindowFrame(
        units=FrameUnits.RANGE,
        start=(timedelta(days=1), FrameOffsetDir.PRECEDING),
        end=(Decimal("2.5"), FrameOffsetDir.FOLLOWING),
    )
    assert "PRECEDING AND" in w2.write_window_frame(wf_td)
    assert "PRECEDING" in w2._format_frame_bound((1.5, FrameOffsetDir.PRECEDING))
    assert w2._format_frame_bound(("1 day", FrameOffsetDir.FOLLOWING)) == "1 day FOLLOWING"
    assert (
        w2.write_window_frame(
            WindowFrame(units=FrameUnits.ROWS, start=FrameBoundKind.CURRENT_ROW, end=None)
        )
        == "ROWS CURRENT ROW"
    )

    # unwrap_expr_node with ParamRef, UntypedParamRef, and invalid type
    p_ref = pgd.param("k", int)
    assert isinstance(_writer_helpers_mod.unwrap_expr_node(p_ref), ParamNode)
    u_ref = UntypedParamRef(name="u")
    assert isinstance(_writer_helpers_mod.unwrap_expr_node(u_ref), ParamNode)
    with pytest.raises(TypeError, match="Expected Expr or ExprNode"):
        _writer_helpers_mod.unwrap_expr_node(123)


def test_prepare_compiled_and_compile_wrappers() -> None:
    # PreparedQuery via callable object without __code__
    pq_obj = pgd.prepare(_CallableBuilder())
    assert pq_obj.param_names == ("gid",)
    assert pq_obj in _prepare_mod.registered_prepared_queries()
    assert _prepare_mod._find_external_frame(None) is None

    # BoundQuery._bound_hydrate_cls, unexpected param error, compile helpers
    bq = pq_obj.bind(gid=1)
    assert bq._bound_hydrate_cls is Guest
    assert _compile_mod.compile_prepared_template(pq_obj.statement).sql == pq_obj.sql
    assert _compile_mod.compile_bound_query(bq).params == (1,)
    assert _compile_mod.compile_statement(pq_obj).sql == pq_obj.sql
    assert _compile_mod.hydration_target(pq_obj) is Guest

    bq_extra = pq_obj.bind(gid=1, extra=2)
    with pytest.raises(QueryBuildError, match="unexpected bind parameter"):
        pgd.compile(bq_extra)

    # PreparedQuery search_path LRU cache eviction (> 64 entries)
    for i in range(66):
        pq_obj._template(search_path=f"s_{i}")
    assert len(pq_obj._cache) == _prepare_mod._CACHE_MAX

    # prepare() error branches
    with pytest.raises(TypeError, match="callable must return a query"):
        pgd.prepare(lambda _x: "not a query")  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="expects a query or callable"):
        pgd.prepare(123)  # ty: ignore[no-matching-overload]

    # CompiledQuery.wrap_server_json edge cases
    cq_dml = pgd.compile(
        pgd.delete(Booking).where(Booking.booking_id == 1).returning(Booking.booking_id)
    )
    assert "row_to_json" in cq_dml.wrap_server_json(single=True).sql
    assert "json_agg" in cq_dml.wrap_server_json(single=False).sql

    # op_tag set directly without matching trailing marker
    cq_tag = _compiled_mod.CompiledQuery(sql="SELECT 1", op_tag="custom_tag")
    assert "row_to_json" in cq_tag.wrap_server_json(single=True).sql

    # wrap_server_json requires .into(RowModel) on .include(...)
    q_inc = replace(
        pgd.select(Room).columns(Room.room_id),
        includes=("dummy_include",),
    )
    cq_inc = _compiled_mod.CompiledQuery(sql="SELECT room_id FROM room", stmt_ast=q_inc)
    with pytest.raises(QueryBuildError, match=r"JsonMode\.SERVER requires \.into"):
        cq_inc.wrap_server_json(single=False)

    # CompiledQuery hooks: unregistered -> RuntimeError, registered -> delegates
    orig_inspect = _compiled_mod._INSPECT_HOOK
    orig_attach = _compiled_mod._ATTACH_HOOK
    orig_json = _compiled_mod._SERVER_JSON_HOOK
    try:
        _compiled_mod._INSPECT_HOOK = None
        _compiled_mod._ATTACH_HOOK = None
        _compiled_mod._SERVER_JSON_HOOK = None
        with pytest.raises(RuntimeError, match="inspect hook is not registered"):
            cq_tag.inspect_coverage(None)
        with pytest.raises(RuntimeError, match="probe hook is not registered"):
            cq_tag.attach_coverage_probe(None)
        with pytest.raises(RuntimeError, match="Server JSON compiler hook is not registered"):
            cq_tag.wrap_server_json(False)
        _compiled_mod.register_coverage_hooks(
            lambda q, s: ("inspected", q.sql, s),  # ty: ignore[invalid-argument-type]
            lambda q, s: (q, ("attached", s)),  # ty: ignore[invalid-argument-type]
        )
        assert cq_tag.inspect_coverage("sp") == ("inspected", "SELECT 1", "sp")
        assert cq_tag.attach_coverage_probe("sp") == (cq_tag, ("attached", "sp"))
    finally:
        _compiled_mod._INSPECT_HOOK = orig_inspect
        _compiled_mod._ATTACH_HOOK = orig_attach
        _compiled_mod._SERVER_JSON_HOOK = orig_json


def test_row_extract_unset_generated_and_plain_param_binder() -> None:
    @dataclass
    class _GuestObj:
        first_name: object = "Dumbo"
        last_name: object = UnsetType()
        full_name: str = "ignored_generated"
        email: str = "dumbo@example.com"

    vals, _supplied = _row_extract_mod.extract_row_dict(
        Guest,
        _GuestObj(),
        by_name=True,
        exclude=("email",),
        overrides=(),
    )
    assert vals == {"first_name": "Dumbo"}

    # Mapping with by_name=True skips identity/public_id/updated_at cols
    vals_map, _ = _row_extract_mod.extract_row_dict(
        Guest,
        {"guest_id": 99, "first_name": "Dumbo"},
        by_name=True,
        exclude=(),
        overrides=(),
    )
    assert vals_map == {"first_name": "Dumbo"}

    # Array column with scalar TypeDecorator applies elementwise
    arr_col = SimpleNamespace(pg_type="text[]", type_decorator=LowerEmail())
    assert _row_extract_mod.apply_col_decorator(
        arr_col,  # ty: ignore[invalid-argument-type]
        ["A@B.C", None],
    ) == ["a@b.c", None]

    # UntypedParamRef bound to a plain column hits _col_param_binder -> None
    pq = pgd.prepare(
        lambda fn: pgd.insert(Guest).values(
            {"first_name": fn, "last_name": "Elephant", "email": "b@e.com"}, by_name=True
        )
    )
    assert "$1" in pq.sql
    assert pgd.compile(pq.bind(fn="Babar")).params[1] == "Babar"


def _all_subclasses(base: type[object]) -> set[type[object]]:
    out: set[type[object]] = set()
    for sub in base.__subclasses__():
        out.add(sub)
        out.update(_all_subclasses(sub))
    return out


def test_compiler_and_coverage_dispatch_tables_are_closed_world_exhaustive() -> None:
    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    core_m = importlib.import_module("pgdorm.query._compile._compile_core")
    safety_m = importlib.import_module("pgdorm.query._compile._coverage_safety")
    null_m = importlib.import_module("pgdorm.query._compile._coverage_nullability")
    cov_meta_m = importlib.import_module("pgdorm.query._compile._cov_meta")
    sources_m = importlib.import_module("pgdorm.query._ast._sources")

    concrete_expr_nodes = {c for c in _all_subclasses(ExprNode) if c.__module__ == ast_m.__name__}
    assert (
        set(_writer_mod._NODE_DISPATCH)
        | set(_writer_helpers_mod._SIMPLE_DISPATCH)
        | {ast_m.BinaryOpNode}
        == concrete_expr_nodes
    )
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
    assert set(safety_m._STMT_SAFETY_DISPATCH) == concrete_ast_stmts
    assert set(cov_meta_m._COV_STMT_WALKERS) == concrete_ast_stmts | {
        _prepare_mod.BoundQuery,
        _prepare_mod.ReadBoundQuery,
        _prepare_mod.PreparedQuery,
        _prepare_mod.ReadPreparedQuery,
    }


def test_coverage_walk_nullability_safety_and_meta_branch_edges() -> None:
    ast_m = importlib.import_module("pgdorm.model._expr._ast")
    walk_m = importlib.import_module("pgdorm.query._compile._coverage_expr")
    null_m = importlib.import_module("pgdorm.query._compile._coverage_nullability")
    safety_m = importlib.import_module("pgdorm.query._compile._coverage_safety")
    cov_meta_m = importlib.import_module("pgdorm.query._compile._cov_meta")
    from tests.test_support.dorm import Dormitory, Region

    # _coverage_expr_walk: WindowNode & FilterNode branches in contains_aggregate_or_window
    c_id = ColNode(table="g", name="guest_id", pg_type="int8")
    assert walk_m.contains_aggregate_or_window(ast_m.WindowNode(expr=c_id)) == (False, True)
    assert walk_m.contains_aggregate_or_window(
        ast_m.FilterNode(agg=c_id, predicate=LitNode(value=True, pg_type="bool"))
    ) == (True, False)

    # _coverage_nullability: nullif, first_arg_nullable, WindowNode, CaseNode, FULL/LEFT joins,
    # GROUPING SETS, recursive SEARCH, unnamed projection, non-select, nullified source
    ctx = null_m.NullContext(not_null_cols={"g": frozenset({"guest_id"})}, default_table="g")
    assert null_m.is_non_null_expr(ast_m.FuncNode(name="nullif", args=(c_id, c_id)), ctx) is False
    assert null_m.is_non_null_expr(ast_m.FuncNode(name="concat_ws", args=(c_id,)), ctx) is True
    assert null_m.is_non_null_expr(ast_m.FuncNode(name="substr", args=(c_id,)), ctx) is True
    assert (
        null_m.is_non_null_expr(
            ast_m.WindowNode(expr=ast_m.FuncNode(name="row_number", is_window=True)), ctx
        )
        is True
    )
    assert (
        null_m.is_non_null_expr(
            ast_m.CaseNode(whens=((LitNode(value=True, pg_type="bool"), c_id),), else_expr=c_id),
            ctx,
        )
        is True
    )
    q_full = pgd.select(Room).full_join(Booking, on=Room.dormitory_id == Booking.dormitory_id)
    assert null_m.compute_join_nullified_tables(q_full) == frozenset({"room", "booking"})
    q_lat = pgd.select(Dormitory).join_lateral(
        pgd.lateral(
            pgd.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id), alias="lr"
        ),
        kind=pgd.enums.LateralJoinKind.LEFT,
    )
    assert "lr" in null_m.compute_join_nullified_tables(q_lat)
    q_lat_inner = pgd.select(Dormitory).join_lateral(
        pgd.lateral(
            pgd.select(Room).where(Room.dormitory_id == Dormitory.dormitory_id), alias="ir"
        ),
        kind=pgd.enums.LateralJoinKind.INNER,
    )
    assert "ir" not in null_m.compute_join_nullified_tables(q_lat_inner)
    q_asof_l = (
        pgd.select(Booking)
        .allow_seq_scan(reason="test")
        .asof_join(
            Room,
            on_at=(Booking.dormitory_id, Room.dormitory_id),
            kind=pgd.enums.LateralJoinKind.LEFT,
        )
    )
    assert "room" in null_m.compute_join_nullified_tables(q_asof_l)
    q_asof_i = (
        pgd.select(Booking)
        .allow_seq_scan(reason="test")
        .asof_join(
            Room,
            on_at=(Booking.dormitory_id, Room.dormitory_id),
            kind=pgd.enums.LateralJoinKind.INNER,
        )
    )
    assert "room" not in null_m.compute_join_nullified_tables(q_asof_i)
    q_knn_l = (
        pgd.select(Booking)
        .allow_seq_scan(reason="test")
        .knn_join(
            Room,
            on_at=(Booking.dormitory_id, Room.dormitory_id),
            kind=pgd.enums.LateralJoinKind.LEFT,
        )
    )
    assert "room" in null_m.compute_join_nullified_tables(q_knn_l)
    q_knn_i = (
        pgd.select(Booking)
        .allow_seq_scan(reason="test")
        .knn_join(
            Room,
            on_at=(Booking.dormitory_id, Room.dormitory_id),
            kind=pgd.enums.LateralJoinKind.INNER,
        )
    )
    assert "room" not in null_m.compute_join_nullified_tables(q_knn_i)
    grp_m = importlib.import_module("pgdorm.query._clauses._grouping")
    q_gs = pgd.select(Room).group_by(pgd.grouping_sets((Room.dormitory_id,), ()))
    assert ("room", "dormitory_id") in null_m.compute_grouping_nullified_cols(q_gs)
    assert (
        null_m._grouping_item_nulls(
            grp_m.GroupByItem(kind=pgd.enums.GroupByKind.GROUPING_SETS, sets=())
        )
        == set()
    )
    assert (
        null_m._grouping_item_nulls(
            grp_m.GroupByItem(kind="other")  # ty: ignore[invalid-argument-type]
        )
        == set()
    )
    q_gs_plain = pgd.select(Room).group_by(pgd.rollup(Room.dormitory_id))
    assert ("room", "dormitory_id") in null_m.compute_grouping_nullified_cols(q_gs_plain)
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
    assert null_m._infer_query_not_null_cols(object(), ctx, ()) == frozenset()
    assert null_m._infer_query_not_null_cols(q_full, ctx, ()) == frozenset()

    # _coverage_safety: no_ast, set_returning builtin, OrderSpec in Window/Func, CurrvalNode,
    # Merge unsafe when-clause, Table row in Insert, InsertFromSelect, Update/Delete/UpdateMany
    assert safety_m.check_probe_safety(None) == "no_ast"
    assert (
        safety_m._check_func_node(ast_m.FuncNode(name="regexp_split_to_table"), frozenset())
        == "set_returning_expr:regexp_split_to_table"
    )
    assert (
        safety_m._check_func_node(ast_m.FuncNode(name="generate_series"), frozenset())
        == "set_returning_expr:generate_series"
    )
    assert (
        safety_m._check_func_node(ast_m.FuncNode(name="jsonb_path_query_array"), frozenset())
        is None
    )
    assert (
        safety_m._check_func_node(ast_m.FuncNode(name="pg_catalog.ts_debug"), frozenset())
        == "set_returning_expr:ts_debug"
    )
    unsafe_ord = pgd.func("my_volatile_fn", Guest.guest_id).asc()
    win_ord = ast_m.WindowNode(expr=c_id, order_by=(unsafe_ord, "not_spec"))  # ty: ignore[invalid-argument-type]
    assert safety_m._check_expr(win_ord, frozenset(), set()) == "volatile_function:my_volatile_fn"
    fn_ord = ast_m.FuncNode(name="array_agg", args=(c_id,), order_by=(unsafe_ord,))
    assert safety_m._check_expr(fn_ord, frozenset(), set()) == "volatile_function:my_volatile_fn"
    assert (
        safety_m._check_expr(
            ast_m.CurrvalNode(schema=None, table="guest", column="guest_id"), frozenset(), set()
        )
        == "volatile_function:currval"
    )
    q_mrg_bad = (
        pgd.merge(Region)
        .using(pgd.select(Region))
        .on(Region.code)
        .when_matched_update(
            where=pgd.func("my_volatile_cond", Region.region_id, returns=bool),
            name=pgd.lit("X"),
        )
    )
    assert safety_m.check_probe_safety(q_mrg_bad) == "volatile_function:my_volatile_cond"
    ins_row = pgd.insert(Region).values(Region(code="ZZ", name="Z"))
    assert safety_m.check_probe_safety(ins_row) is None
    ins_fs = pgd.insert(Region).from_select(
        pgd.select(Region).columns(Region.code, Region.name), columns=(Region.code, Region.name)
    )
    assert safety_m.check_probe_safety(ins_fs) is None
    ins_oc_bad = (
        pgd.insert(Region)
        .values(Region(code="ZZ", name="Z"))
        .on_conflict_do_update(
            Region.code,
            name=pgd.func("my_volatile_oc", Region.name, returns=str),
        )
    )
    assert safety_m.check_probe_safety(ins_oc_bad) == "volatile_function:my_volatile_oc"
    w_cte = pgd.cte(
        "w", pgd.delete(Region).where(Region.region_id == 1).returning(Region.region_id)
    )
    upd_bad_cte = pgd.update(Region).from_(w_cte).set(name="X").where(Region.region_id == 1)
    assert safety_m.check_probe_safety(upd_bad_cte) == "writable_cte"
    upd_many = pgd.update_many(
        Region, [Region(region_id=1, code="A", name="B")], fields=(Region.name,)
    )
    assert safety_m.check_probe_safety(upd_many) is None

    # _cov_meta: unknown statement object & aliased column owner lookup
    assert cov_meta_m.extract_not_null_cols(object()) == ()
    r_alias = Region.alias("ra")
    c_aliased = pgd.cte("c_ra", pgd.select(r_alias).columns(r_alias.code))
    assert "cte:c_ra" in dict(cov_meta_m.extract_not_null_cols(pgd.select(c_aliased)))

    # _compile_select_inc: unsupported include outer source raises TypeError
    inc_m = importlib.import_module("pgdorm.query._compile._compile_select_inc")
    with pytest.raises(TypeError, match="Unsupported include outer source"):
        inc_m._resolve_source_col(object(), "id")
    assert inc_m._resolve_source_col(pgd.cte("c_inc", pgd.select(Region)), "code") is not None
    on_refs: list[tuple[str, str]] = []
    inc_m._collect_on_expr_col_refs(LitNode(value="leaf", pg_type="text"), on_refs)
    assert on_refs == []

    # _insert_helpers, _into_bindings, _compile_json, _compile_select seek, _helpers stage index
    from typing import Any, cast

    ins_h_m = importlib.import_module("pgdorm.query._ast._insert_helpers")
    with pytest.raises(QueryBuildError, match="Unknown column"):
        ins_h_m.collect_oc_update_cols(Region, Region.__pg_meta__.columns, cast(Any, [object()]))
    with pytest.raises(QueryBuildError, match="Table column"):
        ins_h_m.normalize_conflict_targets(Region, [object()])
    with pytest.raises(QueryBuildError, match="Duplicate conflict target"):
        ins_h_m.normalize_conflict_targets(Region, [Region.code, Region.code])
    from pgdorm.testing import inspect_coverage

    assert (
        inspect_coverage(
            pgd.select(Dormitory).right_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id)
        ).probe_sql
        is not None
    )
    assert (
        inspect_coverage(
            pgd.select(Dormitory).full_join(Room, on=Dormitory.dormitory_id == Room.dormitory_id)
        ).probe_sql
        is not None
    )
    assert (
        inspect_coverage(
            pgd.select(Dormitory).join_lateral(
                pgd.lateral(pgd.select(Room).limit(1), alias="lr"),
                kind=pgd.enums.LateralJoinKind.LEFT,
                on=Room.dormitory_id == Dormitory.dormitory_id,
            )
        ).probe_sql
        is not None
    )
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
    assert (
        inspect_coverage(
            pgd.with_(
                rec_join_cte,
                query=pgd.select(rec_join_cte).columns(rec_join_cte[Region.region_id]),
            )
        ).probe_sql
        is not None
    )
    into_b_m = importlib.import_module("pgdorm.query._ast._into_bindings")
    assert into_b_m._col_owner_alias(r_alias.code) == "ra"
    cj_m = importlib.import_module("pgdorm.query._compile._compile_json")
    dmap = cj_m._build_distinct_col_map(
        pgd.select(r_alias).columns(r_alias.region_id, r_alias.code)
    )
    assert dmap[("ra", "code")] == "_c1"
    cs_m = importlib.import_module("pgdorm.query._compile._compile_select")
    assert cs_m._seek_pg_type(pgd.func("lower", Region.code, returns=str).asc()) == "text"
    helpers_m = importlib.import_module("pgdorm.query._compile._helpers")
    comp_idx = helpers_m._stage_index_ddls("stg_t", [(Region.code, Region.name)])
    assert len(comp_idx) == 1
    assert "idx_stg_t_code_name" in comp_idx[0].sql

    # _expr_ops: UntypedParamRef arithmetic RHS preserves LHS pg_type
    expr_ops_m = importlib.import_module("pgdorm.model._expr._expr_ops")
    from pgdorm.typing import UntypedParamRef

    _, rty, _ = expr_ops_m.coerce_arith_rhs("int4", UntypedParamRef(name="delta"))
    assert rty == "int4"
