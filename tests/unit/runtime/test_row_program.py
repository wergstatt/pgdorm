"""Unit tests for the unified compiled row hydrator (`_row_program`)."""

import importlib
import types
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from enum import Enum
from typing import Annotated, ClassVar

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic.dataclasses import dataclass as pydantic_dataclass

from pgdorm.model import Interval, TableInfo
from pgdorm.query._internal import (
    FlatIntoTarget,
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedIntoTarget,
    NestedScalarSlot,
)
from tests.test_support.dorm import BankTransfer, CardPayment, Payment, PaymentMethod, Region

_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_rp = importlib.import_module("pgdorm.runtime._primitives._row_program")
ColumnDesc = importlib.import_module("pgdorm.runtime._primitives._wire_types").ColumnDesc

pytestmark = pytest.mark.unit


class _KindEnum(Enum):
    ALPHA = "alpha"


def _col(name: str, oid: int = _oids.OID_TEXT) -> ColumnDesc:
    return ColumnDesc(name=name, type_oid=oid, format_code=1)


def _plan(
    cls: type[object],
    scalars: tuple[tuple[str, int], ...] = (),
    *,
    is_table: bool = False,
    optional: bool = False,
    presence: tuple[int, ...] = (),
    children: tuple[tuple[str, NestedIntoPlan], ...] = (),
    includes: tuple[NestedIncludeSlot, ...] = (),
    scalar_slots: tuple[NestedScalarSlot, ...] = (),
) -> NestedIntoPlan:
    slots = scalar_slots or tuple(NestedScalarSlot(field_name=n, col_index=i) for n, i in scalars)
    return NestedIntoPlan(
        model_cls=cls,
        is_table=is_table,
        optional=optional,
        presence_indices=presence,
        scalars=slots,
        children=children,
        includes=includes,
    )


def test_sti_compiled_once_dynamic_variants_and_non_enum_discriminator() -> None:
    # Structural STI check: one compiled constructor handles N rows with zero per-row lookups.
    pay_cols = (_col("payment_id", _oids.OID_INT8), _col("payment_method_type_id", _oids.OID_INT4))
    mk_pay = _rp.row_maker(Payment, pay_cols)
    assert mk_pay is _rp.row_maker(Payment, pay_cols)
    assert isinstance(mk_pay, types.FunctionType)
    assert "TableInfo" not in mk_pay.__code__.co_names
    rows = [
        mk_pay((i, int(PaymentMethod.CARD if i % 2 == 0 else PaymentMethod.TRANSFER)))
        for i in range(20)
    ]
    assert all(isinstance(rows[i], CardPayment if i % 2 == 0 else BankTransfer) for i in range(20))

    # Non-Enum string discriminator (enum_type=None) + dynamic variant cache invalidation
    class _PlainDiscCol:
        is_discriminator = True
        enum_type = None
        _slot_name = "_col_kind"
        pg_type = "text"
        py_type = str
        type_decorator = None
        name = "kind"

    class _PlainVarA:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _PlainDiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
        )

    class _PlainVarB:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _PlainDiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
        )

    plain_variants: dict[object, type[object]] = {"a": _PlainVarA}

    class _PlainRoot:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _PlainDiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
            variants=plain_variants,
        )

    k_cols = (_col("kind"),)
    mk1 = _rp.row_maker(_PlainRoot, k_cols)
    assert isinstance(mk1(("a",)), _PlainVarA)
    assert type(mk1(("unknown",))) is _PlainRoot
    plain_variants["b"] = _PlainVarB
    mk2 = _rp.row_maker(_PlainRoot, k_cols)
    assert mk2 is not mk1
    assert isinstance(mk2(("b",)), _PlainVarB)

    # Enum discriminator: valid value matches variant, unknown raises ValueError
    class _EnumDiscCol:
        is_discriminator = True
        enum_type = _KindEnum
        _slot_name = "_col_kind"
        pg_type = "text"
        py_type = _KindEnum
        type_decorator = None
        name = "kind"

    class _EnumVar:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _EnumDiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
        )

    class _EnumRoot:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _EnumDiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
            variants={_KindEnum.ALPHA: _EnumVar},
        )

    enum_plan = _plan(_EnumRoot, (("kind", 0),), is_table=True, presence=(0,))
    got_enum = _rp.hydrate(NestedIntoTarget(plan=enum_plan), [("alpha",)], ())
    assert isinstance(got_enum[0], _EnumVar)
    assert got_enum[0]._col_kind is _KindEnum.ALPHA
    with pytest.raises(ValueError, match="bogus"):
        _rp.hydrate(NestedIntoTarget(plan=enum_plan), [("bogus",)], ())


