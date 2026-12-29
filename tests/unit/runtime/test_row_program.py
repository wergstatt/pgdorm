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
