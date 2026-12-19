import gc
import importlib
import json
import sys
import weakref
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Annotated, Any, List, TypeVar  # noqa: UP035 — tests bare List origin validation
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, RootModel, TypeAdapter, ValidationError

import pgdorm as pg
from pgdorm.enums import ExtractField, IndexMethod
from pgdorm.model import (
    CustomType,
    Int4,
    RegConfig,
    int4,
    jsonb,
    resolve_jsonb_type,
    resolve_pg_type,
    text_array,
)
from tests.test_support.dorm import DoorEvent, Dormitory, GuestReview
from tests.test_support.model_fixtures import (
    AliasedJsonbDoc,
    AuditTag,
    ClickPayload,
    MemberProfile,
    ProfilePrefs,
    ViewPayload,
)


def test_mixed_numeric_and_temporal_arithmetic_sql_and_param_types() -> None:
    # Decimal / float / int arithmetic & reverse operators
    q1 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.tariff_eur + 1,
            1 + DoorEvent.tariff_eur,
            DoorEvent.tariff_eur - 2,
            10 - DoorEvent.tariff_eur,
            DoorEvent.door_event_id * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur * 3,
            3 * DoorEvent.tariff_eur,
            DoorEvent.tariff_eur / 2,
        )
    )
    assert "tariff_eur + $1" in q1.sql
    assert "$2 + tariff_eur" in q1.sql
    assert "door_event_id * tariff_eur" in q1.sql

    q2 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.weight_kg + 1,
            2 + DoorEvent.weight_kg,
            DoorEvent.door_event_id + 1.5,
            1.5 + DoorEvent.door_event_id,
            DoorEvent.door_event_id * Decimal("2.5"),
            Decimal("2.5") / DoorEvent.door_event_id,
            DoorEvent.weight_kg + 1.5,
            DoorEvent.tariff_eur + 3_000_000_000,
        )
    )
    assert "BIGINT" in q2.param_types
    assert "DOUBLE PRECISION" in q2.param_types
    assert "NUMERIC" in q2.param_types

    # Temporal arithmetic: datetime +/- interval, datetime - datetime, date +/- int, interval * num
    delta = pg.lit(timedelta(minutes=30))
    duration = DoorEvent.scanned_at - DoorEvent.scanned_at
    q3 = pg.compile(
        pg.select(DoorEvent).columns(
            DoorEvent.scanned_at + DoorEvent.door_event_id * delta,
            DoorEvent.scanned_at - delta,
            duration,
            duration * 2,
            2 * duration,
            duration * 1.5,
            duration / 2,
        )
    )
    assert "scanned_at + door_event_id * $1" in q3.sql
    assert ") * $3" in q3.sql

    q3_date = pg.compile(
        pg.select(Dormitory).columns(
            Dormitory.opened_on + 7,
            Dormitory.opened_on - 3,
            Dormitory.opened_on - Dormitory.opened_on,
        )
    )
    assert "opened_on + $1" in q3_date.sql

    # Untyped expr arithmetic and non-numeric fallback (bool rejected as integer parameter)
    with pytest.raises(TypeError, match="boolean"):
        _ = DoorEvent.door_event_id + True
    q_rev = pg.compile(
        pg.select(DoorEvent).columns(
            pg.func("coalesce", DoorEvent.door_event_id, 0) + 1,
            DoorEvent.badge_code + "!",
        )
    )
    assert "coalesce(" in q_rev.sql

    # Mixed numeric comparisons
    q_cmp = pg.compile(
        pg.select(DoorEvent).where(
            (DoorEvent.tariff_eur > 0)
            & (DoorEvent.door_event_id < Decimal("9.5"))
            & (DoorEvent.door_event_id <= 9.5)
            & (DoorEvent.weight_kg >= 1)
            & (DoorEvent.door_event_id == Decimal(10))
            & (DoorEvent.door_event_id != 0)
            & (pg.func("abs", DoorEvent.door_event_id) > 0)
        )
    )
    assert "tariff_eur > $1" in q_cmp.sql
    assert "door_event_id < $2" in q_cmp.sql
    assert "door_event_id <= $3" in q_cmp.sql

    # Unary negation (-col, -expr, -subquery)
    sub_pts = pg.subquery(pg.select(DoorEvent).columns(DoorEvent.door_event_id).limit(1))
    q_neg = pg.compile(
        pg.select(DoorEvent).columns(
            -DoorEvent.door_event_id,
            -DoorEvent.weight_kg,
            -DoorEvent.tariff_eur,
            -duration,
            -(DoorEvent.tariff_eur + 1),
            -sub_pts,
        )
    )
    assert "-door_event_id" in q_neg.sql
    assert "-weight_kg" in q_neg.sql
    assert "-tariff_eur" in q_neg.sql
    assert "-(scanned_at - scanned_at)" in q_neg.sql
    assert "-(tariff_eur + $1)" in q_neg.sql
    assert "-(\n  SELECT " in q_neg.sql


