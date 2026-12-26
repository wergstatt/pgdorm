import importlib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Annotated, Any, List, TypeVar  # noqa: UP035 — tests bare List origin validation
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, RootModel, TypeAdapter, ValidationError

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.model import (
    JsonObject,
    JsonValue,
    jsonb,
    resolve_jsonb_type,
)
from tests.test_support.model_fixtures import (
    AliasedJsonbDoc,
    AuditTag,
    ClickPayload,
    MemberProfile,
    ProfilePrefs,
    ViewPayload,
)


def test_typed_jsonb_columns_validation_hydration_and_pydantic_fastapi() -> None:
    assert MemberProfile.prefs.pg_type == "jsonb"
    assert MemberProfile.prefs.nullable is False
    assert MemberProfile.opt_prefs.nullable is True
    assert MemberProfile.audit.pg_type == "jsonb"
    assert MemberProfile.payload.pg_type == "jsonb"
    assert MemberProfile.plain_union.nullable is True

    ddl_mod = importlib.import_module("pgdorm._pgdorm")
    ddls = [
        d.sql for d in ddl_mod.RustCompiledDdl.create_table_from_ir(MemberProfile._to_ir_spec())
    ]
    assert any("prefs JSONB NOT NULL" in s for s in ddls)
    assert any("USING gin (prefs)" in s for s in ddls)
    assert any("USING gin (prefs jsonb_path_ops)" in s for s in ddls)

    row = MemberProfile(
        member_profile_id=1,
        prefs=ProfilePrefs(theme="dark", tags=["vip"]),
        payload=ClickPayload(target="signup"),
        plain_union=ViewPayload(seconds=12),
    )
    assert row.prefs == ProfilePrefs(theme="dark", tags=["vip"])
    assert row.opt_prefs is None
    assert row.audit == AuditTag(source="cli", score=1)
    assert isinstance(row.payload, ClickPayload)
    assert isinstance(row.plain_union, ViewPayload)

    coerced = MemberProfile(
        prefs={"theme": "solarized", "alerts": False},  # ty: ignore[invalid-argument-type]
        payload={"kind": "view", "seconds": 42},  # ty: ignore[invalid-argument-type]
    )
    assert coerced.prefs == ProfilePrefs(theme="solarized", alerts=False)
    assert coerced.payload == ViewPayload(seconds=42)

    with pytest.raises(ValidationError):
        MemberProfile(prefs=None, payload=ClickPayload(target="x"))  # ty: ignore[invalid-argument-type]
    with pytest.raises(ValidationError):
        MemberProfile(
            prefs=ProfilePrefs(),
            payload={"kind": "unknown"},  # ty: ignore[invalid-argument-type]
        )

    dec: Any = MemberProfile.prefs.type_decorator
    assert dec is not None
    bound = MemberProfile.prefs._bind_value(row.prefs)
    assert bound == {"theme": "dark", "alerts": True, "tags": ["vip"]}
    assert dec.process_result_value(bound) == row.prefs
    assert dec.process_result_value('{"theme":"dark","alerts":true,"tags":["vip"]}') == row.prefs

    ta = TypeAdapter(MemberProfile)
    dumped = ta.dump_json(row)
    assert b'"dark"' in dumped
    reloaded = ta.validate_json(dumped)
    assert reloaded.prefs == row.prefs
    assert reloaded.audit == row.audit
    assert reloaded.payload == row.payload
    assert "properties" in ta.json_schema()
    assert AliasedJsonbDoc.payload.pg_type == "jsonb"
    assert isinstance(AliasedJsonbDoc(payload=ClickPayload(target="go")).payload, ClickPayload)


