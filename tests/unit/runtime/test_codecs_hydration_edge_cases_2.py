"""Unit tests covering row hydration, JSON serialization, JSONB coercion, and target plans."""

import importlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv4Network, IPv6Interface
from typing import Any, NamedTuple
from uuid import UUID

import pydantic
import pytest
from psycopg import pq
from psycopg.adapt import AdaptersMap, PyFormat, Transformer

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range
from pgdorm.query._internal import (
    FlatIntoTarget,
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedIntoTarget,
    NestedScalarSlot,
    TuplePostTarget,
)
from tests.test_support.dorm import (
    BookingStatusType,
    CardPayment,
    Guest,
    LowerEmail,
    Payment,
    PaymentMethodType,
    Region,
)
from tests.test_support.wire_stubs import make_col

pytestmark = pytest.mark.unit

_hydrate = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_jsonb_coerce = importlib.import_module("pgdorm.runtime._primitives._hydrate_jsonb_coerce")
_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_rp = importlib.import_module("pgdorm.runtime._primitives._row_program")


class _Color(Enum):
    RED = "red"
    BLUE = "blue"


@dataclass(slots=True)
class _DtoDc:
    a: int
    b: str


class _DtoNt(NamedTuple):
    a: int
    b: str


class _DtoPyd(pydantic.BaseModel):
    a: int
    b: str


class _PlainRow:
    def __init__(self, a: int, b: str) -> None:
        self.a, self.b = a, b


class _MinimalSlotStub:
    __slots__ = ("val", "xmin")

    def __init__(self, val: object = None, xmin: object = None) -> None:
        self.val, self.xmin = val, xmin


class _FakeCol:
    def __init__(
        self,
        *,
        pg_type: object = "text",
        py_type: object = None,
        type_decorator: object = None,
        enum_type: type[object] | None = None,
        slot_name: str | None = None,
        attr_name: str | None = None,
        is_discriminator: bool = False,
    ) -> None:
        self.pg_type, self.py_type, self.type_decorator = pg_type, py_type, type_decorator
        self.enum_type, self.is_discriminator = enum_type, is_discriminator
        if slot_name is not None:
            self._slot_name = slot_name
        if attr_name is not None:
            self.attr_name = attr_name


def _make_inc(
    *,
    field_name: str = "items",
    col_indices: tuple[int, ...] = (),
    col_names: tuple[str, ...] = (),
    elem_cls: type[object] = object,
    is_jsonb_rows: bool = False,
    post_specs: tuple[Any, ...] = (),
    as_tuple: bool = False,
) -> NestedIncludeSlot:
    return NestedIncludeSlot(
        field_name=field_name,
        alias=field_name,
        elem_cls=elem_cls,
        col_indices=col_indices,
        col_names=col_names,
        as_tuple=as_tuple,
        is_jsonb_rows=is_jsonb_rows,
        post_specs=post_specs,
    )


def test_hydrate_callable_and_model_targets() -> None:
    cols = (make_col("a", _oids.OID_INT4), make_col("b", _oids.OID_TEXT))
    rows: list[object] = [(2, "hi"), (None, "ok")]
    assert _hydrate.hydrate_rows(rows, cols) == rows
    assert _hydrate.hydrate_rows(rows[:1], cols, target=lambda r: f"{r[0]}:{r[1]}") == ["2:hi"]
    assert _hydrate.hydrate_rows(rows[:1], cols, target=12345) == rows[:1]
    for target, expected in (
        (_DtoDc, _DtoDc(a=2, b="hi")),
        (_DtoNt, _DtoNt(a=2, b="hi")),
        (_DtoPyd, _DtoPyd(a=2, b="hi")),
    ):
        assert _hydrate.hydrate_rows(rows[:1], cols, target=target) == [expected]
    plain = _hydrate.hydrate_rows(rows[:1], cols, target=_PlainRow)[0]
    assert isinstance(plain, _PlainRow)
    assert (plain.a, plain.b) == (2, "hi")


