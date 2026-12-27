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
_writer_helpers_mod = importlib.import_module("pgdorm.query._compile._writer_helpers")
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

    # JSON / JSONB coercion (dict, BaseModel with model_dump, fallback object)
    assert coerce({"a": 1}, "jsonb")[0] == {"a": 1}
    assert coerce(_MiniModel(label="ok"), "jsonb")[0] == {"label": "ok"}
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
        w2.render_expr(_UnknownExprNode())
    w_sub = SqlWriter(subquery_renderer=lambda _w, _p, _ex: "SELECT 1")
    with pytest.raises(TypeError, match="Unsupported ExprNode"):
        w_sub.render_expr(_UnknownExprNode())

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
        pgd.prepare(lambda _x: "not a query")  # ty: ignore[invalid-argument-type]
    with pytest.raises(TypeError, match="expects a query or callable"):
        pgd.prepare(123)  # ty: ignore[invalid-argument-type]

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
            lambda q, s: ("inspected", q.sql, s),
            lambda q, s: (q, ("attached", s)),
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
