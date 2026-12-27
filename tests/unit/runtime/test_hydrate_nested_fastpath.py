"""Unit tests for pre-bound slot setters and trusted BaseModel nested hydration fast paths."""

import importlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import ClassVar, NamedTuple

import pytest
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, RootModel, field_validator

from tests.test_support.dorm import (
    BankTransfer,
    CardPayment,
    FrontDeskNote,
    Payment,
    PaymentMethod,
    Region,
)

_oids = importlib.import_module("pgdorm.runtime._primitives._codecs_oids")
_hyd = importlib.import_module("pgdorm.runtime._primitives._hydrate")
_hj = importlib.import_module("pgdorm.runtime._primitives._hydrate_json")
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

    # Non-BaseModel with model_fields & RootModel do not trigger trusted path
    assert _hn._is_trusted_pydantic_model(_RootPyd, ("root",)) is None
    assert _hn._is_trusted_pydantic_model(_DuckModelFields, ("a",)) is None
    duck_plan = (_DuckModelFields, "model", False, (), None, (("a", 0),))
    duck_out = _ht.hydrate_nested_into(duck_plan, [(11,)])
    assert len(duck_out) == 1
    assert isinstance(duck_out[0], _DuckModelFields)
    assert duck_out[0].a == 11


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

    class _EnumStiRoot:
        __slots__ = ("_col_kind",)
        _col_kind: object
        __pg_columns__: ClassVar[dict[str, object]] = {"kind": _DiscCol()}
        __pg_col_bits__: ClassVar[dict[str, int]] = {"kind": 1}
        __pg_variants__: ClassVar[dict[object, type[object]]] = {_KindEnum.ALPHA: _EnumStiVariant}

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
    import struct

    def _pack_row(*cells: bytes | None) -> bytes:
        buf = bytearray(struct.pack("!H", len(cells)))
        for c in cells:
            if c is None:
                buf.extend(struct.pack("!i", -1))
            else:
                buf.extend(struct.pack("!i", len(c)))
                buf.extend(c)
        return bytes(buf)

    # Cached pydantic_core.SchemaSerializer fast path (per shape_hash & single)
    cols_int = (
        ColumnDesc(
            name="x",
            table_oid=0,
            attr_num=0,
            type_oid=_oids.OID_INT4,
            type_size=4,
            type_mod=-1,
            format_code=1,
        ),
    )
    raw_int = [_pack_row(struct.pack("!i", 7))]
    assert _hyd.rows_to_json_bytes(raw_int, cols_int, shape_hash=12345) == b'[{"x":7}]'
    assert _hyd.rows_to_json_bytes(raw_int, cols_int, single=True, shape_hash=12345) == b'{"x":7}'
    assert _hyd.rows_to_json_bytes([], cols_int, single=True, shape_hash=12345) == b"null"

    # BYTEA column falls back cleanly to stdlib json.dumps with PG hex formatting
    cols_bin = (
        ColumnDesc(
            name="b",
            table_oid=0,
            attr_num=0,
            type_oid=_oids.OID_BYTEA,
            type_size=-1,
            type_mod=-1,
            format_code=1,
        ),
    )
    raw_bin = [_pack_row(b"\xde\xad")]
    assert _hyd.rows_to_json_bytes(raw_bin, cols_bin, shape_hash=99) == b'[{"b":"\\\\xdead"}]'

    # Direct _json_encode_default / _row_to_json_obj / _format_tid / text-decoder helpers
    assert _hj._json_encode_default(Decimal("12.34")) == "12.34"
    assert _hj._json_encode_default(date(2026, 5, 1)) == "2026-05-01"
    reg = Region(region_id=1, code="EU", name="Europe")
    reg_d = _hj._json_encode_default(reg)
    assert isinstance(reg_d, dict)
    assert reg_d["code"] == "EU"
    bt = BankTransfer(booking_id=1, amount=Decimal("5.00"), iban="DE001")
    bt_d = _hj._json_encode_default(bt)
    assert isinstance(bt_d, dict)
    assert bt_d["iban"] == "<redacted>"
    assert _hj._row_to_json_obj(_TrustedPyd(a=1, beta="hi"), ("a", "b")) == {"a": 1, "b": "hi"}
    assert _hj._row_to_json_obj(42, ("a",)) == 42
    assert _hj._format_tid_val("not-a-tid") == "not-a-tid"
    assert _hj._format_tid_val((3, 4)) == "(3,4)"
    assert _hj._format_tid_arr("not-a-list") == "not-a-list"
    assert _hj._format_tid_arr([(1, 2)]) == ["(1,2)"]
    tid_arr_col = ColumnDesc(
        name="ta",
        table_oid=0,
        attr_num=0,
        type_oid=_oids.OID_TID_ARRAY,
        type_size=-1,
        type_mod=-1,
        format_code=1,
    )
    assert callable(_hj._json_col_decoder(tid_arr_col))
    txt_col = ColumnDesc(
        name="t",
        table_oid=0,
        attr_num=0,
        type_oid=_oids.OID_TEXT,
        type_size=-1,
        type_mod=-1,
        format_code=0,
    )
    assert _hj._json_col_decoder(txt_col)(memoryview(b"abc"), 0, 3) == "abc"


