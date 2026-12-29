"""Unit tests for pre-bound slot setters and trusted BaseModel nested hydration fast paths."""

import importlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import ClassVar, NamedTuple

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    RootModel,
    ValidationError,
    field_validator,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass

from pgdorm.model import TableInfo
from tests.test_support.dorm import (
    BankTransfer,
    CardPayment,
    FrontDeskNote,
    Guest,
    Payment,
    PaymentMethod,
    Region,
)

_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_hj = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_jc = importlib.import_module("pgdorm.runtime._primitives._hydrate_jsonb_coerce")
_hn = importlib.import_module("pgdorm.runtime._primitives._hydrate_nested")
_ht = importlib.import_module("pgdorm.runtime._primitives._hydrate_targets")
ColumnDesc = importlib.import_module("pgdorm.runtime._primitives._wire_types").ColumnDesc

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class _SlottedDc:
    a: int
    b: str


@dataclass(frozen=True, kw_only=True)
class _DictDc:
    a: int
    b: str


@dataclass(slots=True)
class _PostInitDc:
    a: int
    b: str

    def __post_init__(self) -> None:
        self.b = self.b.strip()


@dataclass
class _PartialSlotsDc:
    __slots__ = ("a",)
    a: int
    b: str


class _KindEnum(Enum):
    ALPHA = "alpha"


class _NtRow(NamedTuple):
    b: str
    a: int


class _PlainRow:
    def __init__(self, a: int, b: str) -> None:
        self.a = a
        self.b = b


class _TrustedPyd(BaseModel):
    model_config = ConfigDict(frozen=True)
    a: int
    b: str = Field(alias="beta")