def test_hydrate_row_factory_and_oid_compat() -> None:
    reg = Region(region_id=1, code="EU", name="Europe")
    assert _hydrate.hydrate_rows(
        [reg], (make_col("region_id", _oids.OID_INT8),), target=Region
    ) == [reg]
    assert all(
        _hydrate.table_row_factory_for_target(t) is not None
        for t in (Region, Payment, BookingStatusType)
    )
    assert _hydrate.table_row_factory_for_target(_DtoDc) is None
    assert _oids.oids_compatible(_oids.OID_INT4, 20000)
    assert _oids.oids_compatible(20000, _oids.OID_TEXT)
    assert _jsonb_coerce.find_slot_getter(_MinimalSlotStub, "_no_such_slot") is None
    _jsonb_coerce.check_column_oid_drift(Region, "code", _FakeCol(pg_type=""), _oids.OID_INT4)
    _jsonb_coerce.check_column_oid_drift(Region, "code", _FakeCol(pg_type=None), _oids.OID_INT4)


def test_hydrate_json_default_encoders_and_dict_passthrough() -> None:
    assert _hydrate._json_encode_default(timedelta(seconds=90)) == 90.0
    assert _hydrate._json_encode_default(_Color.RED) == "red"
    assert _hydrate._json_encode_default(b"\xca\xfe") == "\\xcafe"
    assert _hydrate._json_encode_default(_DtoDc(a=1, b="x")) == {"a": 1, "b": "x"}
    assert _hydrate._json_encode_default(_DtoPyd(a=1, b="x")) == {"a": 1, "b": "x"}
    with pytest.raises(TypeError, match="Cannot serialize"):
        _hydrate._json_encode_default(object())
    assert _hydrate._row_to_json_obj(_DtoPyd(a=3, b="y"), ("a", "b")) == {"a": 3, "b": "y"}
    assert _hydrate._row_to_json_obj("scalar", ("a",)) == "scalar"
    assert _hydrate._row_to_json_obj({"k": 1}, ("k",)) == {"k": 1}
    cols = (
        make_col("d", _oids.OID_DATE),
        make_col("t", _oids.OID_TIME),
        make_col("tid", _oids.OID_TID),
        make_col("label", _oids.OID_TEXT, 0),
        make_col("missing", _oids.OID_INT4),
    )
    pre: list[object] = [
        {"d": "2000-01-01", "t": "24:00:00.000000", "tid": "(1,2)", "label": "ok", "missing": None}
    ]
    assert json.loads(_hydrate.rows_to_json_bytes(pre, cols)) == pre
    assert json.loads(_hydrate.rows_to_json_bytes([(1, "x")], cols[:2])) == [{"d": 1, "t": "x"}]


