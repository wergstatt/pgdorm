"""Unit tests covering row hydration, JSON serialization, JSONB coercion, and target plans."""

import importlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from ipaddress import IPv4Address, IPv4Interface, IPv4Network, IPv6Interface
from typing import ClassVar, NamedTuple
from uuid import UUID

import pydantic
import pytest

from pgdorm.enums import PgInfinity
from pgdorm.model import Box, Interval, Point, Range
from tests.test_support.dorm import (
    BookingStatusType,
    CardPayment,
    Guest,
    LowerEmail,
    Payment,
    PaymentMethodType,
    Region,
)

_hydrate = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_hydrate_json = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_jsonb_coerce = importlib.import_module("pgdorm.runtime._primitives._hydrate_jsonb_coerce")
_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_targets = importlib.import_module("pgdorm.runtime._primitives._hydrate_targets")
_wire_types = importlib.import_module("pgdorm.runtime._primitives._wire_types")

ColumnDesc = _wire_types.ColumnDesc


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
        self.a = a
        self.b = b


class _MinimalSlotStub:
    __slots__ = ("val", "xmin")

    def __init__(self, val: object = None, xmin: object = None) -> None:
        self.val = val
        self.xmin = xmin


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
        self.pg_type = pg_type
        self.py_type = py_type
        self.type_decorator = type_decorator
        self.enum_type = enum_type
        if slot_name is not None:
            self._slot_name = slot_name
        if attr_name is not None:
            self.attr_name = attr_name
        self.is_discriminator = is_discriminator


class _IncSpec:
    def __init__(
        self,
        *,
        col_indices: tuple[int, ...] = (),
        col_names: tuple[str, ...] = (),
        elem_cls: type[object] = object,
        is_jsonb_rows: bool = False,
        post_specs: tuple[object, ...] = (),
        as_tuple: bool = False,
    ) -> None:
        self.col_indices = col_indices
        self.col_names = col_names
        self.elem_cls = elem_cls
        self.is_jsonb_rows = is_jsonb_rows
        self.post_specs = post_specs
        self.as_tuple = as_tuple


def _col(name: str, oid: int, fmt: int = 1) -> _wire_types.ColumnDesc:
    return ColumnDesc(name=name, type_oid=oid, format_code=fmt)


def _mul10(val: object) -> int:
    assert isinstance(val, int)
    return val * 10


def _add10(val: object) -> int:
    assert isinstance(val, int)
    return val + 10


# ---------------------------------------------------------------------------
# _hydrate.py
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_hydrate_col_decorators_callable_and_model_targets() -> None:
    cols = (_col("a", _oids.OID_INT4), _col("b", _oids.OID_TEXT))
    rows_dec: list[object] = [(2, "hi"), (None, "ok")]

    # Empty decorators list vs all-None decorators vs active decorator
    out_none = _hydrate.hydrate_rows(rows_dec, cols, col_decorators=(None, None))
    assert out_none == [(2, "hi"), (None, "ok")]

    out_dec = _hydrate.hydrate_rows(rows_dec, cols, col_decorators=(_mul10, None))
    assert out_dec == [(20, "hi"), (None, "ok")]

    # Callable non-type target
    assert _hydrate.hydrate_rows(rows_dec[:1], cols, target=lambda r: f"{r[0]}:{r[1]}") == ["2:hi"]

    # Dataclass, NamedTuple, Pydantic, and fallback target in _hydrate_model_rows
    assert _hydrate.hydrate_rows(rows_dec[:1], cols, target=_DtoDc) == [_DtoDc(a=2, b="hi")]
    assert _hydrate.hydrate_rows(rows_dec[:1], cols, target=_DtoNt) == [_DtoNt(a=2, b="hi")]
    assert _hydrate.hydrate_rows(rows_dec[:1], cols, target=_DtoPyd) == [_DtoPyd(a=2, b="hi")]
    assert _hydrate.hydrate_rows(rows_dec[:1], cols, target=_PlainRow) == [(2, "hi")]