def test_typed_jsonb_rejects_untyped_bags_and_missing_pydantic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BadRoot(RootModel[dict[str, str]]):
        pass

    bad_types: tuple[Any, ...] = (
        dict,
        dict[str, Any],
        JsonObject,
        JsonValue,
        list[int],
        list[ProfilePrefs],
        object,
        Any,
        str,
        int,
        type(None),
        BaseModel,
        BadRoot,
        ProfilePrefs | dict[str, str],
        ProfilePrefs | str,
        Annotated[dict[str, str], "meta"],
    )
    for bad_ty in bad_types:
        with pytest.raises(pgd.SchemaLintError, match="Untyped JSONB bags"):
            type(
                "BadJsonbBag",
                (pgd.Table,),
                {
                    "__annotations__": {"bad_jsonb_bag_id": pgd.Col[int], "bag": pgd.Col[bad_ty]},
                    "bad_jsonb_bag_id": pgd.pk(),
                    "bag": jsonb(),
                },
                schema="ext",
            )

    monkeypatch.setitem(sys.modules, "pydantic", None)
    with pytest.raises(ImportError, match=r"pip install 'pgdorm\[pydantic\]'"):

        class NoPydanticTable(pgd.Table, schema="ext"):
            no_pydantic_table_id: pgd.Col[int] = pgd.pk()
            prefs: pgd.Col[ProfilePrefs] = jsonb()

    with pytest.raises(pgd.SchemaLintError, match="Untyped JSONB bags"):

        class NoPydanticUntypedBag(pgd.Table, schema="ext"):
            no_pydantic_untyped_bag_id: pgd.Col[int] = pgd.pk()
            bag: pgd.Col[dict[str, str]] = jsonb()