@pytest.mark.parametrize(
    ("raw", "col", "expected"),
    [
        ("infinity", _FakeCol(pg_type="timestamptz"), PgInfinity.POSITIVE),
        ("infinity", _FakeCol(pg_type="timestamp with time zone"), PgInfinity.POSITIVE),
        ("-infinity", _FakeCol(pg_type="timestamp"), PgInfinity.NEGATIVE),
        ("2026-01-02 03:04:05", _FakeCol(pg_type="timestamp"), datetime(2026, 1, 2, 3, 4, 5)),
        (
            "2026-01-02 03:04:05",
            _FakeCol(pg_type="timestamp without time zone"),
            datetime(2026, 1, 2, 3, 4, 5),
        ),
        ("2026-01-02", _FakeCol(pg_type="date"), date(2026, 1, 2)),
        ("12:34:56", _FakeCol(pg_type="time"), time(12, 34, 56)),
        ("12:34:56", _FakeCol(pg_type="time without time zone"), time(12, 34, 56)),
        ("12.34", _FakeCol(pg_type="decimal"), Decimal("12.34")),
        ("\\xdead", _FakeCol(pg_type="bytea"), b"\xde\xad"),
        ("plain", _FakeCol(pg_type="bytea"), "plain"),
        ("10.0.0.1", _FakeCol(pg_type="inet", py_type=IPv4Interface), IPv4Interface("10.0.0.1/32")),
        (
            "2001:db8::1",
            _FakeCol(pg_type="inet", py_type=IPv6Interface | None),
            IPv6Interface("2001:db8::1/128"),
        ),
        ("10.0.0.1", _FakeCol(pg_type="inet", py_type=IPv4Address), IPv4Address("10.0.0.1")),
        (123, _FakeCol(pg_type="inet", py_type=IPv4Address), 123),
        ("10.0.0.0/8", _FakeCol(pg_type="cidr"), IPv4Network("10.0.0.0/8")),
        ("(1.5, 2.5)", _FakeCol(pg_type="point"), Point(1.5, 2.5)),
        ("1.5, 2.5", _FakeCol(pg_type="point"), "1.5, 2.5"),
        ("(1.5, 2.5, 3.5)", _FakeCol(pg_type="point"), "(1.5, 2.5, 3.5)"),
        ("(3,4),(1,2)", _FakeCol(pg_type="box"), Box(Point(3.0, 4.0), Point(1.0, 2.0))),
        ("(3,4)", _FakeCol(pg_type="box"), "(3,4)"),
        ("empty", _FakeCol(pg_type="int4range"), Range(empty=True)),
        ("bad", _FakeCol(pg_type="int4range"), "bad"),
        ("[1,)", _FakeCol(pg_type="int4range"), Range(lower=1, upper=None)),
        (
            '["2026-01-01 00:00:00","infinity")',
            _FakeCol(pg_type="tsrange"),
            Range(lower=datetime(2026, 1, 1, 0, 0), upper=PgInfinity.POSITIVE),
        ),
        ("raw_str", _FakeCol(pg_type="jsonb", py_type=_DtoPyd), "raw_str"),
        (
            {"a": 1, "b": "x"},
            _FakeCol(pg_type="jsonb", py_type=_DtoPyd | None),
            _DtoPyd(a=1, b="x"),
        ),
        ({"a": 2, "b": "y"}, _FakeCol(pg_type="jsonb", py_type=_DtoDc), _DtoDc(a=2, b="y")),
        ("A@B.COM", _FakeCol(pg_type="jsonb", type_decorator=LowerEmail()), "a@b.com"),
        ({"a": 1}, _FakeCol(pg_type="jsonb", py_type=dict[str, int]), {"a": 1}),
        ({"a": 1}, _FakeCol(pg_type="json", py_type=dict), {"a": 1}),
        ("12.34", _FakeCol(pg_type="numeric"), Decimal("12.34")),
        (7, _FakeCol(pg_type="numeric"), Decimal(7)),
        (Decimal("9.9"), _FakeCol(pg_type="numeric"), Decimal("9.9")),
        (5, _FakeCol(pg_type="float8"), 5.0),
        (
            "0190a1b2-c3d4-7e5f-8901-23456789abcd",
            _FakeCol(pg_type="uuid"),
            UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd"),
        ),
        (None, _FakeCol(pg_type="text"), None),
    ],
)
def test_jsonb_coerce_cases(raw: object, col: _FakeCol, expected: object) -> None:
    assert _jsonb_coerce.coerce_jsonb_table_value(raw, col) == expected


def test_jsonb_coerce_identity_and_helpers() -> None:
    for val, pg_t in (
        (Point(1.5, 2.5), "point"),
        (Box(Point(3.0, 4.0), Point(1.0, 2.0)), "box"),
        (Range(1, 5), "int4range"),
    ):
        assert _jsonb_coerce.coerce_jsonb_table_value(val, _FakeCol(pg_type=pg_t)) is val
    assert _jsonb_coerce._coerce_range("[1,2)", "unknownrange") == "[1,2)"