@pytest.mark.unit
def test_hydrate_slot_setter_fallbacks_and_oid_compat() -> None:
    xmin_setter = _hydrate._resolve_slot_setter(_MinimalSlotStub, "xmin", None)
    val_setter = _hydrate._resolve_slot_setter(_MinimalSlotStub, "val", _FakeCol(attr_name="val"))
    inst = _MinimalSlotStub()
    xmin_setter(inst, 77)
    val_setter(inst, "abc")
    assert inst.xmin == 77
    assert inst.val == "abc"

    cols = (_col("val", _oids.OID_TEXT), _col("xmin", _oids.OID_XID))
    ctor = _hydrate.build_table_tuple_hydrator(_MinimalSlotStub, cols)
    first = ctor(("hello", 55))
    assert isinstance(first, _MinimalSlotStub)
    assert first.val == "hello"
    assert first.xmin == 55

    # Decorator merging on build_table_tuple_hydrator (plain + post + extra)
    ctor_dec = _hydrate.build_table_tuple_hydrator(
        _MinimalSlotStub, cols, col_decorators=(lambda s: f"{s}!", _add10)
    )
    second = ctor_dec(("hi", 5))
    assert isinstance(second, _MinimalSlotStub)
    assert second.val == "hi!"
    assert second.xmin == 15

    # Pre-hydrated fast path & table_row_factory_for_target
    reg = Region(region_id=1, code="EU", name="Europe")
    assert _hydrate.hydrate_rows([reg], (_col("region_id", _oids.OID_INT8),), target=Region) == [
        reg
    ]
    assert _hydrate.table_row_factory_for_target(Region) is not None
    assert _hydrate.table_row_factory_for_target(Payment) is None
    assert _hydrate.table_row_factory_for_target(BookingStatusType) is None
    assert _hydrate.table_row_factory_for_target(_DtoDc) is None

    # oids_compatible with custom OID >= 16384 and check_column_oid_drift empty/None pg_type
    assert _oids.oids_compatible(_oids.OID_INT4, 20000) is True
    assert _oids.oids_compatible(20000, _oids.OID_TEXT) is True
    assert _jsonb_coerce.find_slot_getter(_MinimalSlotStub, "_no_such_slot") is None

    _jsonb_coerce.check_column_oid_drift(Region, "code", _FakeCol(pg_type=""), _oids.OID_INT4)
    _jsonb_coerce.check_column_oid_drift(Region, "code", _FakeCol(pg_type=None), _oids.OID_INT4)


# ---------------------------------------------------------------------------
# _hydrate_json.py
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_hydrate_json_default_encoders_and_dict_passthrough() -> None:
    assert _hydrate_json._json_encode_default(timedelta(seconds=90)) == 90.0
    assert _hydrate_json._json_encode_default(_Color.RED) == "red"
    assert _hydrate_json._json_encode_default(b"\xca\xfe") == "\\xcafe"
    assert _hydrate_json._json_encode_default(_DtoDc(a=1, b="x")) == {"a": 1, "b": "x"}
    assert _hydrate_json._json_encode_default(_DtoPyd(a=1, b="x")) == {"a": 1, "b": "x"}

    with pytest.raises(TypeError, match="Cannot serialize"):
        _hydrate_json._json_encode_default(object())

    assert _hydrate_json._row_to_json_obj(_DtoPyd(a=3, b="y"), ("a", "b")) == {"a": 3, "b": "y"}
    assert _hydrate_json._row_to_json_obj("scalar", ("a",)) == "scalar"
    assert _hydrate_json._row_to_json_obj({"k": 1}, ("k",)) == {"k": 1}

    cols = (
        _col("d", _oids.OID_DATE, fmt=1),
        _col("t", _oids.OID_TIME, fmt=1),
        _col("tid", _oids.OID_TID, fmt=1),
        _col("label", _oids.OID_TEXT, fmt=0),
        _col("missing", _oids.OID_INT4, fmt=1),
    )
    pre_dicts: list[object] = [
        {"d": "2000-01-01", "t": "24:00:00.000000", "tid": "(1,2)", "label": "ok", "missing": None}
    ]
    assert json.loads(_hydrate.rows_to_json_bytes(pre_dicts, cols)) == pre_dicts
    assert json.loads(_hydrate.decoded_rows_to_json_bytes([(1, "x")], cols[:2])) == [
        {"d": 1, "t": "x"}
    ]