class _ValidatedPyd(BaseModel):
    a: int

    @field_validator("a")
    @classmethod
    def _pos(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("must be > 0")
        return v


class _MetaPyd(BaseModel):
    a: int = Field(gt=0)


class _PrivatePyd(BaseModel):
    a: int
    _tag: str = PrivateAttr(default="ok")


class _PostInitPyd(BaseModel):
    a: int

    def model_post_init(self, context: object, /) -> None:
        _ = context


class _CustomInitPyd(BaseModel):
    a: int

    def __init__(self, **data: object) -> None:
        super().__init__(**data)


class _DefaultPyd(BaseModel):
    a: int
    b: str = "fallback"


class _RootPyd(RootModel[int]):
    pass


class _DuckModelFields:
    model_fields: ClassVar[dict[str, object]] = {"a": object()}

    def __init__(self, a: int) -> None:
        self.a = a


class _UnhashableDec:
    __hash__ = None

    def process_result_value(self, value: object) -> object:
        return f"dec:{value}"


def test_trusted_and_validated_pydantic_nested_hydration() -> None:
    trusted_plan = (_TrustedPyd, "model", False, (), None, (("a", 0), ("beta", 1)))
    rows = _ht.hydrate_nested_into(trusted_plan, [(7, "hi"), (8, "yo")])
    assert rows == [_TrustedPyd(a=7, beta="hi"), _TrustedPyd(a=8, beta="yo")]
    assert isinstance(rows[0], _TrustedPyd)
    assert rows[0].model_fields_set == {"a", "b"}
    assert rows[0].model_extra is None
    assert rows[0].__pydantic_private__ is None

    # Every non-trusted BaseModel shape cleanly falls back to Pydantic validator
    for cls, fields, row, expected in (
        (_ValidatedPyd, (("a", 0),), (5,), _ValidatedPyd(a=5)),
        (_MetaPyd, (("a", 0),), (3,), _MetaPyd(a=3)),
        (_PrivatePyd, (("a", 0),), (4,), _PrivatePyd(a=4)),
        (_PostInitPyd, (("a", 0),), (6,), _PostInitPyd(a=6)),
        (_CustomInitPyd, (("a", 0),), (9,), _CustomInitPyd(a=9)),
        (_DefaultPyd, (("a", 0),), (2,), _DefaultPyd(a=2)),
    ):
        plan = (cls, "model", False, (), None, fields)
        out = _ht.hydrate_nested_into(plan, [row])
        assert out == [expected]

    # Non-BaseModel with model_fields & RootModel do not trigger Pydantic BaseModel batch path
    duck_plan = (_DuckModelFields, "model", False, (), None, (("a", 0),))
    duck_out = _ht.hydrate_nested_into(duck_plan, [(11,)])
    assert len(duck_out) == 1
    assert isinstance(duck_out[0], _DuckModelFields)
    assert duck_out[0].a == 11

    # Nested BaseModel child & columnar BaseModel include inside a dataclass root
    @dataclass(frozen=True, slots=True)
    class _DcWrapPyd:
        item: _TrustedPyd
        tags: list[_TrustedPyd]

    class _ColInc:
        col_indices = (2, 3)
        col_names = ("a", "beta")
        elem_cls = _TrustedPyd
        is_jsonb_rows = False
        post_specs = (None, None)
        as_tuple = False

    class _ColIncPost(_ColInc):
        post_specs = ((None, None, True, False, None, "a"), None)
        as_tuple = True

    dc_wrap_plan = (
        _DcWrapPyd,
        "model",
        False,
        (),
        None,
        (("item", trusted_plan), ("tags", ("include", _ColInc()))),
    )
    dc_wrap_out = _ht.hydrate_nested_into(
        dc_wrap_plan, [(1, "x", [2, 3], ["y", "z"]), (4, "w", [], [])]
    )
    assert dc_wrap_out == [
        _DcWrapPyd(
            item=_TrustedPyd(a=1, beta="x"),
            tags=[_TrustedPyd(a=2, beta="y"), _TrustedPyd(a=3, beta="z")],
        ),
        _DcWrapPyd(item=_TrustedPyd(a=4, beta="w"), tags=[]),
    ]
    assert _hn.compile_include_eval(_ColIncPost(), _ht.apply_field_post)((0, "", [5], ["q"])) == (
        _TrustedPyd(a=5, beta="q"),
    )
    assert _hn.compile_include_eval(_ColIncPost(), _ht.apply_field_post)((0, "", [], [])) == ()

    # Root BaseModel containing nested BaseModel + columnar BaseModel include runs in 1 Rust batch
    class _ParentPyd(BaseModel):
        model_config = ConfigDict(frozen=True)
        item: _TrustedPyd
        tags: list[_TrustedPyd]

    pyd_wrap_plan = (
        _ParentPyd,
        "model",
        False,
        (),
        None,
        (("item", trusted_plan), ("tags", ("include", _ColInc()))),
    )
    assert _ht.hydrate_nested_into(pyd_wrap_plan, [(1, "x", [2], ["y"])]) == [
        _ParentPyd(item=_TrustedPyd(a=1, beta="x"), tags=[_TrustedPyd(a=2, beta="y")])
    ]


def test_slotted_dc_dict_dc_namedtuple_plain_and_table_fastpaths() -> None:
    # Slotted dataclass, dict dataclass, post_init dataclass, NamedTuple, plain class
    for cls, row, check in (
        (_SlottedDc, (1, "x"), lambda o: o == _SlottedDc(a=1, b="x")),
        (_DictDc, (1, "x"), lambda o: o == _DictDc(a=1, b="x")),
        (_PostInitDc, (1, " x "), lambda o: o == _PostInitDc(a=1, b="x")),
        (_NtRow, (1, "x"), lambda o: o == _NtRow(b="x", a=1)),
        (_PlainRow, (1, "x"), lambda o: isinstance(o, _PlainRow) and o.a == 1 and o.b == "x"),
    ):
        plan = (cls, "model", False, (), None, (("a", 0), ("b", 1)))
        res = _ht.hydrate_nested_into(plan, [row])
        assert check(res[0])

    # Partial fields & missing slot descriptor skip pre-bound slot setter
    assert _hn._build_slotted_dc_ctor(_SlottedDc, ("a",)) is None
    assert _hn._build_slotted_dc_ctor(_PartialSlotsDc, ("a", "b")) is None

    # Table with xmin + optimistic lock pre-binds _pg_xmin setter
    note_plan = (
        FrontDeskNote,
        "table",
        False,
        (0,),
        None,
        (("front_desk_note_id", 0), ("xmin", 1)),
    )
    notes = _ht.hydrate_nested_into(note_plan, [(10, 42)])
    assert isinstance(notes[0], FrontDeskNote)
    assert notes[0].front_desk_note_id == 10
    assert notes[0]._pg_xmin == 42

    # Minimal stub table without metadata slots or column slot descriptor
    class _BareCol:
        _slot_name = "_missing_slot"
        enum_type = None

    class _BareTbl:
        __slots__ = ()
        __pg_columns__: ClassVar[dict[str, object]] = {"c": _BareCol()}
        __pg_col_bits__: ClassVar[dict[str, int]] = {"c": 1}
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"c": _BareCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"c": 1},
        )

    bare_plan = (_BareTbl, "table", False, (), None, (("xmin", 0), ("c", 1), ("ignored", 2)))
    bare_out = _ht.hydrate_nested_into(bare_plan, [(7, "v", "x")])
    assert isinstance(bare_out[0], _BareTbl)


