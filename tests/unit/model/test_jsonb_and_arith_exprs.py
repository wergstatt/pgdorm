import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any, TypedDict

import pytest
from pydantic import MISSING, BaseModel, RootModel, TypeAdapter, ValidationError

import pgdorm as pgd
from pgdorm._compat import frozendict
from pgdorm.model import (
    JsonValue,
    jsonb,
    resolve_jsonb_type,
)
from tests.test_support.dorm import (
    BankTransfer,
    Booking,
    Charge,
    DoorEvent,
    Guest,
    Region,
    Room,
    Species,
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

    from pgdorm.query._internal import CompiledDdl

    ddls = [d.sql for d in CompiledDdl.create_table_from_ir(MemberProfile._to_ir_spec())]
    assert any("prefs JSONB NOT NULL" in s for s in ddls)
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
        prefs={"theme": "solarized", "alerts": False},
        payload={"kind": "view", "seconds": 42},
    )
    assert coerced.prefs == ProfilePrefs(theme="solarized", alerts=False)
    assert coerced.payload == ViewPayload(seconds=42)

    with pytest.raises(ValidationError):
        MemberProfile(prefs=None, payload=ClickPayload(target="x"))
    with pytest.raises(ValidationError):
        MemberProfile(
            prefs=ProfilePrefs(),
            payload={"kind": "unknown"},
        )

    dec: Any = MemberProfile.prefs.type_decorator
    assert dec is not None
    bound = MemberProfile.prefs._bind_value(row.prefs)
    assert isinstance(bound, bytes)
    assert json.loads(bound) == {"theme": "dark", "alerts": True, "tags": ["vip"]}

    # Typed pg.jsonb() literals inside DDL Check / partial Index emit ::jsonb, never ::bytea
    ck_sql = pgd.Check(
        MemberProfile.prefs != ProfilePrefs(theme="banned"), name="ck_prefs_not_banned"
    ).expr_sql
    assert "::jsonb" in ck_sql
    assert "::bytea" not in ck_sql
    ix_sql = pgd.Index(
        MemberProfile.member_profile_id,
        name="ix_member_profile_dark",
        where=(MemberProfile.prefs == ProfilePrefs(theme="dark")),
    ).where_sql
    assert ix_sql is not None
    assert "::jsonb" in ix_sql
    assert "::bytea" not in ix_sql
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


def test_typed_jsonb_rejects_untyped_bags_and_supports_typeddict_and_frozendict() -> None:
    class BadRoot(RootModel[dict[str, str]]):
        pass

    class _PlainClass:
        pass

    bad_types: tuple[Any, ...] = (
        dict,
        dict[str, Any],
        Mapping,
        Mapping[str, int],
        frozendict,
        frozendict[str, int],
        JsonValue,
        list,
        list[int],
        list[ProfilePrefs],
        tuple[int, str],
        set[str],
        object,
        Any,
        str,
        int,
        type(None),
        BaseModel,
        BadRoot,
        _PlainClass,
        ProfilePrefs | dict[str, str],
        ProfilePrefs | str,
        Annotated[dict[str, str], "meta"],
    )
    for bad_ty in bad_types:
        with pytest.raises(pgd.errors.SchemaLintError, match="Untyped JSONB bags"):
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

    class _FeatureFlags(TypedDict):
        theme: str
        counts: frozendict[str, int]

    res = resolve_jsonb_type(pgd.Col[_FeatureFlags], col_origin=pgd.Col)
    assert res.pg_type == "jsonb"
    assert res.nullable is False
    ad: Any = res.type_decorator
    bound = ad.process_bind_param({"theme": "dark", "counts": frozendict({"a": 1})})
    assert isinstance(bound, bytes)
    assert json.loads(bound) == {"theme": "dark", "counts": {"a": 1}}
    decoded = ad.process_result_value('{"theme":"dark","counts":{"a":1}}')
    assert decoded == {"theme": "dark", "counts": frozendict({"a": 1})}
    assert isinstance(decoded["counts"], frozendict)

    # TypedDict | dataclass optional union also resolves via Pydantic TypeAdapter
    res_union = resolve_jsonb_type(pgd.Col[_FeatureFlags | AuditTag | None], col_origin=pgd.Col)
    assert res_union.nullable is True
    union_ad: Any = res_union.type_decorator
    assert union_ad.process_result_value({"source": "web", "score": 2}) == AuditTag(
        source="web", score=2
    )
    with pytest.raises(ValidationError):
        ad.validate_value({"theme": "dark", "counts": "not-a-mapping"})