# ---------------------------------------------------------------------------
# _hydrate_jsonb_coerce.py
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_jsonb_coerce_temporal_network_geometry_range_json_numeric() -> None:
    coerce = _jsonb_coerce.coerce_jsonb_table_value

    # Datetime / date infinities & canonical PG temporal/numeric aliases
    assert coerce("infinity", _FakeCol(pg_type="timestamptz")) is PgInfinity.POSITIVE
    assert coerce("infinity", _FakeCol(pg_type="timestamp with time zone")) is PgInfinity.POSITIVE
    assert coerce("-infinity", _FakeCol(pg_type="timestamp")) is PgInfinity.NEGATIVE
    assert coerce("2026-01-02 03:04:05", _FakeCol(pg_type="timestamp")) == datetime(
        2026, 1, 2, 3, 4, 5
    )
    assert coerce("2026-01-02 03:04:05", _FakeCol(pg_type="timestamp without time zone")) == (
        datetime(2026, 1, 2, 3, 4, 5)
    )
    assert coerce("2026-01-02", _FakeCol(pg_type="date")) == date(2026, 1, 2)
    assert coerce("12:34:56", _FakeCol(pg_type="time")) == time(12, 34, 56)
    assert coerce("12:34:56", _FakeCol(pg_type="time without time zone")) == time(12, 34, 56)
    assert coerce("12.34", _FakeCol(pg_type="decimal")) == Decimal("12.34")

    # bytea: hex string vs non-hex passthrough
    assert coerce("\\xdead", _FakeCol(pg_type="bytea")) == b"\xde\xad"
    assert coerce("plain", _FakeCol(pg_type="bytea")) == "plain"

    # inet: direct interface type, optional interface union, non-interface, non-str passthrough
    assert coerce("10.0.0.1", _FakeCol(pg_type="inet", py_type=IPv4Interface)) == IPv4Interface(
        "10.0.0.1/32"
    )
    assert coerce(
        "2001:db8::1", _FakeCol(pg_type="inet", py_type=IPv6Interface | None)
    ) == IPv6Interface("2001:db8::1/128")
    assert coerce("10.0.0.1", _FakeCol(pg_type="inet", py_type=IPv4Address)) == IPv4Address(
        "10.0.0.1"
    )
    assert coerce(123, _FakeCol(pg_type="inet", py_type=IPv4Address)) == 123
    assert coerce("10.0.0.0/8", _FakeCol(pg_type="cidr")) == IPv4Network("10.0.0.0/8")

    # point & box: valid, already-typed, malformed strings
    pt = Point(1.5, 2.5)
    assert coerce(pt, _FakeCol(pg_type="point")) is pt
    assert coerce("(1.5, 2.5)", _FakeCol(pg_type="point")) == pt
    assert coerce("1.5, 2.5", _FakeCol(pg_type="point")) == "1.5, 2.5"
    assert coerce("(1.5, 2.5, 3.5)", _FakeCol(pg_type="point")) == "(1.5, 2.5, 3.5)"

    bx = Box(Point(3.0, 4.0), Point(1.0, 2.0))
    assert coerce(bx, _FakeCol(pg_type="box")) is bx
    assert coerce("(3,4),(1,2)", _FakeCol(pg_type="box")) == bx
    assert coerce("(3,4)", _FakeCol(pg_type="box")) == "(3,4)"

    # range: already Range, empty, malformed, unbounded, quoted, no-comma split, unknown pg_type
    rng = Range(1, 5)
    assert coerce(rng, _FakeCol(pg_type="int4range")) is rng
    assert coerce("empty", _FakeCol(pg_type="int4range")) == Range(empty=True)
    assert coerce("bad", _FakeCol(pg_type="int4range")) == "bad"
    assert coerce("[1,)", _FakeCol(pg_type="int4range")) == Range(lower=1, upper=None)
    assert coerce('["2026-01-01 00:00:00","infinity")', _FakeCol(pg_type="tsrange")) == Range(
        lower=datetime(2026, 1, 1, 0, 0), upper=PgInfinity.POSITIVE
    )
    assert _jsonb_coerce._split_range_bounds("nocomma") == ("nocomma", "")
    assert _jsonb_coerce._coerce_range("[1,2)", "unknownrange") == "[1,2)"

    # typed json: non-dict/list passthrough, Optional[Model], dataclass, type_decorator, plain dict
    assert coerce("raw_str", _FakeCol(pg_type="jsonb", py_type=_DtoPyd)) == "raw_str"
    assert coerce({"a": 1, "b": "x"}, _FakeCol(pg_type="jsonb", py_type=_DtoPyd | None)) == (
        _DtoPyd(a=1, b="x")
    )
    assert coerce({"a": 2, "b": "y"}, _FakeCol(pg_type="jsonb", py_type=_DtoDc)) == _DtoDc(
        a=2, b="y"
    )
    assert coerce("A@B.COM", _FakeCol(pg_type="jsonb", type_decorator=LowerEmail())) == "a@b.com"
    assert coerce({"a": 1}, _FakeCol(pg_type="jsonb", py_type=dict[str, int])) == {"a": 1}
    assert coerce({"a": 1}, _FakeCol(pg_type="json", py_type=dict)) == {"a": 1}

    # numeric: str, int/float, Decimal passthrough, uuid & float
    assert coerce("12.34", _FakeCol(pg_type="numeric")) == Decimal("12.34")
    assert coerce(7, _FakeCol(pg_type="numeric")) == Decimal(7)
    assert coerce(Decimal("9.9"), _FakeCol(pg_type="numeric")) == Decimal("9.9")
    assert coerce(5, _FakeCol(pg_type="float8")) == 5.0
    u = UUID("0190a1b2-c3d4-7e5f-8901-23456789abcd")
    assert coerce(str(u), _FakeCol(pg_type="uuid")) == u
    assert coerce(None, _FakeCol(pg_type="text")) is None