def test_targets_post_specs_and_model_instantiation() -> None:
    assert _rp.apply_field_post(None, (None, None, False, False, None, "col")) is None
    assert (
        _rp.apply_field_post(PgInfinity.POSITIVE, (None, None, False, False, None, "col"))
        is PgInfinity.POSITIVE
    )
    for val, spec, pat in (
        (None, (None, None, True, False, None, "col"), "NULL"),
        (PgInfinity.POSITIVE, (None, None, False, True, None, "col"), "PgInfinity"),
        (
            Interval(months=1, days=0, microseconds=0),
            (None, None, False, False, "timedelta", "iv"),
            "non-zero months",
        ),
    ):
        with pytest.raises(ValueError, match=pat):
            _rp.apply_field_post(val, spec)
    assert _rp.apply_field_post(
        Interval(months=0, days=2, microseconds=500), (None, None, False, False, "timedelta", "iv")
    ) == timedelta(days=2, microseconds=500)
    assert _rp.apply_field_post(
        timedelta(days=1, seconds=2, microseconds=3),
        (None, None, False, False, "pg_interval", "iv"),
    ) == Interval(months=0, days=1, microseconds=2_000_003)
    assert _rp.apply_field_post(42, (None, None, False, False, "timedelta", "iv")) == 42
    assert (
        _rp.apply_field_post("A@B.COM", (None, LowerEmail(), False, False, None, "email"))
        == "a@b.com"
    )
    assert _rp.apply_field_post("red", (_Color, None, False, False, None, "c")) is _Color.RED
    assert _rp.apply_field_post(_Color.RED, (_Color, None, False, False, None, "c")) is _Color.RED

    cols = (make_col("a", _oids.OID_INT4), make_col("b", _oids.OID_TEXT))
    for cls, exp in (
        (_DtoDc, _DtoDc(a=1, b="x")),
        (_DtoNt, _DtoNt(a=1, b="x")),
        (_DtoPyd, _DtoPyd(a=1, b="x")),
    ):
        assert _rp.row_maker(cls, cols)((1, "x")) == exp
    plain = _rp.row_maker(_PlainRow, cols)((1, "x"))
    assert isinstance(plain, _PlainRow)
    assert (plain.a, plain.b) == (1, "x")
    assert _rp.hydrate(FlatIntoTarget(model_cls=_DtoDc, posts=()), [(1, "x")], cols) == [
        _DtoDc(a=1, b="x")
    ]
    assert _rp.hydrate(
        TuplePostTarget(posts=(None, (_Color, None, False, False, None, "c"))), [(1, "blue")], cols
    ) == [(1, _Color.BLUE)]


def test_targets_table_sti_typetable_and_mask_fallbacks() -> None:
    assert _rp.row_maker(BookingStatusType, (make_col("booking_status_type_id", _oids.OID_INT4),))(
        (1,)
    ) == BookingStatusType(1)
    assert _rp.row_maker(BookingStatusType, (make_col("other_col", _oids.OID_INT4),))(
        (1,)
    ) == BookingStatusType(1)
    sti_cols = (
        make_col("payment_id", _oids.OID_INT8),
        make_col("payment_method_type_id", _oids.OID_INT4),
        make_col("xmin", _oids.OID_XID),
        make_col("unknown_col", _oids.OID_TEXT),
        make_col("card_last4", _oids.OID_TEXT),
    )
    p_card = _rp.row_maker(Payment, sti_cols)((1, 1, 100, "ignored", "4242"))
    assert isinstance(p_card, CardPayment)
    assert p_card.payment_method_type_id is PaymentMethodType.CARD
    assert p_card._pg_xmin == 100
    assert p_card.card_last4 == "4242"

    short_cols = (
        make_col("payment_id", _oids.OID_INT8),
        make_col("payment_method_type_id", _oids.OID_INT4),
    )
    mk_short = _rp.row_maker(Payment, short_cols)
    assert isinstance(mk_short((2, PaymentMethodType.CARD)), CardPayment)
    assert type(mk_short((3, None))) is Payment
    with pytest.raises(ValueError, match="Schema drift"):
        _rp.row_maker(Payment, (make_col("card_last4", _oids.OID_INT4),))


