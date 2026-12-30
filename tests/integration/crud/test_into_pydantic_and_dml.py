from dataclasses import dataclass
from decimal import Decimal
from typing import Any, NamedTuple, Self, assert_type

import pytest
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pydantic.alias_generators import to_camel

import pgdorm as pgd
from pgdorm.query._internal import compile_pydantic_list_validator
from pgdorm.testing import TestDB, assert_matches, create, make_factory, unordered
from tests.test_support.dorm import (
    Booking,
    Charge,
    Dormitory,
    FrontDeskNote,
    Guest,
)


class _NoDictGuardMixin:
    """Proves Rust hydration took the compiled tuple path, never `model_validate(dict)`."""

    @classmethod
    def model_validate(cls, obj: Any, **kwargs: Any) -> Any:
        del obj, kwargs
        raise AssertionError(
            f"{cls.__name__}.model_validate should not be called on tuple-eligible Pydantic model"
        )


class _GuestTupleBM(_NoDictGuardMixin, BaseModel):
    guest_id: int
    first_name: str


class _DormTupleBM(_NoDictGuardMixin, BaseModel):
    dormitory_id: int
    name: str


class _ChargeTupleBM(_NoDictGuardMixin, BaseModel):
    charge_id: int
    unit_price: Decimal


class _BookingTupleBM(_NoDictGuardMixin, BaseModel):
    booking_id: int
    guest: _GuestTupleBM
    dormitory: _DormTupleBM
    charge: _ChargeTupleBM | None


class _AfterCheckedBM(_NoDictGuardMixin, BaseModel):
    guest_id: int
    first_name: str

    @model_validator(mode="after")
    def _reject_bob(self) -> Self:
        if self.first_name == "Bob":
            raise ValueError("bob blocked by after validator")
        return self


class _BeforeFallbackBM(BaseModel):
    guest_id: int
    first_name: str

    @model_validator(mode="before")
    @classmethod
    def _upper_name(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("first_name"), str):
            return {**data, "first_name": data["first_name"].upper()}
        return data


class _AliasFallbackBM(BaseModel):
    gid: int = Field(alias="guest_id")
    label: str = Field(alias="first_name")


class _ExtraAllowFallbackBM(BaseModel):
    model_config = ConfigDict(extra="allow")
    guest_id: int


class _DefaultSubsetFallbackBM(BaseModel):
    guest_id: int
    first_name: str
    tag: str = "default-tag"