# ---------------------------------------------------------------------------
# _hydrate_targets.py
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_targets_post_specs_and_model_instantiation() -> None:
    # _coerce_interval_post & apply_field_post
    assert _targets.apply_field_post(42, None) == 42
    assert _targets.apply_field_post(None, (None, None, False, False, None, "col")) is None
    with pytest.raises(ValueError, match="NULL"):
        _targets.apply_field_post(None, (None, None, True, False, None, "col"))

    assert (
        _targets.apply_field_post(PgInfinity.POSITIVE, (None, None, False, False, None, "col"))
        is PgInfinity.POSITIVE
    )
    with pytest.raises(ValueError, match="PgInfinity"):
        _targets.apply_field_post(PgInfinity.POSITIVE, (None, None, False, True, None, "col"))

    assert _targets.apply_field_post(
        Interval(months=0, days=2, microseconds=500),
        (None, None, False, False, "timedelta", "iv"),
    ) == timedelta(days=2, microseconds=500)
    with pytest.raises(ValueError, match="non-zero months"):
        _targets.apply_field_post(
            Interval(months=1, days=0, microseconds=0),
            (None, None, False, False, "timedelta", "iv"),
        )
    assert _targets.apply_field_post(
        timedelta(days=1, seconds=2, microseconds=3),
        (None, None, False, False, "pg_interval", "iv"),
    ) == Interval(months=0, days=1, microseconds=2_000_003)

    # Type decorator + Enum coercion (both raw and already-enum)
    assert (
        _targets.apply_field_post("A@B.COM", (None, LowerEmail(), False, False, None, "email"))
        == "a@b.com"
    )
    assert _targets.apply_field_post("red", (_Color, None, False, False, None, "c")) is _Color.RED
    assert (
        _targets.apply_field_post(_Color.RED, (_Color, None, False, False, None, "c")) is _Color.RED
    )

    # instantiate_row_model across dataclass, NamedTuple, Pydantic, plain class
    assert _targets.instantiate_row_model(_DtoDc, {"a": 1, "b": "x"}) == _DtoDc(a=1, b="x")
    assert _targets.instantiate_row_model(_DtoNt, {"a": 1, "b": "x"}) == _DtoNt(a=1, b="x")
    assert _targets.instantiate_row_model(_DtoPyd, {"a": 1, "b": "x"}) == _DtoPyd(a=1, b="x")
    plain = _targets.instantiate_row_model(_PlainRow, {"a": 1, "b": "x"})
    assert isinstance(plain, _PlainRow)
    assert plain.a == 1
    assert plain.b == "x"

    # hydrate_flat_into & hydrate_tuple_post
    cols = (_col("a", _oids.OID_INT4), _col("b", _oids.OID_TEXT))
    assert _targets.hydrate_flat_into((_DtoDc, {}), [(1, "x")], cols) == [_DtoDc(a=1, b="x")]
    assert _targets.hydrate_tuple_post(
        (None, (_Color, None, False, False, None, "c")), [(1, "blue")]
    ) == [(1, _Color.BLUE)]