def test_hostile_aliases_non_ident_slots_null_guard_and_wide_tables() -> None:
    class _HostileModel(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        safe: str = Field(alias="x); raise RuntimeError('boom'); #")
        kw: int = Field(alias="class")

    h_cols = (_col("x); raise RuntimeError('boom'); #"), _col("class", _oids.OID_INT4))
    assert _rp.hydrate(_HostileModel, [("ok", 7)], h_cols) == [_HostileModel(safe="ok", kw=7)]

    class _HostileKwClass:
        def __init__(self, **kwargs: object) -> None:
            self.data = kwargs

    hk = _rp.row_maker(_HostileKwClass, h_cols)(("ok", 7))
    assert isinstance(hk, _HostileKwClass)
    assert hk.data == {"x); raise RuntimeError('boom'); #": "ok", "class": 7}

    class _BadSlotCol:
        is_discriminator = False
        enum_type = None
        _slot_name = "class"
        pg_type = "text"
        py_type = str
        type_decorator = None
        name = "class"

    class _BadSlotTbl:
        __slots__ = ("class",)
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"class": _BadSlotCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"class": 1},
        )

    bs = _rp.row_maker(_BadSlotTbl, (_col("class"),))(("v",))
    assert getattr(bs, "class") == "v"

    # Inline _null fast guard on non-optional scalar field
    @dataclass(frozen=True, slots=True)
    class _ReqDc:
        a: int

    req_target = FlatIntoTarget(
        model_cls=_ReqDc, posts=(("a", (None, None, True, False, None, "_ReqDc.a")),)
    )
    with pytest.raises(ValueError, match="returned NULL"):
        _rp.hydrate(req_target, [(None,)], (_col("a", _oids.OID_INT4),))

    # Nested table OID check tolerates col_index beyond truncated columns descriptor
    reg_plan = _plan(Region, (("region_id", 0), ("code", 1)), is_table=True, presence=(0,))
    got = _rp.hydrate(
        NestedIntoTarget(plan=reg_plan), [(1, "EU")], (_col("region_id", _oids.OID_INT8),)
    )
    assert isinstance(got[0], Region)
    assert got[0].code == "EU"

    # Interval column_post covers both timedelta and pg_interval
    class _IvCol:
        pg_type = "interval"
        type_decorator = None
        enum_type = None
        name = "iv"

        def __init__(self, py_type: object) -> None:
            self.py_type = py_type

    td_post = _rp.column_post(_IvCol(timedelta))
    pg_post = _rp.column_post(_IvCol(Interval))
    assert td_post is not None
    assert td_post(Interval(months=0, days=1, microseconds=0)) == timedelta(days=1)
    assert pg_post is not None
    assert pg_post(timedelta(days=1)) == Interval(months=0, days=1, microseconds=0)