def test_json_object_helper() -> None:
    empty_q = pg.compile(pg.select_expr(pg.json_object()))
    assert empty_q.sql == "SELECT json_build_object()"

    small_q = pg.compile(
        pg.select(GuestReview).columns(
            pg.json_object(id=GuestReview.guest_review_id, title=GuestReview.title)
        )
    )
    assert "json_build_object($1, guest_review_id, $2, title)" in small_q.sql

    # >50 fields automatically chunk into (jsonb_build_object(...) || ...)::json
    many_fields = {f"f{i}": i for i in range(55)}
    chunked_q = pg.compile(pg.select_expr(pg.json_object(**many_fields)))
    assert "cast(jsonb_build_object(" in chunked_q.sql
    assert " || jsonb_build_object(" in chunked_q.sql
    assert " AS JSON)" in chunked_q.sql


def test_full_text_search_and_whole_row_helpers() -> None:
    search_vec = pg.to_tsvector(GuestReview.title)
    q_fts = pg.compile(
        pg.select(GuestReview)
        .columns(
            GuestReview.guest_review_id,
            pg.ts_rank(search_vec, pg.websearch_to_tsquery("rust pg", config="english")),
            pg.ts_rank_cd(pg.to_tsvector(GuestReview.title), pg.to_tsquery("rust")),
            pg.plainto_tsquery("hello world", config="simple"),
            pg.phraseto_tsquery("hello world"),
            pg.to_tsvector(GuestReview.title, config="english"),
        )
        .where(
            search_vec.ts_match(pg.websearch_to_tsquery("elephant"))
            & search_vec.ts_match("dorm & room")
        )
    )
    assert "ts_rank(" in q_fts.sql
    assert "ts_rank_cd(" in q_fts.sql
    assert "websearch_to_tsquery(cast($1 AS REGCONFIG), $2)" in q_fts.sql
    assert "plainto_tsquery(cast($4 AS REGCONFIG), $5)" in q_fts.sql
    assert "phraseto_tsquery($6)" in q_fts.sql
    assert "@@ websearch_to_tsquery($8)" in q_fts.sql
    assert "@@ $9" in q_fts.sql
    assert "TSQUERY" in q_fts.param_types

    # Whole-row references on Table and aliased Table + expression argument
    rev = GuestReview.alias("r")
    q_row = pg.compile(
        pg.select(rev).columns(
            pg.table_row(rev),
            pg.row_to_json(rev),
            pg.to_jsonb(rev),
            pg.row_to_json(pg.table_row(GuestReview)),
            pg.to_jsonb(rev.title),
        )
    )
    assert "r" in q_row.sql
    assert "row_to_json(r)" in q_row.sql
    assert "to_jsonb(r)" in q_row.sql
    assert "row_to_json(guest_review)" in q_row.sql
    assert "to_jsonb(r.title)" in q_row.sql