@pytest.mark.unit
def test_targets_table_sti_typetable_and_mask_fallbacks() -> None:
    # TypeTable with pk present and pk absent (fallback to first value)
    assert _targets.instantiate_table_from_dict(
        BookingStatusType, {"booking_status_type_id": 1}
    ) == BookingStatusType(1)
    assert _targets.instantiate_table_from_dict(
        BookingStatusType, {"other_col": 1}
    ) == BookingStatusType(1)

    # STI resolution: exact variant match, raw int coerced via enum_cls, missing/unmatched fallback
    p_card = _targets.instantiate_table_from_dict(
        Payment,
        {
            "payment_id": 1,
            "payment_method_type_id": 1,
            "xmin": 100,
            "unknown_col": "ignored",
            "card_last4": "4242",
        },
    )
    assert isinstance(p_card, CardPayment)
    assert p_card.payment_method_type_id is PaymentMethodType.CARD

    p_direct = _targets.instantiate_table_from_dict(
        Payment,
        {"payment_id": 2, "payment_method_type_id": PaymentMethodType.CARD},
    )
    assert isinstance(p_direct, CardPayment)

    p_unmatched = _targets.instantiate_table_from_dict(
        Payment,
        {"payment_id": 3, "payment_method_type_id": None},
    )
    assert type(p_unmatched) is Payment

    # _match_variant: non-IntEnum coercion and unmatched fallback
    assert _targets._match_variant({_Color.RED: CardPayment}, "red", _Color) is CardPayment
    assert _targets._match_variant({1: CardPayment}, 999, None) is None

    # Stub class without _pg_xmin / _pg_supplied_mask / _pg_omitted_mask / column slot
    class _StubNoMeta:
        __pg_columns__: ClassVar[dict[str, object]] = {
            "missing_slot": _FakeCol(slot_name="_col_missing_slot")
        }
        __pg_col_bits__: ClassVar[dict[str, int]] = {"missing_slot": 1}

    stub_a = _targets.instantiate_table_from_dict(_StubNoMeta, {"xmin": 1, "missing_slot": "v"})
    stub_b = _targets.instantiate_table_from_dict(_StubNoMeta, {"missing_slot": "v"})
    assert isinstance(stub_a, _StubNoMeta)
    assert isinstance(stub_b, _StubNoMeta)

    # decode_sti_table_rows with and without col_decorators
    cols = (_col("payment_id", _oids.OID_INT8), _col("payment_method_type_id", _oids.OID_INT4))
    res_plain = _targets.decode_sti_table_rows(Payment, [(1, 1)], cols)
    assert isinstance(res_plain[0], CardPayment)
    res_dec = _targets.decode_sti_table_rows(
        Payment,
        [(1, 1), (None, 1)],
        cols,
        col_decorators=(_add10, None),
    )
    first_pay, second_pay = res_dec[0], res_dec[1]
    assert isinstance(first_pay, Payment)
    assert isinstance(second_pay, Payment)
    assert first_pay.payment_id == 11
    assert second_pay.payment_id is None


@pytest.mark.unit
def test_targets_include_slots_jsonb_columnar_and_scalar() -> None:
    # Empty col_indices: as_tuple False vs True
    assert _targets._eval_include_slot(_IncSpec(col_indices=(), as_tuple=False), ()) == []
    assert _targets._eval_include_slot(_IncSpec(col_indices=(), as_tuple=True), ()) == ()

    # JSONB rows: dict, list (with short list), non-dict/list scalar, None skipped, non-list root
    inc_jsonb = _IncSpec(
        col_indices=(0,),
        col_names=("a", "b"),
        elem_cls=_DtoDc,
        is_jsonb_rows=True,
        post_specs=(None,),
        as_tuple=True,
    )
    assert _targets._eval_include_slot(
        inc_jsonb, ([{"a": 1, "b": "x"}, [2, "y"], None, "raw_item"],)
    ) == (_DtoDc(a=1, b="x"), _DtoDc(a=2, b="y"), "raw_item")
    assert _targets._eval_include_slot(inc_jsonb, (None,)) == ()

    # JSONB into tuple & Table
    inc_tuple = _IncSpec(col_indices=(0,), col_names=("a", "b"), elem_cls=tuple, is_jsonb_rows=True)
    assert _targets._eval_include_slot(inc_tuple, ([[1]],)) == [(1, None)]

    inc_tbl = _IncSpec(
        col_indices=(0,),
        col_names=("region_id", "code", "name"),
        elem_cls=Region,
        is_jsonb_rows=True,
    )
    tbl_items = _targets._eval_include_slot(
        inc_tbl, ([{"region_id": 1, "code": "EU", "name": "Europe"}],)
    )
    assert isinstance(tbl_items[0], Region)
    assert tbl_items[0].code == "EU"

    # Columnar include: empty arrays, matching col_names, mismatched col_names (raw tuple)
    inc_col_empty = _IncSpec(col_indices=(0, 1), col_names=("a", "b"), elem_cls=_DtoDc)
    assert _targets._eval_include_slot(inc_col_empty, (None, None)) == []
    assert _targets._eval_include_slot(inc_col_empty, ([1], ["x"])) == [_DtoDc(a=1, b="x")]

    inc_col_raw = _IncSpec(col_indices=(0, 1), col_names=(), elem_cls=_DtoDc)
    assert _targets._eval_include_slot(inc_col_raw, ([1, 2], ["x", "y"])) == [
        (1, "x"),
        (2, "y"),
    ]

    # Single-column scalar include: list with post_spec, without post_spec, non-list
    inc_scalar = _IncSpec(
        col_indices=(0,),
        post_specs=((_Color, None, False, False, None, "c"),),
    )
    assert _targets._eval_include_slot(inc_scalar, (["red"],)) == [_Color.RED]
    assert _targets._eval_include_slot(inc_scalar, (None,)) == []
    assert _targets._eval_include_slot(_IncSpec(col_indices=(0,)), ([1, 2],)) == [1, 2]