def test_targets_include_slots_jsonb_columnar_and_scalar() -> None:
    @dataclass(frozen=True, slots=True)
    class _Wrap:
        items: Any

    def _eval_inc(
        inc: NestedIncludeSlot, row: tuple[object, ...]
    ) -> list[object] | tuple[object, ...]:
        plan = NestedIntoPlan(
            model_cls=_Wrap,
            is_table=False,
            optional=False,
            presence_indices=(),
            scalars=(),
            children=(),
            includes=(inc,),
        )
        res = _rp.hydrate(NestedIntoTarget(plan=plan), [row], ())
        assert isinstance(res[0], _Wrap)
        out = res[0].items
        assert isinstance(out, (list, tuple))
        return out

    assert _eval_inc(_make_inc(col_indices=(), as_tuple=False), ()) == []
    assert _eval_inc(_make_inc(col_indices=(), as_tuple=True), ()) == ()
    inc_j = _make_inc(
        col_indices=(0,),
        col_names=("a", "b"),
        elem_cls=_DtoDc,
        is_jsonb_rows=True,
        post_specs=(None,),
        as_tuple=True,
    )
    assert _eval_inc(inc_j, ([{"a": 1, "b": "x"}, [2, "y"], None],)) == (
        _DtoDc(a=1, b="x"),
        _DtoDc(a=2, b="y"),
    )
    assert _eval_inc(inc_j, (None,)) == ()
    assert _eval_inc(
        _make_inc(col_indices=(0,), col_names=("a", "b"), elem_cls=tuple, is_jsonb_rows=True),
        ([[1]],),
    ) == [(1, None)]
    tbl_items = _eval_inc(
        _make_inc(
            col_indices=(0,),
            col_names=("region_id", "code", "name"),
            elem_cls=Region,
            is_jsonb_rows=True,
        ),
        ([{"region_id": 1, "code": "EU", "name": "Europe"}],),
    )
    assert isinstance(tbl_items[0], Region)
    assert tbl_items[0].code == "EU"
    inc_ce = _make_inc(col_indices=(0, 1), col_names=("a", "b"), elem_cls=_DtoDc)
    assert _eval_inc(inc_ce, (None, None)) == []
    assert _eval_inc(inc_ce, ([1], ["x"])) == [_DtoDc(a=1, b="x")]
    assert _eval_inc(
        _make_inc(col_indices=(0, 1), col_names=(), elem_cls=_DtoDc), ([1, 2], ["x", "y"])
    ) == [(1, "x"), (2, "y")]
    inc_sc = _make_inc(col_indices=(0,), post_specs=((_Color, None, False, False, None, "c"),))
    assert _eval_inc(inc_sc, (["red"],)) == [_Color.RED]
    assert _eval_inc(inc_sc, (None,)) == []
    assert _eval_inc(_make_inc(col_indices=(0,)), ([1, 2],)) == [1, 2]