def test_tsvector_type_annotations_compile_in_ddl() -> None:
    assert resolve_pg_type(pg.Col[pg.TsVector], col_origin=pg.Col).pg_type == "tsvector"
    assert resolve_pg_type(pg.Col[pg.TsQuery | None], col_origin=pg.Col).pg_type == "tsquery"
    with pytest.raises(TypeError, match=r"Cannot compare|Comparing Expr"):
        _ = pg.lit(1) == None  # noqa: E711 — tests TypeError guardrail on == None


def test_ltree_expression_operators_compile_cleanly() -> None:
    path = pg.cast(GuestReview.title, "ltree")
    other = pg.cast(pg.lit("Top.Science"), "ltree")
    q = pg.compile(
        pg.select(GuestReview)
        .columns(
            path.ltree_ancestor_of("Top.Science.Astronomy"),
            path.ltree_descendant_of(other),
            path.ltree_match("*.Science.*"),
            path.ltree_concat("Sub.Branch"),
            path.ltree_concat(other),
        )
        .where(path.ltree_ancestor_of("Top"))
    )
    assert "@> $1" in q.sql
    assert "<@ cast(" in q.sql
    assert "~ $3" in q.sql
    assert "|| $4" in q.sql
    assert "|| cast(" in q.sql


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
        pg.JsonObject,
        pg.JsonValue,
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
        with pytest.raises(pg.SchemaLintError, match="Untyped JSONB bags"):
            type(
                "BadJsonbBag",
                (pg.Table,),
                {
                    "__annotations__": {"bad_jsonb_bag_id": pg.Col[int], "bag": pg.Col[bad_ty]},
                    "bad_jsonb_bag_id": pg.pk(),
                    "bag": jsonb(),
                },
                schema="ext",
            )

    monkeypatch.setitem(sys.modules, "pydantic", None)
    with pytest.raises(ImportError, match=r"pip install 'pgdorm\[pydantic\]'"):

        class NoPydanticTable(pg.Table, schema="ext"):
            no_pydantic_table_id: pg.Col[int] = pg.pk()
            prefs: pg.Col[ProfilePrefs] = jsonb()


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
    res = resolve_jsonb_type(pg.Col[_FullPayload], col_origin=pg.Col, _pydantic_loader=lambda: None)
    assert res.pg_type == "jsonb"
    assert res.nullable is False
    adapter: Any = res.type_decorator
    assert type(adapter).__name__ == "_DataclassJsonbAdapter"

    res_opt = resolve_jsonb_type(
        pg.Col[_FullPayload | None], col_origin=pg.Col, _pydantic_loader=lambda: None
    )
    assert res_opt.nullable is True
    assert type(res_opt.type_decorator).__name__ == "_DataclassJsonbAdapter"

    # Multi-arm union or BaseModel without pydantic raises crisp ImportError
    with pytest.raises(ImportError, match=r"BaseModel or union types requires pydantic"):
        resolve_jsonb_type(
            pg.Col[_Child | AuditTag], col_origin=pg.Col, _pydantic_loader=lambda: None
        )
    with pytest.raises(ImportError, match=r"BaseModel or union types requires pydantic"):
        resolve_jsonb_type(pg.Col[ProfilePrefs], col_origin=pg.Col, _pydantic_loader=lambda: None)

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
    decoded_native = adapter.process_result_value(native_dict)
    assert decoded_native == _FullPayload(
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
        opt_note=None,
    )
    # Default omission on decode (opt_note, always_none, opt_tags omitted)
    minimal_dict = {k: v for k, v in encoded.items() if k not in ("opt_note", "opt_tags")}
    assert adapter.process_result_value(minimal_dict) == _FullPayload(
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
    )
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
            pg.Col[dc_cls], col_origin=pg.Col, _pydantic_loader=lambda: None
        ).type_decorator
        with pytest.raises(TypeError):
            bad_ad.process_bind_param(inst_obj)
        with pytest.raises(TypeError):
            bad_ad.process_result_value({"x": dec_val})

    # Verify Table construction invokes _validate_col_value on _DataclassJsonbAdapter
    dc_audit_ad = resolve_jsonb_type(
        pg.Col[AuditTag], col_origin=pg.Col, _pydantic_loader=lambda: None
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
    dc_col_res = resolve_jsonb_type(pg.Col[AuditTag], col_origin=pg.Col)
    dc_dec: Any = dc_col_res.type_decorator
    assert type(dc_dec).__name__ == "_DataclassJsonbAdapter"
    with pytest.raises(TypeError, match="Expected AuditTag"):
        dc_dec.validate_value({"source": "raw"})


def test_jsonb_query_operators_and_typed_literals() -> None:
    p_key = pg.param("k", str)
    p_obj = pg.param("obj")
    p_keys = pg.param("keys")

    q = pg.compile(
        pg.select(MemberProfile)
        .columns(
            MemberProfile.prefs.json_get("theme"),
            MemberProfile.prefs.json_get(0),
            MemberProfile.prefs.json_get(p_key),
            MemberProfile.prefs.json_get(GuestReview.title),
            MemberProfile.prefs.json_text("theme"),
            MemberProfile.prefs.json_text(1),
            MemberProfile.prefs.json_contains(ProfilePrefs(theme="dark")),
            MemberProfile.prefs.json_contains(AuditTag(source="web")),
            MemberProfile.prefs.json_contains({"theme": "dark"}),
            MemberProfile.prefs.json_contains(p_obj),
            MemberProfile.prefs.json_contains(MemberProfile.opt_prefs),
            MemberProfile.prefs.json_has_key("theme"),
            MemberProfile.prefs.json_has_key(p_key),
            MemberProfile.prefs.json_has_key(GuestReview.title),
            MemberProfile.prefs.json_has_any_key(["theme", "alerts"]),
            MemberProfile.prefs.json_has_any_key(p_keys),
            MemberProfile.prefs.json_has_any_key(text_array(["a", "b"])),
            MemberProfile.prefs.json_has_all_keys(("theme", "tags")),
        )
        .where(MemberProfile.prefs.json_text("theme") == "dark")
    )
    assert "->" in q.sql
    assert "->>" in q.sql
    assert "@>" in q.sql
    assert "?" in q.sql
    assert "?|" in q.sql
    assert "?&" in q.sql

    bad: Any = True
    with pytest.raises(TypeError, match="JSONB key must be str or int"):
        MemberProfile.prefs.json_get(bad)
    with pytest.raises(TypeError, match=r"json_has_key.*expects a str key"):
        MemberProfile.prefs.json_has_key(bad)
    with pytest.raises(TypeError, match="expects a sequence of str keys"):
        MemberProfile.prefs.json_has_any_key("theme")
    with pytest.raises(TypeError, match="keys must all be str"):
        MemberProfile.prefs.json_has_all_keys(["ok", bad])

    assert resolve_pg_type(pg.Col[RegConfig], col_origin=pg.Col).pg_type == "regconfig"
    q_lits = pg.compile(
        pg.select_expr(
            int4(7),
            text_array(("x", "y")),
            pg.lit(12, pg_type=Int4),
            pg.lit("english", pg_type=RegConfig),
            pg.lit("[1,2]", pg_type=CustomType("vector(2)")),
            pg.cast("english", RegConfig),
            pg.cast("[1,2]", CustomType("vector(2)")),
            pg.cast("[1,2]", CustomType("vector(2)"), returns=str),
            MemberProfile.prefs.json_text("theme").cast(CustomType("citext")),
        )
    )
    assert q_lits.param_types[:5] == ("INTEGER", "TEXT[]", "INTEGER", "REGCONFIG", "vector(2)")
    assert "AS REGCONFIG" in q_lits.sql
    assert "AS vector(2)" in q_lits.sql
    assert "AS citext" in q_lits.sql

    with pytest.raises(TypeError, match=r"pg\.int4.*expects an int"):
        int4(True)
    with pytest.raises(TypeError, match=r"pg\.text_array.*expects a sequence of str"):
        text_array("abc")
    with pytest.raises(TypeError, match=r"pg\.text_array.*elements must all be str"):
        text_array(["ok", bad])

    with pytest.raises(ValueError, match="Multiple indexes match"):
        pg.index_name(MemberProfile, MemberProfile.prefs)
    with pytest.raises(ValueError, match="Multiple indexes match"):
        pg.index_name(MemberProfile, MemberProfile.prefs, using=IndexMethod.GIN)


def test_expr_floordiv_and_interval_window_frame_bounds() -> None:
    from pgdorm import typing as pgt
    from pgdorm.enums import FrameBoundKind, FrameOffsetDir, FrameUnits

    # Floor division: int // int casts via NUMERIC + floor + BIGINT; Decimal/float use floor(a / b)
    q_div = pg.compile(
        pg.select(DoorEvent).columns(
            (DoorEvent.door_event_id + 1500) // 2,
            7 // DoorEvent.door_event_id,
            DoorEvent.door_event_id // pg.param("div_i"),
            DoorEvent.tariff_eur // 2,
            DoorEvent.tariff_eur // Decimal("2.5"),
            Decimal(10) // DoorEvent.door_event_id,
            DoorEvent.door_event_id // Decimal(2),
            DoorEvent.weight_kg // 2,
            DoorEvent.weight_kg // 2.5,
            10.0 // DoorEvent.door_event_id,
            DoorEvent.door_event_id // 2.0,
        )
    )
    assert "cast(floor(cast(door_event_id + $1 AS NUMERIC) / $2) AS BIGINT)" in q_div.sql
    assert "cast(floor(cast($3 AS NUMERIC) / door_event_id) AS BIGINT)" in q_div.sql
    assert "floor(tariff_eur / $5)" in q_div.sql
    assert "floor(tariff_eur / $6)" in q_div.sql
    assert "floor($7 / door_event_id)" in q_div.sql
    assert "floor(door_event_id / $8)" in q_div.sql
    assert "floor(weight_kg / $9)" in q_div.sql
    assert "floor(weight_kg / $10)" in q_div.sql
    assert "floor($11 / door_event_id)" in q_div.sql
    assert "floor(door_event_id / $12)" in q_div.sql

    # Subquery carrier recompilation through __floordiv__ and __rfloordiv__
    sub_int = pg.subquery(pg.select(DoorEvent).columns(DoorEvent.door_event_id).limit(1))
    q_sub_div = pg.compile(
        pg.select(DoorEvent).columns(sub_int // 2, 10 // sub_int),
        search_path="tenant_a",
    )
    assert "cast(floor(cast((\n  SELECT" in q_sub_div.sql
    assert "AS BIGINT)" in q_sub_div.sql

    # RANGE BETWEEN timedelta / Decimal / float window frame bounds
    q_frames = pg.compile(
        pg.select(DoorEvent).columns(
            pg.sum(DoorEvent.door_event_id).over(
                order_by=DoorEvent.scanned_at.asc(),
                frame=pg.range_between(
                    (timedelta(minutes=5), FrameOffsetDir.PRECEDING),
                    FrameBoundKind.CURRENT_ROW,
                ),
            ),
            pg.sum(DoorEvent.tariff_eur).over(
                order_by=DoorEvent.tariff_eur.asc(),
                frame=pg.range_between(
                    (Decimal(0), FrameOffsetDir.PRECEDING),
                    (Decimal("12.50"), FrameOffsetDir.FOLLOWING),
                ),
            ),
            pg.sum(DoorEvent.weight_kg).over(
                order_by=DoorEvent.weight_kg.asc(),
                frame=pg.range_between(
                    (0.0, FrameOffsetDir.PRECEDING),
                    (5.5, FrameOffsetDir.FOLLOWING),
                ),
            ),
        )
    )
    assert "RANGE BETWEEN $1 PRECEDING AND CURRENT ROW" in q_frames.sql
    assert "RANGE BETWEEN $2 PRECEDING AND $3 FOLLOWING" in q_frames.sql
    assert "RANGE BETWEEN $4 PRECEDING AND $5 FOLLOWING" in q_frames.sql

    # Validation edge cases: bad tuple arity, bool, negatives, NaN, Inf, non-RANGE units
    bad_tuple: Any = (1,)
    with pytest.raises(pg.QueryBuildError, match="2-tuple"):
        pgt.WindowFrame(units=FrameUnits.RANGE, start=bad_tuple)

    for bad_val in (
        True,
        "5 minutes",
        -1,
        timedelta(seconds=-1),
        Decimal("-0.01"),
        Decimal("NaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
        -0.5,
        float("nan"),
        float("inf"),
        float("-inf"),
    ):
        bad_bound: Any = (bad_val, FrameOffsetDir.PRECEDING)
        with pytest.raises(pg.QueryBuildError):
            pgt.WindowFrame(units=FrameUnits.RANGE, start=bad_bound)

    for non_range_unit in (FrameUnits.ROWS, FrameUnits.GROUPS):
        for non_int_off in (timedelta(minutes=5), Decimal("1.5"), 2.5):
            with pytest.raises(pg.QueryBuildError, match=r"requires FrameUnits\.RANGE"):
                pgt.WindowFrame(
                    units=non_range_unit,
                    start=(non_int_off, FrameOffsetDir.PRECEDING),
                )


def test_subquery_carrier_propagates_across_expr_and_builder_methods() -> None:
    sub_str = pg.subquery(pg.select(Dormitory).columns(Dormitory.name).limit(1))
    sub_int = pg.subquery(pg.select(DoorEvent).columns(DoorEvent.door_event_id).limit(1))
    sub_ts = pg.subquery(pg.select(DoorEvent).columns(DoorEvent.scanned_at).limit(1))

    big_fields = {f"k{i}": sub_str if i == 0 else i for i in range(52)}
    wrapped: tuple[pg.ExprBase, ...] = (
        sub_int % 3,
        sub_str.concat("-x"),
        sub_str.like("a%"),
        sub_str.not_like("b%"),
        sub_str.ilike("c%"),
        sub_str.ltree_ancestor_of("a.b"),
        sub_str.ltree_descendant_of("a.b"),
        sub_str.ltree_match("*.b"),
        sub_str.ltree_concat("b"),
        sub_str.ts_match("elephant"),
        sub_str.collate("C"),
        sub_ts.at_time_zone("UTC"),
        pg.json_object(a=sub_str, b=1),
        pg.json_object(**big_fields),
        pg.to_tsvector(sub_str),
        pg.to_tsvector(sub_str, config="english"),
        pg.ts_rank(pg.to_tsvector(sub_str), "elephant"),
        pg.ts_rank_cd(pg.to_tsvector(sub_str), "elephant"),
        pg.row_to_json(sub_str),
        pg.to_jsonb(sub_str),
        pg.extract(ExtractField.EPOCH, sub_ts),
        pg.tuple_(sub_int, DoorEvent.door_event_id),
    )
    for expr in wrapped:
        assert getattr(expr, "_subqueries", ()), f"dropped _subqueries: {expr!r}"
        assert expr._rust_for_search_path("tenant_s") is not expr._rust
    assert (
        getattr(pg.tuple_(DoorEvent.door_event_id, DoorEvent.scanned_at), "_subqueries", ()) == ()
    )

    # Dynamic Table subclass collected cleanly because DTO field caches use WeakKeyDictionary
    dyn_cls: type[pg.Table] = type(
        "EphemeralDtoCheck",
        (pg.Table,),
        {
            "__annotations__": {"ephemeral_dto_check_id": pg.Col[int], "label": pg.Col[str]},
            "ephemeral_dto_check_id": pg.pk(),
        },
        schema="dyn_dto_s",
    )
    ref = weakref.ref(dyn_cls)
    assert pg.Create(dyn_cls, label="ok").label == "ok"
    assert pg.Patch(dyn_cls, label="ok2").to_values() == {"label": "ok2"}
    assert pg.Create(dyn_cls, label="again").label == "again"
    assert pg.Patch(dyn_cls, label="again2").to_values() == {"label": "again2"}
    del dyn_cls
    gc.collect()
    assert ref() is None