@pytest.mark.unit
def test_targets_nested_plans_unpacking_oid_drift_and_null_rules() -> None:
    # oids_compatible & check_column_oid_drift
    assert _oids.oids_compatible(0, _oids.OID_TEXT) is True
    assert _oids.oids_compatible(_oids.OID_INT4, 20000) is True
    assert _oids.oids_compatible(20000, _oids.OID_TEXT) is True
    assert _oids.oids_compatible(_oids.OID_TEXT, _oids.OID_VARCHAR) is True
    assert _oids.oids_compatible(_oids.OID_INT4, _oids.OID_TEXT) is False

    _jsonb_coerce.check_column_oid_drift(Region, "x", None, _oids.OID_TEXT)
    _jsonb_coerce.check_column_oid_drift(Region, "x", Guest.email, _oids.OID_INT4)
    _jsonb_coerce.check_column_oid_drift(Region, "x", _FakeCol(pg_type=""), _oids.OID_INT4)
    with pytest.raises(ValueError, match="Schema drift"):
        _jsonb_coerce.check_column_oid_drift(Region, "region_id", Region.region_id, _oids.OID_TEXT)

    # _field_col_idx: int, tuple with int, other
    assert _targets._field_col_idx(2) == 2
    assert _targets._field_col_idx((3, None)) == 3
    assert _targets._field_col_idx(("include", object())) is None

    # _check_nested_typetable_oids: ok, out-of-range idx, bad OID
    cols_bad_tt = (_col("id", _oids.OID_TEXT),)
    cols_ok_tt = (_col("id", _oids.OID_INT4),)
    _targets._check_nested_typetable_oids(BookingStatusType, (0, 5), cols_ok_tt)
    with pytest.raises(ValueError, match="TypeTable"):
        _targets._check_nested_typetable_oids(BookingStatusType, (0,), cols_bad_tt)

    # _unpack_nested_node 4-tuple variants and 6-tuple variants
    assert _targets._unpack_nested_node((Region, True, 0, None)) == (
        Region,
        "table",
        True,
        (0,),
        (),
    )
    assert _targets._unpack_nested_node((Region, False, None, (1, 2))) == (
        Region,
        "table",
        False,
        (1, 2),
        (),
    )
    assert _targets._unpack_nested_node((Region, False, (3,), "x")) == (
        Region,
        "table",
        False,
        (3,),
        (),
    )
    assert _targets._unpack_nested_node((Region, False, "x", "y")) == (
        Region,
        "table",
        False,
        (),
        (),
    )
    assert _targets._unpack_nested_node((_DtoDc, None, False, 0, None, (("a", 0),))) == (
        _DtoDc,
        "model",
        False,
        (0,),
        (("a", 0),),
    )

    # _eval_nested_field: int, include, post_spec tuple, nested node, fallback None
    assert _targets._eval_nested_field(None, (1,)) is None

    # hydrate_nested_into: TypeTable/Table OID checks and NULL guards
    tt_plan = (BookingStatusType, "table", False, (), None, (("booking_status_type_id", 0),))
    assert _targets.hydrate_nested_into(tt_plan, [(1,)], cols_ok_tt) == [BookingStatusType(1)]

    tt_nonopt_null = (
        BookingStatusType,
        "table",
        False,
        (0,),
        None,
        (("booking_status_type_id", 0),),
    )
    with pytest.raises(ValueError, match="TypeTable"):
        _targets.hydrate_nested_into(tt_nonopt_null, [(None,)], cols_ok_tt)

    tbl_nonopt_null = (Region, "table", False, (0,), None, (("region_id", 0),))
    with pytest.raises(ValueError, match="nested table"):
        _targets.hydrate_nested_into(
            tbl_nonopt_null, [(None,)], (_col("region_id", _oids.OID_INT8),)
        )

    tbl_opt_null = (Region, "table", True, (0,), None, (("region_id", 0),))
    assert _targets.hydrate_nested_into(tbl_opt_null, [(None,)], ()) == [None]

    # Table with out-of-range field idx (relative to columns) and non-int spec (include)
    tbl_plan_extra = (
        Region,
        "table",
        False,
        (),
        None,
        (("region_id", 0), ("code", 1), ("extra", ("include", _IncSpec()))),
    )
    hydrated_r = _targets.hydrate_nested_into(
        tbl_plan_extra, [(1, "EU")], (_col("region_id", _oids.OID_INT8),)
    )
    assert isinstance(hydrated_r[0], Region)
    assert hydrated_r[0].region_id == 1

    # Nested model with optional all-NULL child, post_spec, and include slot
    @dataclass(slots=True)
    class _OuterDto:
        inner: _DtoDc | None
        items: list[int]
        tag: _Color

    inner_opt = (_DtoDc, "model", True, (), None, (("a", 0), ("b", 1)))
    outer_plan = (
        _OuterDto,
        "model",
        False,
        (0,),
        None,
        (
            ("inner", inner_opt),
            ("items", ("include", _IncSpec(col_indices=(2,)))),
            ("tag", (3, _Color, None, False, False, None, "tag")),
        ),
    )
    out = _targets.hydrate_nested_into(outer_plan, [(None, None, [1, 2], "red")], ())
    assert out == [_OuterDto(inner=None, items=[1, 2], tag=_Color.RED)]