def test_pydantic_dataclass_positional_validation_and_thread_safety() -> None:
    @pydantic_dataclass(slots=True, frozen=True)
    class _InnerPdc:
        x: int

    @pydantic_dataclass(slots=True, frozen=True)
    class _StrictPdc:
        age: Annotated[int, Field(ge=0)]
        tag: str
        inner: _InnerPdc
        derived: str = field(init=False, default="")

        @field_validator("tag")
        @classmethod
        def _upper(cls, v: str) -> str:
            return v.upper()

        def __post_init__(self) -> None:
            object.__setattr__(self, "derived", f"{self.tag}:{self.age}")

    assert _rp._try_pyd_dc_pos(_StrictPdc, ("inner", "tag", "age")) is not None
    rev_plan = _plan(_StrictPdc, (("inner", 0), ("tag", 1), ("age", 2)))
    got = _rp.hydrate(NestedIntoTarget(plan=rev_plan), [(_InnerPdc(3), "ok", 7)], ())
    assert got == [_StrictPdc(age=7, tag="ok", inner=_InnerPdc(3))]
    assert isinstance(got[0], _StrictPdc)
    assert got[0].derived == "OK:7"

    @pydantic_dataclass(slots=True, frozen=True)
    class _SinglePdc:
        age: Annotated[int, Field(ge=0)]

    with pytest.raises(ValidationError) as exc_info:
        _rp.hydrate(NestedIntoTarget(plan=_plan(_SinglePdc, (("age", 0),))), [(-5,)], ())
    assert exc_info.value.errors()[0]["loc"] == ("age",)

    @pydantic_dataclass(slots=True, frozen=True)
    class _SubsetPdc:
        age: int
        label: str = "def"

    @pydantic_dataclass(slots=True, frozen=True, kw_only=True)
    class _KwOnlyPdc:
        age: int

    @pydantic_dataclass(slots=True, frozen=True)
    class _AliasPdc:
        age: Annotated[int, Field(alias="years")]

    assert _rp._try_pyd_dc_pos(_SubsetPdc, ("age",)) is None
    assert _rp._try_pyd_dc_pos(_KwOnlyPdc, ("age",)) is None
    assert _rp._try_pyd_dc_pos(_AliasPdc, ("years",)) is None
    assert _rp.hydrate(NestedIntoTarget(plan=_plan(_SubsetPdc, (("age", 0),))), [(4,)], ()) == [
        _SubsetPdc(age=4)
    ]
    assert _rp.hydrate(NestedIntoTarget(plan=_plan(_KwOnlyPdc, (("age", 0),))), [(9,)], ()) == [
        _KwOnlyPdc(age=9)
    ]
    assert _rp.hydrate(NestedIntoTarget(plan=_plan(_AliasPdc, (("years", 0),))), [(12,)], ()) == [
        _AliasPdc(years=12)  # ty: ignore[unknown-argument, missing-argument]
    ]

    # Concurrent row_maker compilation + execution across threads (free-threaded safe)
    reg_cols = (_col("region_id", _oids.OID_INT8), _col("code"), _col("name"))

    def _worker(i: int) -> str:
        obj = _rp.row_maker(Region, reg_cols)((i, f"R{i}", f"Region {i}"))
        assert isinstance(obj, Region)
        return obj.code

    with ThreadPoolExecutor(max_workers=8) as ex:
        assert list(ex.map(_worker, range(32))) == [f"R{i}" for i in range(32)]