def test_stdlib_dataclass_jsonb_fallback_roundtrip_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Mode(IntEnum):
        FAST = 1
        SLOW = 2

    class _UidEnum(Enum):
        A = UUID("01960000-0000-7000-8000-000000000001")
        B = UUID("01960000-0000-7000-8000-000000000002")

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _Child:
        label: str
        count: int = 0

    type _TagAlias = Annotated[str, "tag"]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _FullPayload:
        flag: bool
        n: int
        ratio: float
        tag: _TagAlias
        uid: UUID
        ts: datetime
        day: date
        clock: time
        amount: Decimal
        mode: _Mode
        uid_enum: _UidEnum
        items: list[int]
        var_tup: tuple[str, ...]
        pair: tuple[int, str]
        mapping: dict[str, int]
        child: _Child
        opt_note: str | None = None
        always_none: None = None
        opt_tags: list[str] = field(default_factory=list)

    # Injectable loader bypasses pydantic cleanly without mocking
    res = resolve_jsonb_type(
        pgd.Col[_FullPayload], col_origin=pgd.Col, _pydantic_loader=lambda: None
    )
    assert res.pg_type == "jsonb"
    assert res.nullable is False
    adapter: Any = res.type_decorator
    assert type(adapter).__name__ == "_DataclassJsonbAdapter"

    res_opt = resolve_jsonb_type(
        pgd.Col[_FullPayload | None], col_origin=pgd.Col, _pydantic_loader=lambda: None
    )
    assert res_opt.nullable is True
    assert type(res_opt.type_decorator).__name__ == "_DataclassJsonbAdapter"

    # Multi-arm union or BaseModel without pydantic raises crisp ImportError
    with pytest.raises(ImportError, match=r"BaseModel or union types requires pydantic"):
        resolve_jsonb_type(
            pgd.Col[_Child | AuditTag], col_origin=pgd.Col, _pydantic_loader=lambda: None
        )
    with pytest.raises(ImportError, match=r"BaseModel or union types requires pydantic"):
        resolve_jsonb_type(
            pgd.Col[Annotated[_Child | ProfilePrefs | None, "meta"]],
            col_origin=pgd.Col,
            _pydantic_loader=lambda: None,
        )
    with pytest.raises(ImportError, match=r"BaseModel or union types requires pydantic"):
        resolve_jsonb_type(pgd.Col[ProfilePrefs], col_origin=pgd.Col, _pydantic_loader=lambda: None)

    # Untyped bags, primitives, plain classes, and invalid unions raise SchemaLintError even
    # when pydantic is absent (never misleading ImportError).
    class _PlainClass:
        pass

    class _NoPydanticRoot(RootModel[dict[str, str]]):
        pass

    untyped_without_pydantic: tuple[Any, ...] = (
        dict,
        dict[str, str],
        Mapping,
        Mapping[str, int],
        frozendict,
        frozendict[str, int],
        list,
        list[int],
        tuple[int, str],
        set[str],
        int,
        str,
        Any,
        object,
        type(None),
        JsonObject,
        JsonValue,
        BaseModel,
        _NoPydanticRoot,
        _PlainClass,
        int | str,
        ProfilePrefs | dict[str, str],
        _Child | str,
        Annotated[dict[str, str], "meta"],
    )
    for bad_ty in untyped_without_pydantic:
        with pytest.raises(pgd.SchemaLintError, match="Untyped JSONB bags"):
            resolve_jsonb_type(pgd.Col[bad_ty], col_origin=pgd.Col, _pydantic_loader=lambda: None)

    uid = uuid4()
    ts = datetime(2026, 5, 1, 12, 30, 0)
    day = date(2026, 5, 1)
    clk = time(12, 30, 0)
    sample = _FullPayload(
        flag=True,
        n=7,
        ratio=1.5,
        tag="vip",
        uid=uid,
        ts=ts,
        day=day,
        clock=clk,
        amount=Decimal("42.50"),
        mode=_Mode.FAST,
        uid_enum=_UidEnum.A,
        items=[1, 2],
        var_tup=("a", "b"),
        pair=(3, "x"),
        mapping={"k": 9},
        child=_Child(label="nested"),
        opt_note="hi",
    )
    assert adapter.validate_value(sample) is sample
    encoded = adapter.process_bind_param(sample)
    assert encoded["uid"] == str(uid)
    assert encoded["amount"] == "42.50"
    assert encoded["mode"] == 1
    assert encoded["uid_enum"] == str(_UidEnum.A.value)
    assert encoded["var_tup"] == ["a", "b"]
    assert encoded["pair"] == [3, "x"]
    assert encoded["child"] == {"label": "nested", "count": 0}

    # Result decoding from dict, JSON str, JSON bytes, and native typed values
    assert adapter.process_result_value(encoded) == sample
    dumped = json.dumps(encoded)
    assert adapter.process_result_value(dumped) == sample
    assert adapter.process_result_value(dumped.encode("utf-8")) == sample

    # Native Python values already decoded in dict (UUID, temporal, Decimal, Enum, tuple)
    native_dict = {
        **encoded,
        "uid": uid,
        "ts": ts,
        "day": day,
        "clock": clk,
        "amount": Decimal("42.50"),
        "mode": _Mode.FAST,
        "uid_enum": _UidEnum.A,
        "var_tup": ("a", "b"),
        "pair": (3, "x"),
        "opt_note": None,
        "always_none": None,
    }
    expected_no_note = replace(sample, opt_note=None)
    assert adapter.process_result_value(native_dict) == expected_no_note
    # Default omission on decode (opt_note, always_none, opt_tags omitted)
    minimal_dict = {k: v for k, v in encoded.items() if k not in ("opt_note", "opt_tags")}
    assert adapter.process_result_value(minimal_dict) == expected_no_note
    # Numeric Decimal decode (int/float)
    assert adapter.process_result_value({**encoded, "amount": 10}) == replace(
        sample, amount=Decimal(10)
    )
    # Encodes None for opt_note & always_none
    none_sample = replace(sample, opt_note=None)
    assert adapter.process_bind_param(none_sample)["opt_note"] is None

    # Strict validation: rejects raw dict on bind/validate and non-dict on decode
    with pytest.raises(TypeError, match="Expected _FullPayload"):
        adapter.validate_value(encoded)
    with pytest.raises(TypeError, match="Expected _FullPayload"):
        adapter.process_bind_param(encoded)
    with pytest.raises(TypeError, match="Expected JSON object"):
        adapter.process_result_value([1, 2, 3])

    # Unknown keys and missing required fields on decode
    with pytest.raises(ValueError, match="Unknown field"):
        adapter.process_result_value({**encoded, "extra_key": 1})
    with pytest.raises(ValueError, match="Missing required field"):
        adapter.process_result_value({k: v for k, v in encoded.items() if k != "flag"})

    # Scalar & container encode errors (bool-as-int, non-finite float/Decimal, date vs datetime)
    bad_encode_cases: list[tuple[str, Any, type[Exception]]] = [
        ("flag", 1, TypeError),
        ("n", True, TypeError),
        ("ratio", True, TypeError),
        ("ratio", float("inf"), ValueError),
        ("tag", 123, TypeError),
        ("uid", "not-uuid-obj", TypeError),
        ("ts", day, TypeError),
        ("day", ts, TypeError),
        ("clock", "12:00", TypeError),
        ("amount", 1.5, TypeError),
        ("amount", Decimal("NaN"), ValueError),
        ("mode", 1, TypeError),
        ("items", (1, 2), TypeError),
        ("var_tup", ["a"], TypeError),
        ("pair", (1,), ValueError),
        ("mapping", [1], TypeError),
        ("mapping", {1: 2}, TypeError),
        ("child", {"label": "x"}, TypeError),
        ("tag", None, TypeError),
    ]
    for field_name, bad_val, err_cls in bad_encode_cases:
        bad_inst = replace(sample, **{field_name: bad_val})
        with pytest.raises(err_cls):
            adapter.process_bind_param(bad_inst)

    # Scalar & container decode errors
    bad_decode_cases: list[tuple[str, Any, type[Exception]]] = [
        ("flag", "yes", TypeError),
        ("n", False, TypeError),
        ("ratio", False, TypeError),
        ("uid", 123, TypeError),
        ("ts", 123, TypeError),
        ("day", ts, TypeError),
        ("clock", 123, TypeError),
        ("amount", True, TypeError),
        ("amount", "not-a-dec", ValueError),
        ("amount", "NaN", ValueError),
        ("mode", 999, ValueError),
        ("mode", True, TypeError),
        ("mode", False, TypeError),
        ("uid_enum", "not-a-uuid", ValueError),
        ("items", "not-list", TypeError),
        ("var_tup", "not-seq", TypeError),
        ("pair", [1], ValueError),
        ("mapping", [1], TypeError),
        ("mapping", {1: 2}, TypeError),
        ("tag", None, TypeError),
    ]
    for field_name, bad_val, err_cls in bad_decode_cases:
        with pytest.raises(err_cls):
            adapter.process_result_value({**encoded, field_name: bad_val})

    # Unsupported field type annotations (bare list, non-str dict key, set, bytes, union, TypeVar)
    _T = TypeVar("_T")

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadList:
        x: List  # noqa: UP006

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadDict:
        x: dict[int, str]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadContainer:
        x: set[int]

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadType:
        x: bytes

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadUnion:
        x: int | str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class _BadTypeVar:
        x: Any = None

    _BadTypeVar.__annotations__["x"] = _T

    bad_dc_cases: tuple[tuple[type[object], object, object], ...] = (
        (_BadList, _BadList(x=[]), []),
        (_BadDict, _BadDict(x={1: "a"}), {1: "a"}),
        (_BadContainer, _BadContainer(x={1}), [1]),
        (_BadType, _BadType(x=b"x"), "x"),
        (_BadUnion, _BadUnion(x=1), 1),
        (_BadTypeVar, _BadTypeVar(x=1), 1),
    )
    for dc_cls, inst_obj, dec_val in bad_dc_cases:
        bad_ad: Any = resolve_jsonb_type(
            pgd.Col[dc_cls], col_origin=pgd.Col, _pydantic_loader=lambda: None
        ).type_decorator
        with pytest.raises(TypeError):
            bad_ad.process_bind_param(inst_obj)
        with pytest.raises(TypeError):
            bad_ad.process_result_value({"x": dec_val})

    # Verify Table construction invokes _validate_col_value on _DataclassJsonbAdapter
    dc_audit_ad = resolve_jsonb_type(
        pgd.Col[AuditTag], col_origin=pgd.Col, _pydantic_loader=lambda: None
    ).type_decorator
    monkeypatch.setattr(MemberProfile.audit, "type_decorator", dc_audit_ad)
    ok_row = MemberProfile(
        prefs=ProfilePrefs(), payload=ClickPayload(target="x"), audit=AuditTag(source="dc")
    )
    assert ok_row.audit == AuditTag(source="dc")
    with pytest.raises(TypeError, match="Expected AuditTag"):
        MemberProfile(
            prefs=ProfilePrefs(),
            payload=ClickPayload(target="x"),
            audit={"source": "raw"},  # ty: ignore[invalid-argument-type]
        )

    # Verify default _load_pydantic() fallback when pydantic module is absent
    monkeypatch.setitem(sys.modules, "pydantic", None)
    dc_col_res = resolve_jsonb_type(pgd.Col[AuditTag], col_origin=pgd.Col)
    dc_dec: Any = dc_col_res.type_decorator
    assert type(dc_dec).__name__ == "_DataclassJsonbAdapter"
    with pytest.raises(TypeError, match="Expected AuditTag"):
        dc_dec.validate_value({"source": "raw"})