def test_patch_create_pydantic_missing_and_fast_table_serializer() -> None:
    class _PatchInput(BaseModel):
        first_name: str | MISSING = MISSING
        phone: str | MISSING | None = MISSING

    req = _PatchInput(first_name="Ada")
    assert req.phone is MISSING

    p_ctor = pgd.Patch(Guest, first_name=req.first_name, phone=req.phone)
    assert p_ctor.dirty_fields() == ("first_name",)
    assert p_ctor.get(Guest.first_name) == "Ada"
    assert p_ctor.get(Guest.phone) is pgd.UNSET

    p_fluent = pgd.Patch(Guest).set(Guest.first_name, "Ada").set(Guest.phone, req.phone)
    assert p_fluent == p_ctor

    c_dto = pgd.Create(
        Guest, email="ada@dorm.pt", first_name="Ada", last_name="Tusk", phone=MISSING
    )
    assert "phone" not in c_dto.to_dict()
    assert c_dto.to_model(phone=MISSING).phone is None

    # TypeAdapter(Patch[Guest]) accepts MISSING, omits it from JSON schema, and forbids extra keys
    patch_ta = TypeAdapter(pgd.Patch[Guest])
    validated = patch_ta.validate_python({"first_name": "Ada", "phone": MISSING})
    assert validated == p_ctor
    schema_props = patch_ta.json_schema()["properties"]
    assert schema_props["first_name"] == {"title": "First Name", "type": "string"}
    with pytest.raises(ValidationError):
        patch_ta.validate_python({"first_name": "Ada", "bogus": MISSING})
    with pytest.raises(ValidationError):
        patch_ta.validate_python("not-a-dict")

    # Non-nullable field set to None/null reports a single clean error (no internal MISSING noise)
    for bad_call in (
        lambda: patch_ta.validate_python({"first_name": None}),
        lambda: patch_ta.validate_json('{"first_name": null}'),
    ):
        with pytest.raises(ValidationError) as exc_info:
            bad_call()
        errs = exc_info.value.errors()
        assert len(errs) == 1
        assert errs[0]["loc"] == ("first_name",)
        assert "MISSING" not in str(exc_info.value)

    # Create[Guest] also strips optional MISSING and emits single clean errors on invalid fields
    create_ta = TypeAdapter(pgd.Create[Guest])
    c_val = create_ta.validate_python(
        {"email": "ada@dorm.pt", "first_name": "Ada", "last_name": "Tusk", "phone": MISSING}
    )
    assert c_val == c_dto
    assert (
        create_ta.validate_json(
            '{"email": "ada@dorm.pt", "first_name": "Ada", "last_name": "Tusk"}'
        )
        == c_dto
    )
    assert patch_ta.validate_json('{"first_name": "Ada"}') == p_ctor
    with pytest.raises(ValidationError) as c_exc:
        create_ta.validate_json('{"email": "a@b.pt", "first_name": null, "last_name": "Tusk"}')
    assert len(c_exc.value.errors()) == 1
    assert "MISSING" not in str(c_exc.value)

    # Already-constructed Create[T] / Patch[T] instances short-circuit in Python mode
    assert patch_ta.validate_python(p_ctor) is p_ctor
    assert create_ta.validate_python(c_dto) is c_dto

    class _UpdateReq(BaseModel):
        body: pgd.Patch[Guest]

    class _CreateReq(BaseModel):
        body: pgd.Create[Guest]

    upd_req = _UpdateReq(body=p_ctor)
    assert upd_req.body is p_ctor
    assert upd_req.model_dump() == {"body": {"first_name": "Ada"}}
    assert _UpdateReq.model_validate_json('{"body": {"first_name": "Ada"}}').body == p_ctor

    cre_req = _CreateReq(body=c_dto)
    assert cre_req.body is c_dto
    assert cre_req.model_dump() == {
        "body": {"email": "ada@dorm.pt", "first_name": "Ada", "last_name": "Tusk"}
    }

    # Mismatched target or wrong DTO kind fails Pydantic validation cleanly
    room_patch = pgd.Patch(Room, number="101")
    with pytest.raises(ValidationError, match=r"Expected Patch\[Guest\], got Patch\[Room\]"):
        patch_ta.validate_python(room_patch)
    with pytest.raises(ValidationError, match=r"Expected Patch\[Guest\], got Patch\[Room\]"):
        _UpdateReq(body=room_patch)

    region_create = pgd.Create(Region, code="EU", name="Europe")
    with pytest.raises(ValidationError, match=r"Expected Create\[Guest\], got Create\[Region\]"):
        create_ta.validate_python(region_create)
    with pytest.raises(ValidationError, match=r"Expected Create\[Guest\], got Create\[Region\]"):
        _CreateReq(body=region_create)

    with pytest.raises(ValidationError):
        patch_ta.validate_python(c_dto)

    # Fast pre-bound slot serializer covers both full-loaded (omitted_mask==0) and partial Tables
    reg_full = Region(region_id=1, code="EU", name="Europe", parent_region_id=None)
    assert reg_full._pg_omitted_mask == 0
    reg_ta = TypeAdapter(Region)
    assert reg_ta.dump_python(reg_full) == {
        "region_id": 1,
        "code": "EU",
        "name": "Europe",
        "parent_region_id": None,
    }

    reg_partial = Region(code="AF", name="Africa")
    assert reg_partial._pg_omitted_mask != 0
    assert reg_ta.dump_python(reg_partial) == {
        "region_id": None,
        "code": "AF",
        "name": "Africa",
        "parent_region_id": None,
    }

    # Transformed serializer covers full-loaded (omitted_mask==0) and partial secret/Range tables
    bt_full = BankTransfer(
        payment_id=1,
        booking_id=2,
        amount=Decimal("10.00"),
        paid_at=datetime(2026, 5, 1, tzinfo=UTC),
        iban="DE89",
    )
    assert bt_full._pg_omitted_mask == 0
    bt_ta = TypeAdapter(BankTransfer)
    assert bt_ta.dump_python(bt_full)["iban"] == "<redacted>"
    bt_partial = BankTransfer(booking_id=2, amount=Decimal("10.00"), iban=None)
    assert bt_ta.dump_python(bt_partial)["iban"] is None

    bk = Booking(
        booking_id=1,
        dormitory_id=1,
        primary_guest_id=1,
        stay=pgd.types.Range(date(2026, 6, 1), date(2026, 6, 3)),
        reference_code="BK-1",
    )
    assert TypeAdapter(Booking).dump_python(bk)["stay"]["lower"] == date(2026, 6, 1)
    assert "amenities" in TypeAdapter(Room).json_schema()["properties"]
    assert Species.SAVANNA.value == 1

    # Pydantic array columns enforce element types; default_sql & STI discriminators are optional
    room_ta = TypeAdapter(Room)
    with pytest.raises(ValidationError):
        room_ta.validate_python(
            {
                "dormitory_id": 1,
                "number": "101",
                "floor": 1,
                "max_weight_kg": 100.0,
                "amenities": [123, {"bad": True}],
            }
        )
    bt_minimal = bt_ta.validate_python({"booking_id": 2, "amount": "15.50", "iban": "DE89"})
    assert isinstance(bt_minimal, BankTransfer)
    assert bt_minimal.payment_method_type_id == BankTransfer.__pg_meta__.variant
    bt_create_ta = TypeAdapter(pgd.Create[BankTransfer])
    bt_created = bt_create_ta.validate_python({"booking_id": 2, "amount": "15.50", "iban": "DE89"})
    assert isinstance(bt_created, pgd.Create)
    assert bt_created.to_model().payment_method_type_id == BankTransfer.__pg_meta__.variant

    # PgInfinity on array/Range containers and non-str Table schema= raise TypeError
    from ipaddress import IPv4Address, IPv6Address

    assert (
        pgd.model.resolve_pg_type(IPv4Address | IPv6Address, col_origin=pgd.Col).pg_type == "inet"
    )
    with pytest.raises(TypeError, match="PgInfinity is only supported with date/datetime"):
        pgd.model.resolve_pg_type(list[date] | pgd.enums.PgInfinity, col_origin=pgd.Col)
    with pytest.raises(TypeError, match="PgInfinity is only supported with date/datetime"):
        pgd.model.resolve_pg_type(pgd.types.Range[date] | pgd.enums.PgInfinity, col_origin=pgd.Col)
    with pytest.raises(TypeError, match="`schema=` must be a str"):
        type(
            "BadSchemaType",
            (pgd.Table,),
            {
                "__annotations__": {"bad_schema_type_id": pgd.Col[int]},
                "bad_schema_type_id": pgd.pk(),
            },
            schema=123,
        )

    # Floor-division and arithmetic type inference preserve numeric(p,s) vs float8 distinction
    assert (Charge.unit_price // 2)._pg_type == "numeric"
    assert (Decimal(10) // DoorEvent.door_event_id)._pg_type == "numeric"
    assert (Charge.unit_price + 1)._pg_type == "numeric"
    assert (2 % Charge.unit_price)._pg_type == "numeric"
    assert (DoorEvent.weight_kg // 2)._pg_type == "float8"