def test_targets_nested_plans_oid_drift_and_null_rules() -> None:
    assert _oids.oids_compatible(0, _oids.OID_TEXT)
    assert _oids.oids_compatible(_oids.OID_TEXT, _oids.OID_VARCHAR)
    assert not _oids.oids_compatible(_oids.OID_INT4, _oids.OID_TEXT)
    _jsonb_coerce.check_column_oid_drift(Region, "x", None, _oids.OID_TEXT)
    _jsonb_coerce.check_column_oid_drift(Region, "x", Guest.email, _oids.OID_INT4)
    _jsonb_coerce.check_column_oid_drift(Region, "x", _FakeCol(pg_type=""), _oids.OID_INT4)
    with pytest.raises(ValueError, match="Schema drift"):
        _jsonb_coerce.check_column_oid_drift(Region, "region_id", Region.region_id, _oids.OID_TEXT)

    cols_ok_tt = (make_col("booking_status_type_id", _oids.OID_INT4),)
    tt_plan = NestedIntoPlan(
        model_cls=BookingStatusType,
        is_table=True,
        optional=False,
        presence_indices=(0,),
        scalars=(NestedScalarSlot(field_name="booking_status_type_id", col_index=0),),
        children=(),
    )
    assert _rp.hydrate(NestedIntoTarget(plan=tt_plan), [(1,)], cols_ok_tt) == [BookingStatusType(1)]
    with pytest.raises(ValueError, match="Schema drift hydrating TypeTable"):
        _rp.row_maker(
            NestedIntoTarget(plan=tt_plan), (make_col("booking_status_type_id", _oids.OID_TEXT),)
        )
    with pytest.raises(ValueError, match="TypeTable"):
        _rp.hydrate(NestedIntoTarget(plan=tt_plan), [(None,)], cols_ok_tt)

    reg_req = NestedIntoPlan(
        model_cls=Region,
        is_table=True,
        optional=False,
        presence_indices=(0,),
        scalars=(NestedScalarSlot(field_name="region_id", col_index=0),),
        children=(),
    )
    with pytest.raises(ValueError, match="nested table"):
        _rp.hydrate(
            NestedIntoTarget(plan=reg_req), [(None,)], (make_col("region_id", _oids.OID_INT8),)
        )
    reg_opt = NestedIntoPlan(
        model_cls=Region,
        is_table=True,
        optional=True,
        presence_indices=(0,),
        scalars=(NestedScalarSlot(field_name="region_id", col_index=0),),
        children=(),
    )
    assert _rp.hydrate(NestedIntoTarget(plan=reg_opt), [(None,)], ()) == [None]

    @dataclass(slots=True)
    class _OuterDto:
        inner: _DtoDc | None
        items: list[int]
        tag: _Color

    inner_plan = NestedIntoPlan(
        model_cls=_DtoDc,
        is_table=False,
        optional=True,
        presence_indices=(),
        scalars=(
            NestedScalarSlot(field_name="a", col_index=0),
            NestedScalarSlot(field_name="b", col_index=1),
        ),
        children=(),
    )
    outer_plan = NestedIntoPlan(
        model_cls=_OuterDto,
        is_table=False,
        optional=False,
        presence_indices=(),
        scalars=(
            NestedScalarSlot(
                field_name="tag", col_index=3, post=(_Color, None, False, False, None, "tag")
            ),
        ),
        children=(("inner", inner_plan),),
        includes=(_make_inc(field_name="items", col_indices=(2,)),),
        field_order=("inner", "items", "tag"),
    )
    assert _rp.hydrate(NestedIntoTarget(plan=outer_plan), [(None, None, [1, 2], "red")], ()) == [
        _OuterDto(inner=None, items=[1, 2], tag=_Color.RED)
    ]