def test_sti_table_and_unhashable_decorator_plan_cache_fallback() -> None:
    # STI table with discriminator (int -> enum match) and without discriminator column
    sti_plan = (
        Payment,
        "table",
        False,
        (0,),
        None,
        (("payment_id", 0), ("payment_method_type_id", 1)),
    )
    sti_rows = _ht.hydrate_nested_into(sti_plan, [(1, int(PaymentMethod.CARD)), (2, None)])
    assert isinstance(sti_rows[0], CardPayment)
    assert type(sti_rows[1]) is Payment

    sti_no_disc = (Payment, "table", False, (0,), None, (("payment_id", 0),))
    no_disc_rows = _ht.hydrate_nested_into(sti_no_disc, [(3,)])
    assert type(no_disc_rows[0]) is Payment

    # Non-int Enum discriminator resolves via disc_enum(dv)
    class _DiscCol:
        is_discriminator = True
        enum_type = _KindEnum
        _slot_name = "_col_kind"

    class _EnumStiVariant:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_columns__: ClassVar[dict[str, object]] = {"kind": _DiscCol()}
        __pg_col_bits__: ClassVar[dict[str, int]] = {"kind": 1}
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _DiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
        )

    class _EnumStiRoot:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_columns__: ClassVar[dict[str, object]] = {"kind": _DiscCol()}
        __pg_col_bits__: ClassVar[dict[str, int]] = {"kind": 1}
        __pg_variants__: ClassVar[dict[object, type[object]]] = {_KindEnum.ALPHA: _EnumStiVariant}
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"kind": _DiscCol()},  # ty: ignore[invalid-argument-type]
            col_bits={"kind": 1},
            variants={_KindEnum.ALPHA: _EnumStiVariant},
        )

    enum_sti_plan = (_EnumStiRoot, "table", False, (0,), None, (("kind", 0),))
    enum_sti_rows = _ht.hydrate_nested_into(enum_sti_plan, [("alpha",)])
    assert isinstance(enum_sti_rows[0], _EnumStiVariant)
    assert enum_sti_rows[0]._col_kind is _KindEnum.ALPHA

    # Unhashable TypeDecorator falls back cleanly from lru_cache to uncached compile
    dec = _UnhashableDec()
    unhashable_plan = (
        _SlottedDc,
        "model",
        False,
        (),
        None,
        (("a", 0), ("b", (1, None, dec, False, False, None, "b"))),
    )
    out = _ht.hydrate_nested_into(unhashable_plan, [(1, "raw")])
    assert out == [_SlottedDc(a=1, b="dec:raw")]

    # Direct Region table slot fast path (cached hit on second call)
    reg_plan = (Region, "table", False, (0,), None, (("region_id", 0), ("code", 1), ("name", 2)))
    r1 = _ht.hydrate_nested_into(reg_plan, [(1, "EU", "Europe")])
    r2 = _ht.hydrate_nested_into(reg_plan, [(2, "AF", "Africa")])
    assert isinstance(r1[0], Region)
    assert r1[0].code == "EU"
    assert isinstance(r2[0], Region)
    assert r2[0].name == "Africa"