async def test_pydantic_tuple_hydration_flat_nested_and_fallbacks(dorm_db: TestDB) -> None:
    dorm = await create(dorm_db, Dormitory, name="Baobab Hall")
    alice, bob = await make_factory(Guest).create_many(
        dorm_db, [{"first_name": "Alice"}, {"first_name": "Bob"}]
    )
    stay_paid, stay_unpaid = await make_factory(Booking).create_many(
        dorm_db, [{"primary_guest": alice}, {"primary_guest": bob}], dormitory=dorm
    )
    charge = await create(dorm_db, Charge, booking=stay_paid, unit_price=Decimal("12.50"))

    # 1. Flat .into(PydanticModel) uses compiled tuple SchemaValidator (zero dict / model_validate).
    flat_q = pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestTupleBM)
    flat_rows = await dorm_db.all(flat_q)
    assert flat_rows == [
        _GuestTupleBM(guest_id=alice.guest_id, first_name="Alice"),
        _GuestTupleBM(guest_id=bob.guest_id, first_name="Bob"),
    ]
    # Second execution hits the cached batch TypeAdapter validator for the model class.
    hits_before = compile_pydantic_list_validator.cache_info().hits
    assert await dorm_db.all(flat_q) == flat_rows
    assert compile_pydantic_list_validator.cache_info().hits > hits_before

    # 2. Nested .into(PydanticModel) uses compiled tuple SchemaValidator at every level (0 dicts).
    nested_q = (
        pgd.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Charge, kind=pgd.enums.JoinKind.LEFT)
        .order_by(Booking.booking_id.asc())
        .into(_BookingTupleBM)
    )
    nested_rows = await dorm_db.all(nested_q)
    assert nested_rows == [
        _BookingTupleBM(
            booking_id=stay_paid.booking_id,
            guest=_GuestTupleBM(guest_id=alice.guest_id, first_name="Alice"),
            dormitory=_DormTupleBM(dormitory_id=dorm.dormitory_id, name="Baobab Hall"),
            charge=_ChargeTupleBM(charge_id=charge.charge_id, unit_price=Decimal("12.50")),
        ),
        _BookingTupleBM(
            booking_id=stay_unpaid.booking_id,
            guest=_GuestTupleBM(guest_id=bob.guest_id, first_name="Bob"),
            dormitory=_DormTupleBM(dormitory_id=dorm.dormitory_id, name="Baobab Hall"),
            charge=None,
        ),
    ]

    # 3. @model_validator(mode="after") still runs on the tuple path and raises ValidationError.
    with pytest.raises(ValidationError, match="bob blocked by after validator"):
        await dorm_db.all(pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_AfterCheckedBM))

    # 4. Models with before validators, aliases, extra="allow", and default subsets work cleanly.
    before_rows = await dorm_db.all(
        pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_BeforeFallbackBM)
    )
    assert [r.first_name for r in before_rows] == ["ALICE", "BOB"]

    alias_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_AliasFallbackBM)
    )
    assert [(r.gid, r.label) for r in alias_rows] == [
        (alice.guest_id, "Alice"),
        (bob.guest_id, "Bob"),
    ]

    extra_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_ExtraAllowFallbackBM)
    )
    assert extra_rows[0].model_extra == {"first_name": "Alice"}

    subset_rows = await dorm_db.all(
        pgd.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_DefaultSubsetFallbackBM)
    )
    assert [r.tag for r in subset_rows] == ["default-tag", "default-tag"]

    # 5. Pydantic 2.14 validation_alias, AliasChoices, and alias_generator (by_name=True) live!
    class _ValAliasChoicesBM(BaseModel):
        gid: int = Field(validation_alias="guest_id")
        label: str = Field(validation_alias=AliasChoices("display_name", "first_name"))

    class _CamelGuestBM(BaseModel):
        model_config = ConfigDict(alias_generator=to_camel)
        guest_id: int
        first_name: str

    va_rows = await dorm_db.all(
        pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_ValAliasChoicesBM)
    )
    assert [(r.gid, r.label) for r in va_rows] == [
        (alice.guest_id, "Alice"),
        (bob.guest_id, "Bob"),
    ]
    camel_rows = await dorm_db.all(
        pgd.select(Guest).order_by(Guest.guest_id.asc()).into(_CamelGuestBM)
    )
    assert [(r.guest_id, r.first_name) for r in camel_rows] == [
        (alice.guest_id, "Alice"),
        (bob.guest_id, "Bob"),
    ]
    assert camel_rows[0].model_dump(by_alias=True) == {
        "guestId": alice.guest_id,
        "firstName": "Alice",
    }