def test_pg_codecs_copy_and_array_fastpath_edge_cases() -> None:
    codecs_mod = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
    o = codecs_mod.oids
    assert codecs_mod.prepare_copy_rows([], (o.OID_INT4,)) == []
    with pytest.raises(ValueError, match="Expected 1 columns per COPY row"):
        codecs_mod.prepare_copy_rows([(1, 2)], (o.OID_INT4,))
    assert codecs_mod.prepare_copy_rows(
        [("alpha", True), ("beta", False)], (o.OID_TEXT, o.OID_BOOL)
    ) == [("alpha", True), ("beta", False)]
    with pytest.raises(OverflowError):
        codecs_mod.prepare_copy_rows([(2**40,)], (o.OID_INT4,))
    res_f8 = codecs_mod.normalize_param([1.5, 2], o.OID_FLOAT8_ARRAY)
    assert isinstance(res_f8, codecs_mod._TypedArray)
    assert res_f8.items == [1.5, 2.0]

    amap = importlib.import_module("pgdorm.runtime._primitives._driver_conn")._template_adapters()
    assert isinstance(amap, AdaptersMap)
    tx = Transformer(amap)
    dt_utc = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
    u1, u2 = (
        UUID("11111111-2222-3333-4444-555555555555"),
        UUID("66666666-7777-8888-9999-aaaaaaaaaaaa"),
    )
    for arr_oid, raw_vals in (
        (o.OID_BOOL_ARRAY, [True, False]),
        (o.OID_BOOL_ARRAY, [True, None, False]),
        (o.OID_INT2_ARRAY, [1, -2, 32767]),
        (o.OID_INT4_ARRAY, [10, 20, 30]),
        (o.OID_INT4_ARRAY, [10, None, -5]),
        (o.OID_INT8_ARRAY, [1, 2**40]),
        (o.OID_FLOAT4_ARRAY, [1.5, 2.5]),
        (o.OID_FLOAT8_ARRAY, [1.5, None, 2.5]),
        (o.OID_UUID_ARRAY, [u1, u2]),
        (o.OID_UUID_ARRAY, [u1, None, u2]),
        (o.OID_TIMESTAMPTZ_ARRAY, [dt_utc]),
        (o.OID_TIMESTAMPTZ_ARRAY, [dt_utc, None]),
        (o.OID_DATE_ARRAY, [date(2026, 1, 1), date(2026, 1, 2)]),
        (o.OID_NUMERIC_ARRAY, [Decimal("1.25"), Decimal("2.50")]),
        (o.OID_NUMERIC_ARRAY, [Decimal("1.25"), None]),
        (o.OID_TEXT_ARRAY, ["alpha", "beta"]),
        (o.OID_TEXT_ARRAY, ["alpha", None, "beta"]),
        (o.OID_TEXT_ARRAY, []),
        (o.OID_INT4_ARRAY, []),
    ):
        wrapped = codecs_mod.normalize_param(raw_vals, arr_oid)
        assert isinstance(wrapped, codecs_mod._TypedArray)
        dumper = tx.get_dumper(wrapped, PyFormat.AUTO)
        assert dumper.format == pq.Format.BINARY
        wire = dumper.dump(wrapped)
        assert wire is not None
        assert tx.get_loader(arr_oid, pq.Format.BINARY).load(wire) == raw_vals

    raw_i4 = codecs_mod.normalize_param([1, None, 3], o.OID_INT4_ARRAY)
    assert tx.get_dumper(raw_i4, PyFormat.TEXT).dump(raw_i4) == b"{1,NULL,3}"
    for vals, arr_oid, exc_cls, pat in (
        ([1, 2**40], o.OID_INT4_ARRAY, OverflowError, None),
        ([None, 2**40], o.OID_INT4_ARRAY, OverflowError, None),
        ([datetime(2026, 1, 1)], o.OID_TIMESTAMPTZ_ARRAY, TypeError, "timezone-aware"),
        ([None, datetime(2026, 1, 1)], o.OID_TIMESTAMPTZ_ARRAY, TypeError, "timezone-aware"),
    ):
        with pytest.raises(exc_cls, match=pat):
            codecs_mod.normalize_param(vals, arr_oid)
    for vals, arr_oid in (
        ([dt_utc, PgInfinity.POSITIVE], o.OID_TIMESTAMPTZ_ARRAY),
        ([["a", "b"], ["c", None]], o.OID_TEXT_ARRAY),
    ):
        w = codecs_mod.normalize_param(vals, arr_oid)
        assert isinstance(w, codecs_mod._TypedArray)
        assert tx.get_dumper(w, PyFormat.BINARY).dump(w) is not None


def test_row_program_widths_and_tuple_arity() -> None:
    cols_2 = (make_col("a", _oids.OID_INT4), make_col("b", _oids.OID_TEXT))
    assert _rp.hydrate(TuplePostTarget(posts=(None, None)), [(1, "a"), (2, "b")], cols_2) == [
        (1, "a"),
        (2, "b"),
    ]
    spec = (_Color, None, False, False, None, "color")
    assert _rp.hydrate(TuplePostTarget(posts=(None, spec)), [(1, "red")], cols_2) == [
        (1, _Color.RED)
    ]
    for specs, rows in (
        ((None, None), [(1,)]),
        ((None, spec), [(1, "red", "extra")]),
    ):
        with pytest.raises(ValueError, match="Row arity"):
            _rp.hydrate(TuplePostTarget(posts=specs), rows, ())