@pytest.mark.unit
def test_pg_codecs_copy_and_array_fastpath_edge_cases() -> None:
    codecs_mod = importlib.import_module("pgdorm.runtime._primitives._pg_codecs")
    oids_mod = codecs_mod.oids

    # prepare_copy_rows: empty batch, column arity mismatch, all-native zero-copy, overflow fallback
    assert codecs_mod.prepare_copy_rows([], (oids_mod.OID_INT4,)) == []
    with pytest.raises(ValueError, match="Expected 1 columns per COPY row"):
        codecs_mod.prepare_copy_rows([(1, 2)], (oids_mod.OID_INT4,))
    assert codecs_mod.prepare_copy_rows(
        [("alpha", True), ("beta", False)], (oids_mod.OID_TEXT, oids_mod.OID_BOOL)
    ) == [("alpha", True), ("beta", False)]
    with pytest.raises(OverflowError):
        codecs_mod.prepare_copy_rows([(2**40,)], (oids_mod.OID_INT4,))

    # _fast_array_seq non-native element fallback (e.g., int mixed into float8[])
    res_f8 = codecs_mod.normalize_param([1.5, 2], oids_mod.OID_FLOAT8_ARRAY)
    assert isinstance(res_f8, codecs_mod._TypedArray)
    assert res_f8.items == [1.5, 2.0]

    # Binary typed-array fast paths & psycopg wire round-trips
    from datetime import UTC, date, datetime
    from decimal import Decimal
    from uuid import UUID

    from psycopg import pq
    from psycopg.adapt import AdaptersMap, PyFormat, Transformer

    from pgdorm.enums import PgInfinity

    dc = importlib.import_module("pgdorm.runtime._primitives._driver_conn")
    amap = dc._template_adapters()
    assert isinstance(amap, AdaptersMap)
    tx = Transformer(amap)
    dt_utc = datetime(2026, 6, 15, 12, 30, 0, tzinfo=UTC)
    u1 = UUID("11111111-2222-3333-4444-555555555555")
    u2 = UUID("66666666-7777-8888-9999-aaaaaaaaaaaa")

    roundtrip_cases: list[tuple[int, list[object]]] = [
        (oids_mod.OID_BOOL_ARRAY, [True, False]),
        (oids_mod.OID_BOOL_ARRAY, [True, None, False]),
        (oids_mod.OID_INT2_ARRAY, [1, -2, 32767]),
        (oids_mod.OID_INT4_ARRAY, [10, 20, 30]),
        (oids_mod.OID_INT4_ARRAY, [10, None, -5]),
        (oids_mod.OID_INT8_ARRAY, [1, 2**40]),
        (oids_mod.OID_FLOAT4_ARRAY, [1.5, 2.5]),
        (oids_mod.OID_FLOAT8_ARRAY, [1.5, None, 2.5]),
        (oids_mod.OID_UUID_ARRAY, [u1, u2]),
        (oids_mod.OID_UUID_ARRAY, [u1, None, u2]),
        (oids_mod.OID_TIMESTAMPTZ_ARRAY, [dt_utc]),
        (oids_mod.OID_TIMESTAMPTZ_ARRAY, [dt_utc, None]),
        (oids_mod.OID_DATE_ARRAY, [date(2026, 1, 1), date(2026, 1, 2)]),
        (oids_mod.OID_NUMERIC_ARRAY, [Decimal("1.25"), Decimal("2.50")]),
        (oids_mod.OID_NUMERIC_ARRAY, [Decimal("1.25"), None]),
        (oids_mod.OID_TEXT_ARRAY, ["alpha", "beta"]),
        (oids_mod.OID_TEXT_ARRAY, ["alpha", None, "beta"]),
        (oids_mod.OID_TEXT_ARRAY, []),
        (oids_mod.OID_INT4_ARRAY, []),
    ]
    for arr_oid, raw_vals in roundtrip_cases:
        wrapped = codecs_mod.normalize_param(raw_vals, arr_oid)
        assert isinstance(wrapped, codecs_mod._TypedArray)
        dumper = tx.get_dumper(wrapped, PyFormat.AUTO)
        assert dumper.format == pq.Format.BINARY
        wire = dumper.dump(wrapped)
        assert wire is not None
        assert tx.get_loader(arr_oid, pq.Format.BINARY).load(wire) == raw_vals

    # TEXT fallback on raw-int _TypedArray still dumps validly
    raw_i4 = codecs_mod.normalize_param([1, None, 3], oids_mod.OID_INT4_ARRAY)
    assert tx.get_dumper(raw_i4, PyFormat.TEXT).dump(raw_i4) == b"{1,NULL,3}"

    # Int bounds & TIMESTAMPTZ tz-aware validation errors still trigger via fallback
    with pytest.raises(OverflowError):
        codecs_mod.normalize_param([1, 2**40], oids_mod.OID_INT4_ARRAY)
    with pytest.raises(OverflowError):
        codecs_mod.normalize_param([None, 2**40], oids_mod.OID_INT4_ARRAY)
    with pytest.raises(TypeError, match="timezone-aware"):
        codecs_mod.normalize_param([datetime(2026, 1, 1)], oids_mod.OID_TIMESTAMPTZ_ARRAY)
    with pytest.raises(TypeError, match="timezone-aware"):
        codecs_mod.normalize_param([None, datetime(2026, 1, 1)], oids_mod.OID_TIMESTAMPTZ_ARRAY)
    tz_inf = codecs_mod.normalize_param(
        [dt_utc, PgInfinity.POSITIVE], oids_mod.OID_TIMESTAMPTZ_ARRAY
    )
    assert isinstance(tz_inf, codecs_mod._TypedArray)
    assert tx.get_dumper(tz_inf, PyFormat.BINARY).dump(tz_inf) is not None
    # Non-str leaves inside TEXT[] (e.g. 2D text array with _TypedText wrappers)
    txt_2d = codecs_mod.normalize_param([["a", "b"], ["c", None]], oids_mod.OID_TEXT_ARRAY)
    assert tx.get_dumper(txt_2d, PyFormat.BINARY).dump(txt_2d) is not None