def test_custom_domain_text_coercion_matrix_and_fastpaths() -> None:
    import ipaddress
    from collections.abc import Sequence
    from datetime import UTC, date, datetime, time
    from decimal import Decimal
    from enum import IntEnum
    from typing import Any, NamedTuple
    from uuid import UUID

    from pydantic import AliasChoices

    import pgdorm as pgd
    from pgdorm.enums import PgInfinity
    from pgdorm.model import Box, Point, Range, TypeDecorator

    class _Prio(IntEnum):
        LOW = 1
        HIGH = 2

    class _CentsDec(TypeDecorator[Decimal, int]):
        impl = "pos_int_dom"

        def process_result_value(self, value: int) -> Decimal:
            return Decimal(value) / Decimal(100)

    class _VecTextDec(TypeDecorator[list[float], str]):
        impl = "vector(2)"

        def process_result_value(self, value: str) -> list[float]:
            return [float(x) for x in value.strip("[]").split(",")]

    class _GenericDec[T](TypeDecorator[T, T]):
        pass

    class _WeirdBasesDec:
        __orig_bases__ = 123

        def process_result_value(self, value: object) -> object:
            return value

    class _ElemWrap:
        def __init__(self, elem: object) -> None:
            self._elem = elem

        def process_result_value(self, value: object) -> object:
            assert isinstance(value, list)
            return [Decimal(v) / Decimal(100) if isinstance(v, int) else v for v in value]

    class _FakeCustomCol:
        def __init__(
            self,
            py_type: object,
            *,
            pg_type: str = "custom:dom",
            type_decorator: object = None,
            enum_type: type[object] | None = None,
        ) -> None:
            self.pg_type = pg_type
            self.py_type = py_type
            self.type_decorator = type_decorator
            self.enum_type = enum_type
            self.name = "c"

    # 1. Fast-path None preservation on non-custom, built-in geom, str/bytes/Any/PgInfinity-only
    for fast_col in (
        _FakeCustomCol(int, pg_type="int4"),
        _FakeCustomCol(int, pg_type=""),
        _FakeCustomCol(Point, pg_type="custom:point"),
        _FakeCustomCol(Annotated[str, pgd.types.CustomType("citext")]),
        _FakeCustomCol(list[Annotated[str, pgd.types.CustomType("ltree")]]),
        _FakeCustomCol(bytes),
        _FakeCustomCol(Any),
        _FakeCustomCol(PgInfinity),
        _FakeCustomCol(list),
        _FakeCustomCol(tuple[int, int]),
    ):
        assert _rp.column_post(fast_col) is None

    # 2. Scalar & array custom text coercions + already-decoded fast paths
    u_str = "12345678-1234-5678-1234-567812345678"
    cases: list[tuple[object, object, object]] = [
        (Annotated[bool, pgd.types.CustomType("b_dom")], "true", True),
        (bool, "f", False),
        (bool, True, True),
        (Annotated[int, pgd.types.CustomType("i_dom")] | None, "42", 42),
        (int, 42, 42),
        (float, "2.5", 2.5),
        (Decimal, "12.34", Decimal("12.34")),
        (UUID, u_str, UUID(u_str)),
        (time, "10:20:30", time(10, 20, 30)),
        (Point, "(1.5,2.5)", Point(1.5, 2.5)),
        (Box, "(2,2),(0,0)", Box(Point(2.0, 2.0), Point(0.0, 0.0))),
        (dict, '{"k":1}', {"k": 1}),
        (dict[str, int], '{"k":2}', {"k": 2}),
        (date, "2026-01-15", date(2026, 1, 15)),
        (date | PgInfinity, "infinity", PgInfinity.POSITIVE),
        (datetime, "2026-01-15 10:20:30+00", datetime(2026, 1, 15, 10, 20, 30, tzinfo=UTC)),
        (datetime | PgInfinity, "-infinity", PgInfinity.NEGATIVE),
        (timedelta, "2 days", timedelta(days=2)),
        (timedelta | PgInfinity, "infinity", PgInfinity.POSITIVE),
        (Interval, "2 days", Interval(months=0, days=2, microseconds=0)),
        (Interval | timedelta, "1 mon", Interval(months=1, days=0, microseconds=0)),
        (Range[int], "[1,10)", Range(1, 10, lower_inc=True, upper_inc=False)),
        (Range[int], Range(1, 5), Range(1, 5)),
        (Range, "[2,4]", Range(2, 4, lower_inc=True, upper_inc=True)),
        (ipaddress.IPv4Address, "192.168.1.1/32", ipaddress.IPv4Address("192.168.1.1")),
        (ipaddress.IPv6Address, "::1/128", ipaddress.IPv6Address("::1")),
        (ipaddress.IPv4Interface, "192.168.1.1/24", ipaddress.IPv4Interface("192.168.1.1/24")),
        (
            ipaddress.IPv4Address | ipaddress.IPv4Interface,
            "192.168.1.1/24",
            ipaddress.IPv4Interface("192.168.1.1/24"),
        ),
        (ipaddress.IPv4Network, "192.168.1.0/24", ipaddress.IPv4Network("192.168.1.0/24")),
        (_Prio, "2", _Prio.HIGH),
    ]
    for ann, raw_val, expected in cases:
        post = _rp.column_post(_FakeCustomCol(ann))
        assert post is not None
        assert post(raw_val) == expected

    # List coercion: empty, already-decoded O(1) identity, 1D with None, 2D, Sequence, non-list
    list_post = _rp.column_post(_FakeCustomCol(Sequence[int]))
    assert list_post is not None
    already = [1, 2]
    assert list_post([]) == []
    assert list_post(already) is already
    assert list_post(["1", None, "2"]) == [1, None, 2]
    assert list_post([["1", "2"], ["3"]]) == [[1, 2], [3]]
    assert list_post(99) == 99

    # Enum column_post (IntEnum scalar & list)
    enum_col_post = _rp.column_post(_FakeCustomCol(_Prio, enum_type=_Prio))
    assert enum_col_post is not None
    assert enum_col_post("1") is _Prio.LOW
    assert enum_col_post(_Prio.HIGH) is _Prio.HIGH
    assert enum_col_post(["1", None, "2"]) == [_Prio.LOW, None, _Prio.HIGH]

    # TypeDecorator DbT pre-coercion vs str/unparameterized decorators
    cents_post = _rp.column_post(
        _FakeCustomCol(Decimal, pg_type="pos_int_dom", type_decorator=_CentsDec())
    )
    assert cents_post is not None
    assert cents_post("42") == Decimal("0.42")
    arr_dec_post = _rp.column_post(
        _FakeCustomCol(
            list[Decimal], pg_type="pos_int_dom[]", type_decorator=_ElemWrap(_CentsDec())
        )
    )
    assert arr_dec_post is not None
    assert arr_dec_post(["100", "250"]) == [Decimal("1.00"), Decimal("2.50")]
    vec_post = _rp.column_post(
        _FakeCustomCol(list[float], pg_type="vector(2)", type_decorator=_VecTextDec())
    )
    assert vec_post is not None
    assert vec_post("[1.5,2.5]") == [1.5, 2.5]
    assert _rp._decorator_text_coercer(_ElemWrap(_VecTextDec()), "c") is None
    assert _rp._decorator_text_coercer(_GenericDec(), "c") is None
    assert _rp._decorator_text_coercer(_WeirdBasesDec(), "c") is None
    assert _rp.apply_field_post("42", (None, _CentsDec(), True, False, None, "f")) == Decimal(
        "0.42"
    )

    # Error guards on malformed bool, point, box, range, IP, and disallowed PgInfinity
    for bad_ann, bad_raw, pat in (
        (bool, "maybe", "boolean"),
        (Point, "not-a-point", "point"),
        (Box, "1,2", "box"),
        (Range[int], "not-a-range", "range"),
        (date, "infinity", "non-PgInfinity"),
        (timedelta, "infinity", "non-PgInfinity"),
        (ipaddress.IPv4Address, "192.168.1.0/24", "inet"),
        (ipaddress.IPv4Network, "::1/128", "network"),
    ):
        bad_post = _rp.column_post(_FakeCustomCol(bad_ann))
        assert bad_post is not None
        with pytest.raises(ValueError, match=pat):
            bad_post(bad_raw)

    # 3. Child DTO hydration in 1-level _compile_child & multi-level _compile_packed_child
    @dataclass(frozen=True, slots=True)
    class _LeafDc:
        v: int
        vs: list[int]
        tag: str = field(init=False, default="ok")

    class _LeafNt(NamedTuple):
        v: int

    class _MidPyd(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        qty: int = Field(alias="raw_qty", validation_alias=AliasChoices("raw_qty", "alt_qty"))
        prio: _Prio
        vec: list[float]
        leaves: list[_LeafDc]

    class _PlainInitDto:
        v: int

        def __init__(self, v: int) -> None:
            self.v = v

    leaf_slot = NestedIncludeSlot(
        field_name="leaves",
        alias="leaves",
        elem_cls=_LeafDc,
        col_indices=(0,),
        col_names=("v", "vs"),
        packed_record=True,
    )
    mid_slot = NestedIncludeSlot(
        field_name="mids",
        alias="mids",
        elem_cls=_MidPyd,
        col_indices=(0,),
        col_names=("raw_qty", "prio", "vec"),
        post_specs=(
            None,
            (_Prio, None, True, False, None, "prio"),
            (None, _VecTextDec(), True, False, None, "vec"),
        ),
        children=(leaf_slot,),
        packed_record=True,
    )

    @dataclass(frozen=True, slots=True)
    class _RootTree:
        mids: list[_MidPyd]

    tree_rows = [([("7", "2", "[3.0,4.0]", [("10", ["1", "2"])])],)]
    [hydrated_tree] = _rp.hydrate(
        NestedIntoTarget(plan=_plan(_RootTree, includes=(mid_slot,))), tree_rows, ()
    )
    assert isinstance(hydrated_tree, _RootTree)
    assert hydrated_tree.mids[0].qty == 7
    assert hydrated_tree.mids[0].prio is _Prio.HIGH
    assert hydrated_tree.mids[0].vec == [3.0, 4.0]
    assert hydrated_tree.mids[0].leaves == [_LeafDc(v=10, vs=[1, 2])]

    # 1-level NamedTuple & plain class child + broken forward-ref annotation fallback
    nt_mk = _rp._compile_child(_LeafNt, ("v",), (None,), as_dict=False)
    assert nt_mk(("99",)) == _LeafNt(v=99)
    plain_mk = _rp._compile_child(_PlainInitDto, ("v",), (None,), as_dict=False)
    plain_obj = plain_mk(("15",))
    assert isinstance(plain_obj, _PlainInitDto)
    assert plain_obj.v == 15

    broken_cls = type("_BrokenAnnDto", (), {"__annotations__": {"v": "_NoSuchTypeXyz"}})
    assert _rp._dto_field_text_coercers(broken_cls) == {}
    assert _rp._dto_field_text_coercers(tuple) == {}