def test_client_json_pydantic_core_fastpath_and_bytea_fallback() -> None:
    from types import SimpleNamespace

    from pgdorm.model import Box, Point, Range

    def _cd(name: str, oid: int, *, fmt: int = 1) -> ColumnDesc:
        return ColumnDesc(name=name, type_oid=oid, format_code=fmt)

    # Cached pydantic_core.SchemaSerializer fast path (per shape_hash & single)
    cols_int = (_cd("x", _oids.OID_INT4),)
    rows_int: list[object] = [(7,)]
    assert _hyd.rows_to_json_bytes(rows_int, cols_int, shape_hash=12345) == b'[{"x":7}]'
    assert _hyd.rows_to_json_bytes(rows_int, cols_int, single=True, shape_hash=12345) == b'{"x":7}'
    assert _hyd.rows_to_json_bytes([], cols_int, single=True, shape_hash=12345) == b"null"

    # Direct decoded-tuple hydration entrypoints (psycopg RowFactory seam)
    cols_reg = (
        _cd("region_id", _oids.OID_INT8),
        _cd("code", _oids.OID_TEXT),
        _cd("name", _oids.OID_TEXT),
    )
    assert _hyd.hydrate_rows([], cols_reg, target=Region) == []
    assert _hyd.hydrate_decoded_rows([], cols_reg, target=Region) == []
    assert _hyd.hydrate_decoded_rows([(1, "EU", "Europe")], cols_reg, target=None) == [
        (1, "EU", "Europe")
    ]
    _jc.check_column_oid_drift(
        Region, cols_reg[0].name, SimpleNamespace(pg_type=""), _oids.OID_INT8
    )
    with pytest.raises(ValueError, match="Schema drift"):
        _jc.check_column_oid_drift(
            Region, "region_id", Region.__pg_columns__["region_id"], _oids.OID_TEXT
        )
    from pgdorm.query._internal import FlatIntoTarget, NestedIntoTarget, TuplePostTarget

    assert _hyd.hydrate_decoded_rows([(7,)], cols_int, target=TuplePostTarget((None,))) == [(7,)]
    reg_dec = _hyd.hydrate_decoded_rows([(1, "EU", "Europe")], cols_reg, target=Region)
    assert isinstance(reg_dec[0], Region)
    assert reg_dec[0].code == "EU"
    reg_t = _hyd.hydrate_table_from_tuples(
        Region,
        [(1, "EU", "Europe"), (2, None, "Anon")],
        cols_reg,
        col_decorators=(lambda v: (v + 10) if isinstance(v, int) else v, None, None),
    )
    assert isinstance(reg_t[0], Region)
    assert reg_t[0].region_id == 11

    cols_pay = (
        _cd("payment_id", _oids.OID_INT8),
        _cd("payment_method_type_id", _oids.OID_INT4),
    )
    assert isinstance(
        _hyd.hydrate_decoded_rows([(1, int(PaymentMethod.CARD))], cols_pay, target=Payment)[0],
        CardPayment,
    )
    assert isinstance(
        _hyd.hydrate_rows([(1, int(PaymentMethod.CARD))], cols_pay, target=Payment)[0], CardPayment
    )

    cols_note = (
        _cd("front_desk_note_id", _oids.OID_INT8),
        _cd("xmin", _oids.OID_XID),
    )
    note_row = _hyd.hydrate_table_from_tuples(FrontDeskNote, [(5, 99)], cols_note)[0]
    assert isinstance(note_row, FrontDeskNote)
    assert note_row._pg_xmin == 99

    # decoded_rows_to_json_bytes: Table zero-hydration (plain, secret, proc/enum) & empty single
    assert _hyd.decoded_rows_to_json_bytes([], cols_reg, target=Region, single=True) == b"null"
    assert (
        _hyd.decoded_rows_to_json_bytes([(1, "EU", "Europe")], cols_reg, target=Region)
        == b'[{"region_id":1,"code":"EU","name":"Europe"}]'
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([(1, "EU", "Europe")], cols_reg, target=Region, single=True)
        == b'{"region_id":1,"code":"EU","name":"Europe"}'
    )
    cols_bt = (
        _cd("booking_id", _oids.OID_INT8),
        _cd("iban", _oids.OID_TEXT),
        _cd("payment_method_type_id", _oids.OID_INT4),
    )
    bt_json = _hyd.decoded_rows_to_json_bytes(
        [(1, "DE89", int(PaymentMethod.TRANSFER)), (2, None, int(PaymentMethod.TRANSFER))],
        cols_bt,
        target=BankTransfer,
    )
    assert b'"<redacted>"' in bt_json
    assert b'"DE89"' not in bt_json

    # Table with type_decorator (Guest.email) & enum (Guest.species_type_id)
    cols_guest_td = (
        _cd("email", _oids.OID_TEXT),
        _cd("species_type_id", _oids.OID_INT4),
        _cd("extra_unmapped", _oids.OID_INT4),
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([("ADA@DORM.PT", 1, 9)], cols_guest_td, target=Guest)
        == b'[{"email":"ada@dorm.pt","species_type_id":1,"extra_unmapped":9}]'
    )
    assert (
        _hyd.rows_to_json_bytes([("ADA@DORM.PT", 1, 9)], cols_guest_td, target=Guest)
        == b'[{"email":"ada@dorm.pt","species_type_id":1,"extra_unmapped":9}]'
    )
    raw_g = _hyd.hydrate_rows([("ADA@DORM.PT", 1), (None, 1)], cols_guest_td[:2], target=Guest)
    assert isinstance(raw_g[0], Guest)
    assert raw_g[0].email == "ada@dorm.pt"
    assert int(raw_g[0].species_type_id) == 1
    assert isinstance(raw_g[1], Guest)
    assert raw_g[1].email is None
    hydrated_g = _hyd.hydrate_table_from_tuples(Guest, [("ADA@DORM.PT", 1)], cols_guest_td[:2])
    assert isinstance(hydrated_g[0], Guest)
    assert hydrated_g[0].email == "ada@dorm.pt"
    assert int(hydrated_g[0].species_type_id) == 1

    # Flat & Nested target wrappers + _hydrate_model_rows empty rows
    assert _hyd._hydrate_model_rows(_TrustedPyd, [], cols_bt) == []
    assert _ht.hydrate_flat_into((_TrustedPyd, {}), [], cols_bt) == []

    flat_wrap = FlatIntoTarget(_TrustedPyd, {})
    nested_wrap = object.__new__(NestedIntoTarget)
    nested_wrap.__pg_nested_plan__ = (
        _TrustedPyd,
        "model",
        False,
        (),
        None,
        (("a", 0), ("beta", 1)),
    )

    cols_dto = (_cd("a", _oids.OID_INT4), _cd("beta", _oids.OID_TEXT))
    assert _ht.hydrate_flat_into((_TrustedPyd, {}), [(7, "hi")], cols_dto) == [
        _TrustedPyd(a=7, beta="hi")
    ]
    assert (
        _hyd.decoded_rows_to_json_bytes([(7, "hi")], cols_dto, target=flat_wrap)
        == b'[{"a":7,"b":"hi"}]'
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([(7, "hi")], cols_dto, target=nested_wrap)
        == b'[{"a":7,"b":"hi"}]'
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([(7, "hi")], cols_dto, target=_TrustedPyd)
        == b'[{"a":7,"b":"hi"}]'
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([(7, "hi")], cols_dto, target=_TrustedPyd, single=True)
        == b'{"a":7,"b":"hi"}'
    )
    assert (
        _hyd.decoded_rows_to_json_bytes([(7, "hi")], cols_dto, target=None)
        == b'[{"a":7,"beta":"hi"}]'
    )
    assert (
        _hyd.rows_to_json_bytes([(7, "hi")], cols_dto, target=_TrustedPyd) == b'[{"a":7,"b":"hi"}]'
    )

    # BYTEA column falls back cleanly to stdlib json.dumps with PG hex formatting
    cols_bin = (_cd("b", _oids.OID_BYTEA),)
    rows_bin: list[object] = [(b"\xde\xad",)]
    assert _hyd.rows_to_json_bytes(rows_bin, cols_bin, shape_hash=99) == b'[{"b":"\\\\xdead"}]'

    # Range, Point, and Box serialize cleanly in JsonMode.CLIENT
    cols_pg = (
        _cd("stay", _oids.OID_DATERANGE),
        _cd("pt", _oids.OID_POINT),
        _cd("area", _oids.OID_BOX),
    )
    pg_json = _hyd.decoded_rows_to_json_bytes(
        [
            (
                Range(date(2026, 1, 1), date(2026, 1, 5)),
                Point(1.5, 2.5),
                Box(Point(3.0, 4.0), Point(1.0, 2.0)),
            )
        ],
        cols_pg,
        single=True,
    )
    assert (
        pg_json
        == b'{"stay":"[2026-01-01,2026-01-05)","pt":"(1.5,2.5)","area":"((3.0,4.0),(1.0,2.0))"}'
    )
    assert _hj._json_encode_default(Range(empty=True)) == "empty"
    assert _hj._json_encode_default(Range(1, None, lower_inc=False, upper_inc=True)) == "(1,]"

    assert _hj._json_encode_default(Decimal("12.34")) == "12.34"
    assert _hj._json_encode_default(date(2026, 5, 1)) == "2026-05-01"
    reg = Region(region_id=1, code="EU", name="Europe")
    reg_d = _hj._json_encode_default(reg)
    assert isinstance(reg_d, dict)
    assert reg_d["code"] == "EU"
    assert _hj._row_to_json_obj(reg, ("region_id", "code", "name")) == reg_d
    bt = BankTransfer(booking_id=1, amount=Decimal("5.00"), iban="DE001")
    bt_d = _hj._json_encode_default(bt)
    assert isinstance(bt_d, dict)
    assert bt_d["iban"] == "<redacted>"
    assert _hj._row_to_json_obj(_TrustedPyd(a=1, beta="hi"), ("a", "b")) == {"a": 1, "b": "hi"}
    assert _hj._row_to_json_obj(_SlottedDc(a=1, b="hi"), ("a", "b")) == {"a": 1, "b": "hi"}
    assert _hj._row_to_json_obj(42, ("a",)) == 42

    # Partially-selected STI table in JsonMode.CLIENT omits unselected columns (matches SERVER)
    sti_partial_json = _hyd.decoded_rows_to_json_bytes(
        [(1, int(PaymentMethod.CARD))], cols_pay, target=Payment
    )
    assert sti_partial_json == b'[{"payment_id":1,"payment_method_type_id":1}]'

    # TableInfo stub with missing slot descriptor safely skips unmapped slot
    class _MissingSlotCol:
        _slot_name = "_col_missing"
        secret = False

    class _StubWithMissingSlot:
        __slots__ = ()
        __pg_meta__: ClassVar[TableInfo] = TableInfo(
            columns={"missing": _MissingSlotCol()},
        )

    assert _hyd._table_json_getters(_StubWithMissingSlot) == ()

    # BaseModel & dataclass DTOs with object-typed PG values use _json_encode_default fallback
    class _ObjPyd(BaseModel):
        payload: object

    @dataclass(frozen=True, slots=True)
    class _ObjDc:
        payload: object

    partial_card = _hyd.hydrate_decoded_rows(
        [(1, int(PaymentMethod.CARD))], cols_pay, target=Payment
    )[0]
    cols_obj = (_cd("payload", _oids.OID_TEXT),)
    for sample, expected_frag in (
        (Point(1.5, 2.5), b'"(1.5,2.5)"'),
        (Box(Point(3.0, 4.0), Point(1.0, 2.0)), b'"((3.0,4.0),(1.0,2.0))"'),
        (Range(1, 5), b'"[1,5)"'),
        (partial_card, b'{"payment_id":1,"payment_method_type_id":1}'),
    ):
        for dto_cls in (_ObjPyd, _ObjDc):
            assert _hyd.decoded_rows_to_json_bytes(
                [(sample,)], cols_obj, target=dto_cls, single=True
            ) == (b'{"payload":' + expected_frag + b"}")
            assert _hyd.decoded_rows_to_json_bytes(
                [(sample,)], cols_obj, target=dto_cls, single=False
            ) == (b'[{"payload":' + expected_frag + b"}]")