async def test_returning_into_across_all_dml_live(dorm_db: TestDB) -> None:
    class _GuestStrictBM(BaseModel):
        model_config = ConfigDict(extra="forbid")

        guest_id: int
        email: str
        full_name: str

    @dataclass(frozen=True, slots=True)
    class _GuestReceiptDC:
        guest_id: int
        first_name: str

    class _GuestWrapBM(BaseModel):
        guest: Guest

    class _MergeOutNT(NamedTuple):
        merge_action: str
        guest_id: int
        first_name: str

    # INSERT ... RETURNING Table -> .into(BaseModel(extra="forbid")) & .into(TableWrapper)
    g1 = await dorm_db.one(
        pgd.insert(Guest)
        .values(Guest(email="ret1@dorm.pt", first_name="Kofi", last_name="Herd"))
        .returning(Guest)
        .into(_GuestStrictBM)
    )
    assert_type(g1, _GuestStrictBM)
    assert g1.full_name == "Kofi Herd"

    g2_wrap = await dorm_db.one(
        pgd.insert(Guest)
        .values(Guest(email="ret2@dorm.pt", first_name="Amina", last_name="Herd"))
        .returning(Guest)
        .into(_GuestWrapBM)
    )
    assert_type(g2_wrap, _GuestWrapBM)
    assert isinstance(g2_wrap.guest, Guest)
    assert g2_wrap.guest.email == "ret2@dorm.pt"

    # UPDATE ... RETURNING Table -> .into(dataclass), plus 0-row one_or_none() / all()
    upd = await dorm_db.one(
        pgd.update(Guest)
        .set(first_name="Kofi II")
        .where(Guest.guest_id == g1.guest_id)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert_type(upd, _GuestReceiptDC)
    assert upd == _GuestReceiptDC(guest_id=g1.guest_id, first_name="Kofi II")

    miss_upd = (
        pgd.update(Guest)
        .set(first_name="Ghost")
        .where(Guest.guest_id == -999)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert await dorm_db.one_or_none(miss_upd) is None
    assert await dorm_db.all(miss_upd) == []

    # MERGE ... RETURNING Table -> .into(BaseModel) & explicit RETURNING -> .into(NamedTuple)
    merged = await dorm_db.all(
        pgd.merge(Guest)
        .using_rows(
            [
                Guest(email="ret1@dorm.pt", first_name="Kofi III", last_name="Herd"),
                Guest(email="ret3@dorm.pt", first_name="Zuri", last_name="Herd"),
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .when_not_matched_insert(by_name=True)
        .returning(pgd.fn.merge_action(), Guest.guest_id, Guest.first_name)
        .into(_MergeOutNT)
    )
    assert_matches(
        merged,
        unordered(
            [
                {"merge_action": "INSERT", "first_name": "Zuri"},
                {"merge_action": "UPDATE", "first_name": "Kofi III"},
            ]
        ),
    )

    merged_tbl = await dorm_db.all(
        pgd.merge(Guest)
        .using_rows(
            [
                Guest(email="ret2@dorm.pt", first_name="Amina II", last_name="Herd"),
                Guest(email="ret4@dorm.pt", first_name="Boma", last_name="Herd"),
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .when_not_matched_insert(by_name=True)
        .returning(Guest)
        .into(_GuestStrictBM)
    )
    assert_matches(
        merged_tbl,
        unordered([{"full_name": "Amina II Herd"}, {"full_name": "Boma Herd"}]),
    )

    # DELETE ... RETURNING Table -> .into(BaseModel) (matching row & 0-row)
    deleted = await dorm_db.one(
        pgd.delete(Guest).where(Guest.guest_id == g1.guest_id).returning(Guest).into(_GuestStrictBM)
    )
    assert deleted.guest_id == g1.guest_id
    assert (
        await dorm_db.one_or_none(
            pgd.delete(Guest)
            .where(Guest.guest_id == g1.guest_id)
            .returning(Guest)
            .into(_GuestStrictBM)
        )
        is None
    )

    # Optimistic-lock table (FrontDeskNote) Returning.into narrows away xmin cleanly.
    dorm = await create(dorm_db, Dormitory, code="OLK-1")

    class _NoteOut(BaseModel):
        model_config = ConfigDict(extra="forbid")

        front_desk_note_id: int
        message: str

    note = await dorm_db.one(
        pgd.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="All clear"))
        .returning(FrontDeskNote)
        .into(_NoteOut)
    )
    assert note.message == "All clear"


async def test_client_json_mode_range_point_and_box_live(dorm_db: TestDB) -> None:
    import json
    from datetime import date

    from pgdorm.enums import JsonMode
    from pgdorm.model import Box, Point

    rng_q = pgd.select_expr(
        pgd.lit(
            pgd.types.Range(lower=date(2026, 1, 1), upper=date(2026, 1, 5)), pg_type="daterange"
        ).alias("stay"),
        pgd.lit(pgd.types.Range(empty=True), pg_type="int4range").alias("empty_rng"),
        pgd.lit(Point(1.5, 2.5), pg_type="point").alias("pt"),
        pgd.lit(Box(Point(3.0, 4.0), Point(1.0, 2.0)), pg_type="box").alias("area"),
    )
    server_obj = json.loads(await dorm_db.json_one(rng_q, mode=JsonMode.SERVER))
    client_obj = json.loads(await dorm_db.json_one(rng_q, mode=JsonMode.CLIENT))
    assert (
        client_obj["stay"]
        == server_obj["stay"]
        == {
            "lower": "2026-01-01",
            "upper": "2026-01-05",
            "lower_inc": True,
            "upper_inc": False,
            "empty": False,
        }
    )
    assert (
        client_obj["empty_rng"]
        == server_obj["empty_rng"]
        == {
            "lower": None,
            "upper": None,
            "lower_inc": False,
            "upper_inc": False,
            "empty": True,
        }
    )
    assert client_obj["pt"] == server_obj["pt"] == "(1.5,2.5)"
    assert client_obj["area"] == "((3.0,4.0),(1.0,2.0))"