@pytest.mark.unit
def test_unrolled_plain_slot_ctors() -> None:
    hydrate_mod = importlib.import_module("pgdorm.runtime._primitives._hydrate")
    meta_slots = ("_m0", "_m1", "_m2")

    for n in (3, 4, 5, 6, 7, 8):
        col_slots = tuple(f"c{i}" for i in range(n))
        cls = type(f"_S{n}", (), {"__slots__": (*meta_slots, *col_slots)})
        setters = tuple(getattr(cls, s).__set__ for s in col_slots)
        meta_inits = tuple((getattr(cls, m).__set__, idx) for idx, m in enumerate(meta_slots))
        ctor = hydrate_mod._make_ctor_plain(cls, setters, meta_inits)
        vals = tuple(range(n))
        obj = ctor(vals)
        assert tuple(getattr(obj, s) for s in col_slots) == vals
        assert tuple(getattr(obj, m) for m in meta_slots) == (0, 1, 2)

    # Fallback loop when meta_inits length != 3
    class _S2:
        __slots__ = ("_m0", "c0", "c1")

    fb = hydrate_mod._make_ctor_plain(
        _S2, (_S2.c0.__set__, _S2.c1.__set__), ((_S2._m0.__set__, 9),)
    )
    obj2 = fb((10, 20))
    assert isinstance(obj2, _S2)
    assert (obj2._m0, obj2.c0, obj2.c1) == (9, 10, 20)


@pytest.mark.unit
def test_hydrate_tuple_post_noop_fastpath_and_arity() -> None:
    assert _targets.hydrate_tuple_post((None, None), [(1, "a"), (2, "b")]) == [(1, "a"), (2, "b")]
    with pytest.raises(ValueError, match="Row arity"):
        _targets.hydrate_tuple_post((None, None), [(1,)])
    spec = (_Color, None, False, False, None, "color")
    assert _targets.hydrate_tuple_post((None, spec), [(1, "red")]) == [(1, _Color.RED)]
    with pytest.raises(ValueError, match="Row arity"):
        _targets.hydrate_tuple_post((None, spec), [(1, "red", "extra")])