async def test_runtime_client_json_none_readonly_ddl_probe_error_and_scram_error() -> None:
    import base64
    import struct

    import pgdorm as pgd
    from pgdorm.enums import JsonMode, PoolMode

    _exec_re = importlib.import_module("pgdorm.runtime._exec._read_executor")
    _exec_rtx = importlib.import_module("pgdorm.runtime._exec._read_tx")
    _exec_ext = importlib.import_module("pgdorm.runtime._exec._extensions")
    _exec_pw = importlib.import_module("pgdorm.runtime._exec._probe_wire")
    _auth = importlib.import_module("pgdorm.runtime._primitives._auth")
    _dsn = importlib.import_module("pgdorm.runtime._primitives._dsn")
    _prim = importlib.import_module("pgdorm.runtime._primitives")
    _wt = importlib.import_module("pgdorm.runtime._primitives._wire_types")

    empty_res = _wt.WireStmtResult(
        columns=(),
        raw_rows=[],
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
    # 1. _read_executor.py:170,206 + _read_tx.py:337: CLIENT json_one_or_none -> None on 0 rows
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

    # 2. _extensions.py:37: validate_create_all_targets rejects read_only=True Table
    class _RoTable:
        __pg_read_only__ = True

    with pytest.raises(pgd.SchemaLintError, match="read_only=True"):
        _exec_ext.validate_create_all_targets(PoolMode.DIRECT, [_RoTable])

    # 3. _probe_wire.py:105-107: _exec_silent_probe_savepoint catches Exception & rolls back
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

    # 4. _auth.py:307: SCRAM SASLFinal tag2 == ord("E") raises _AuthPgError
    sent_frames: list[bytes] = []
    salt = base64.b64encode(b"0123456789abcdef").decode("ascii")

    def _send(frame: bytes) -> None:
        sent_frames.append(frame)

    step = 0

    async def _read_msg() -> tuple[int, bytes]:
        nonlocal step
        step += 1
        if step == 1:
            first_msg = sent_frames[0]
            idx = first_msg.index(b"n=,r=")
            nonce = first_msg[idx + 5 :].decode("ascii")
            sfirst = f"r={nonce}srv,s={salt},i=4096".encode("ascii")
            return ord("R"), struct.pack("!I", 11) + sfirst
        return ord("E"), b"C28P01\x00Mpassword authentication failed\x00\x00"

    cfg = _auth.HandshakeConfig(
        dsn=_dsn.parse_dsn("postgresql://u:pw@localhost/db"),
        password="pw",
        application_name="app",
    )
    with pytest.raises(_auth._AuthPgError):
        await _auth._do_sasl_auth(
            ["SCRAM-SHA-256"],
            cfg,
            _send,
            _read_msg,
        )
