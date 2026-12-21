from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple, Self, assert_type

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

import pgdorm as pg
from pgdorm.query._internal import compile_pydantic_tuple_validator
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Booking,
    Charge,
    ChargeKind,
    Dormitory,
    FrontDeskNote,
    Guest,
    LoyaltyTier,
    Region,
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
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="SAV", name="Savanna")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="BAO",
                name="Baobab Hall",
                city="Maun",
                country="BW",
                timezone="Africa/Gaborone",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )
    alice, bob = await dorm_db.all(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="alice.tup@savanna.org",
                    first_name="Alice",
                    last_name="Savanna",
                    loyalty_tier_type_id=LoyaltyTier.MATRIARCH,
                ),
                Guest(
                    email="bob.tup@savanna.org",
                    first_name="Bob",
                    last_name="Savanna",
                    loyalty_tier_type_id=LoyaltyTier.CALF,
                ),
            ],
        ).returning(Guest)
    )
    stay_paid, stay_unpaid = await dorm_db.all(
        pg.insert_many(
            Booking,
            [
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=alice.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 1), upper=date(2026, 7, 4)),
                    reference_code="TUP-1",
                ),
                Booking(
                    dormitory_id=dorm.dormitory_id,
                    primary_guest_id=bob.guest_id,
                    stay=pg.Range(lower=date(2026, 7, 5), upper=date(2026, 7, 7)),
                    reference_code="TUP-2",
                ),
            ],
        ).returning(Booking)
    )
    charge = await dorm_db.one(
        pg.insert(Charge)
        .values(
            Charge(
                booking_id=stay_paid.booking_id,
                charge_kind_type_id=ChargeKind.NIGHTLY_RATE,
                description="Peanuts",
                quantity=2,
                unit_price=Decimal("12.50"),
            )
        )
        .returning(Charge)
    )

    # 1. Flat .into(PydanticModel) uses compiled tuple SchemaValidator (zero dict / model_validate).
    flat_q = pg.select(Guest).order_by(Guest.guest_id.asc()).into(_GuestTupleBM)
    flat_rows = await dorm_db.all(flat_q)
    assert flat_rows == [
        _GuestTupleBM(guest_id=alice.guest_id, first_name="Alice"),
        _GuestTupleBM(guest_id=bob.guest_id, first_name="Bob"),
    ]
    # Second execution hits the cached (model_cls, field_order) SchemaValidator.
    hits_before = compile_pydantic_tuple_validator.cache_info().hits
    assert await dorm_db.all(flat_q) == flat_rows
    assert compile_pydantic_tuple_validator.cache_info().hits > hits_before

    # 2. Nested .into(PydanticModel) uses compiled tuple SchemaValidator at every level (0 dicts).
    nested_q = (
        pg.select(Booking)
        .join(Guest)
        .join(Dormitory)
        .join(Charge, kind=pg.enums.JoinKind.LEFT)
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
        await dorm_db.all(pg.select(Guest).order_by(Guest.guest_id.asc()).into(_AfterCheckedBM))

    # 4. Models with before validators, aliases, extra="allow", and default subsets work cleanly.
    before_rows = await dorm_db.all(
        pg.select(Guest).order_by(Guest.guest_id.asc()).into(_BeforeFallbackBM)
    )
    assert [r.first_name for r in before_rows] == ["ALICE", "BOB"]

    alias_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_AliasFallbackBM)
    )
    assert [(r.gid, r.label) for r in alias_rows] == [
        (alice.guest_id, "Alice"),
        (bob.guest_id, "Bob"),
    ]

    extra_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_ExtraAllowFallbackBM)
    )
    assert extra_rows[0].model_extra == {"first_name": "Alice"}

    subset_rows = await dorm_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, Guest.first_name)
        .order_by(Guest.guest_id.asc())
        .into(_DefaultSubsetFallbackBM)
    )
    assert [r.tag for r in subset_rows] == ["default-tag", "default-tag"]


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
        pg.insert(Guest)
        .values(Guest(email="ret1@dorm.pt", first_name="Kofi", last_name="Herd"))
        .returning(Guest)
        .into(_GuestStrictBM)
    )
    assert_type(g1, _GuestStrictBM)
    assert g1.full_name == "Kofi Herd"

    g2_wrap = await dorm_db.one(
        pg.insert(Guest)
        .values(Guest(email="ret2@dorm.pt", first_name="Amina", last_name="Herd"))
        .returning(Guest)
        .into(_GuestWrapBM)
    )
    assert_type(g2_wrap, _GuestWrapBM)
    assert isinstance(g2_wrap.guest, Guest)
    assert g2_wrap.guest.email == "ret2@dorm.pt"

    # UPDATE ... RETURNING Table -> .into(dataclass), plus 0-row one_or_none() / all()
    upd = await dorm_db.one(
        pg.update(Guest)
        .set(first_name="Kofi II")
        .where(Guest.guest_id == g1.guest_id)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert_type(upd, _GuestReceiptDC)
    assert upd == _GuestReceiptDC(guest_id=g1.guest_id, first_name="Kofi II")

    miss_upd = (
        pg.update(Guest)
        .set(first_name="Ghost")
        .where(Guest.guest_id == -999)
        .returning(Guest)
        .into(_GuestReceiptDC)
    )
    assert await dorm_db.one_or_none(miss_upd) is None
    assert await dorm_db.all(miss_upd) == []

    # MERGE ... RETURNING Table -> .into(BaseModel) & explicit RETURNING -> .into(NamedTuple)
    merged = await dorm_db.all(
        pg.merge(Guest)
        .using_rows(
            [
                Guest(email="ret1@dorm.pt", first_name="Kofi III", last_name="Herd"),
                Guest(email="ret3@dorm.pt", first_name="Zuri", last_name="Herd"),
            ]
        )
        .on(Guest.email)
        .when_matched_update(first_name=Guest.first_name)
        .when_not_matched_insert(by_name=True)
        .returning(pg.merge_action(), Guest.guest_id, Guest.first_name)
        .into(_MergeOutNT)
    )
    assert sorted((m.merge_action, m.first_name) for m in merged) == [
        ("INSERT", "Zuri"),
        ("UPDATE", "Kofi III"),
    ]

    merged_tbl = await dorm_db.all(
        pg.merge(Guest)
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
    assert sorted(m.full_name for m in merged_tbl) == ["Amina II Herd", "Boma Herd"]

    # DELETE ... RETURNING Table -> .into(BaseModel) (matching row & 0-row)
    deleted = await dorm_db.one(
        pg.delete(Guest).where(Guest.guest_id == g1.guest_id).returning(Guest).into(_GuestStrictBM)
    )
    assert deleted.guest_id == g1.guest_id
    assert (
        await dorm_db.one_or_none(
            pg.delete(Guest)
            .where(Guest.guest_id == g1.guest_id)
            .returning(Guest)
            .into(_GuestStrictBM)
        )
        is None
    )

    # Optimistic-lock table (FrontDeskNote) Returning.into narrows away xmin cleanly.
    reg = await dorm_db.one(
        pg.insert(Region).values(Region(code="OLK", name="Lock")).returning(Region)
    )
    dorm = await dorm_db.one(
        pg.insert(Dormitory)
        .values(
            Dormitory(
                region_id=reg.region_id,
                code="OLK-1",
                name="Lock Dorm",
                city="Porto",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        .returning(Dormitory)
    )

    class _NoteOut(BaseModel):
        model_config = ConfigDict(extra="forbid")

        front_desk_note_id: int
        message: str

    note = await dorm_db.one(
        pg.insert(FrontDeskNote)
        .values(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="All clear"))
        .returning(FrontDeskNote)
        .into(_NoteOut)
    )
    assert note.message == "All clear"