async def test_runtime_client_json_none_readonly_ddl_and_probe_error() -> None:
    import pgdorm as pgd
    from pgdorm.enums import JsonMode, PoolMode

    _exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
    _exec_rtx = importlib.import_module("pgdorm.runtime._exec._read_tx")
    _exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
    _exec_pw = importlib.import_module("pgdorm.runtime._exec._probe_wire")
    _prim = importlib.import_module("pgdorm.runtime._primitives")
    _wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    empty_res = _wt.WireStmtResult(
        columns=(),
        rows=[],
        rows_affected=0,
        command_tag="SELECT 0",
        prepared_hit=False,
        sql="",
        op_tag=None,
    )

    class _EmptyConn:
        is_closed = False
        poisoned = False
        tx_status = b"T"

        async def execute_batch(
            self, stmts: list[object], *, on_flush: object = None
        ) -> list[object]:
            _ = on_flush
            return [empty_res for _ in stmts]

    class _EmptyEngine:
        pool_mode = PoolMode.DIRECT
        search_path_sql = None

        async def acquire(self) -> _EmptyConn:
            return _EmptyConn()

        def release(self, _conn: object) -> None:
            return None

        def record_flush(self, *_args: object, **_kwargs: object) -> None:
            return None

    q = pgd.select_expr(pgd.lit(1))
    compiled = pgd.compile(q)
    empty_eng = _EmptyEngine()
    empty_conn = _EmptyConn()
    assert (
        await _exec_re.run_pool_json(
            empty_eng,  # ty: ignore[invalid-argument-type]
            q,
            compiled,
            mode=JsonMode.CLIENT,
            single=True,
            allow_none=True,
        )
        is None
    )
    rtx = _exec_rtx.ReadTransaction(
        empty_eng,  # ty: ignore[invalid-argument-type]
        empty_conn,  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        options=_prim.TxOptions(),
    )
    assert await rtx.json_one_or_none(q, mode=JsonMode.CLIENT) is None

    class _RoTable:
        __pg_read_only__ = True
        __pg_meta__ = TableInfo(read_only=True)

    with pytest.raises(pgd.errors.SchemaLintError, match="read_only=True"):
        _exec_ext.validate_create_all_targets(PoolMode.DIRECT, [_RoTable])

    rollback_calls: list[list[str]] = []

    class _ProbeFailConn:
        is_closed = False
        poisoned = False
        tx_status = b"T"

        async def execute_batch(self, stmts: list[object]) -> list[object]:
            sqls = [getattr(s, "sql", "") for s in stmts]
            if sqls and sqls[0].startswith("ROLLBACK TO SAVEPOINT"):
                rollback_calls.append(sqls)
                return [empty_res for _ in stmts]
            raise RuntimeError("probe boom")

    fail_conn = _ProbeFailConn()
    hits, err_msg = await _exec_pw._exec_silent_probe_savepoint(
        fail_conn,  # ty: ignore[invalid-argument-type]
        _prim.WireStmt(sql="SELECT 1"),
    )
    assert hits is None
    assert err_msg == "probe boom"
    assert rollback_calls

    # ReadPool.explain rejects non-Role ExplainOptions.role with TypeError (never silently ignored)
    from pgdorm.runtime import ExplainOptions, ReadPool

    _scoped_mod = importlib.import_module("pgdorm.runtime._pool._scoped")

    rpool = ReadPool._from_engine(
        empty_eng,  # ty: ignore[invalid-argument-type]
        search_path=None,
        pool_mode=PoolMode.DIRECT,
        owns_pool=False,
    )
    with pytest.raises(TypeError, match=r"pg\.Role"):
        await rpool.explain(
            pgd.select(Region),
            ExplainOptions(role="not_a_role"),  # ty: ignore[invalid-argument-type]
        )

    # ScopedPool.one_or_none propagates stmt context on MultipleResultsError
    two_res = _wt.WireStmtResult(
        columns=(
            ColumnDesc(name="region_id", type_oid=_oids.OID_INT8, format_code=1),
            ColumnDesc(name="code", type_oid=_oids.OID_TEXT, format_code=1),
            ColumnDesc(name="name", type_oid=_oids.OID_TEXT, format_code=1),
        ),
        rows=[(1, "EU", "Europe"), (2, "AF", "Africa")],
        rows_affected=2,
        command_tag="SELECT 2",
        prepared_hit=False,
        sql="",
        op_tag=None,
    )

    class _TwoRowConn(_EmptyConn):
        async def execute_batch(
            self, stmts: list[object], *, on_flush: object = None
        ) -> list[object]:
            _ = on_flush
            return [two_res for _ in stmts]

    class _TwoRowEngine(_EmptyEngine):
        async def acquire(self) -> _TwoRowConn:
            return _TwoRowConn()

    scoped = _scoped_mod.ScopedPool(
        _TwoRowEngine(),  # ty: ignore[invalid-argument-type]
        role=pgd.Role("app_user"),
        base_settings=(("role", "app_user"),),
        search_path=None,
        pool_mode=PoolMode.DIRECT,
    )
    with pytest.raises(pgd.errors.MultipleResultsError, match="region"):
        await scoped.one_or_none(pgd.select(Region))


def test_slotted_pydantic_dataclass_preserves_validation() -> None:
    @pydantic_dataclass(slots=True, frozen=True)
    class _StrictSlottedPdc:
        age: int = Field(ge=0)

    assert _hn._build_slotted_dc_ctor(_StrictSlottedPdc, ("age",)) is None
    plan = (_StrictSlottedPdc, "model", False, (), None, (("age", 0),))
    assert _ht.hydrate_nested_into(plan, [(7,)]) == [_StrictSlottedPdc(age=7)]
    with pytest.raises(ValidationError):
        _ht.hydrate_nested_into(plan, [(-5,)])
