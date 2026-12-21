from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.query import StageOptions
from pgdorm.query._internal import compile_stage_batch
from tests.test_support.dorm import (
    CardPayment,
    Guest,
    Room,
    Species,
    StageGuestFeed,
)


class BnOptionalOnly(pg.Table, schema="public"):
    bn_optional_only_id: Col[int] = pg.pk()
    label: Col[str | None] = pg.col()


@dataclass(frozen=True, kw_only=True, slots=True)
class GuestDto:
    email: str
    first_name: str
    last_name: str
    peanut_points: int = 1


@dataclass(frozen=True, kw_only=True, slots=True)
class StageGuestDto:
    email: str
    first_name: str
    last_name: str
    species_type_id: Species = Species.SAVANNA


@dataclass(frozen=True, kw_only=True, slots=True)
class ExtraGuestDto:
    email: str
    first_name: str
    last_name: str
    species_type_id: Species = Species.SAVANNA
    scratch: str


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyOnlyDto:
    email: str


class DuckBaseModel:
    model_fields: ClassVar[dict[str, object]] = {
        "email": object(),
        "first_name": object(),
        "last_name": object(),
    }

    def __init__(self, *, email: str, first_name: str, last_name: str) -> None:
        self.email = email
        self.first_name = first_name
        self.last_name = last_name


def test_insert_many_by_name_all_sources_fast_path_and_stage() -> None:
    # 1. @dataclass batch uses UNNEST on scalar tables & handles default_factory/TypeDecorator
    stage_q = pg.compile(
        pg.insert_many(
            StageGuestFeed,
            [
                StageGuestDto(email="a1@herd.org", first_name="Alpha", last_name="Herd"),
                StageGuestDto(email="b1@herd.org", first_name="Beta", last_name="Herd"),
            ],
            by_name=True,
        )
    )
    assert "FROM unnest(" in stage_q.sql
    dc_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                GuestDto(
                    email=" A1@HERD.ORG ", first_name="Alpha", last_name="Herd", peanut_points=2
                ),
                GuestDto(email="b1@herd.org", first_name="Beta", last_name="Herd", peanut_points=3),
            ],
            by_name=True,
        )
    )
    assert "INSERT INTO desk.guest (" in dc_q.sql

    # 2. Duck-typed BaseModel batch
    bm_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                DuckBaseModel(email="a@herd.org", first_name="One", last_name="Herd"),
                DuckBaseModel(email="b@herd.org", first_name="Two", last_name="Herd"),
            ],
            by_name=True,
        )
    )
    assert "INSERT INTO desk.guest (" in bm_q.sql

    # 3. Mapping batch: homogeneous + heterogeneous sparse keys (factory/default/sql/nullable)
    hom_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                {"email": "a@herd.org", "first_name": "One", "last_name": "Herd"},
                {"email": "b@herd.org", "first_name": "Two", "last_name": "Herd"},
            ],
            by_name=True,
        )
    )
    assert hom_q.shape_hash == bm_q.shape_hash

    now = datetime(2026, 6, 1, tzinfo=UTC)
    sparse_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                {"email": "a@herd.org", "first_name": "One", "last_name": "Herd"},
                {
                    "email": "b@herd.org",
                    "first_name": "Two",
                    "last_name": "Herd",
                    "peanut_points": 9,
                    "phone": "+351",
                    "created_at": now,
                },
            ],
            by_name=True,
        )
    )
    assert "CASE WHEN" in sparse_q.sql

    from tests.test_support.dorm import RoomCategory

    sparse_room_q = pg.compile(
        pg.insert_many(
            Room,
            [
                {
                    "dormitory_id": 1,
                    "number": "101",
                    "floor": 1,
                    "room_category_type_id": RoomCategory.BUNK,
                    "max_guests": 2,
                },
                {
                    "dormitory_id": 1,
                    "number": "102",
                    "floor": 1,
                    "room_category_type_id": RoomCategory.BUNK,
                    "max_guests": 2,
                    "amenities": ["mud"],
                },
            ],
            by_name=True,
        )
    )
    assert "VALUES" in sparse_room_q.sql
    sparse_opt_q = pg.compile(pg.insert_many(BnOptionalOnly, [{}, {"label": "x"}], by_name=True))
    assert "label" in sparse_opt_q.sql

    # 4. Create batch (same-table & cross-table)
    cr_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                pg.Create(Guest, email="a@herd.org", first_name="One", last_name="Herd"),
                pg.Create(
                    Guest, email="b@herd.org", first_name="Two", last_name="Herd", peanut_points=5
                ),
            ],
            by_name=True,
        )
    )
    assert "peanut_points" in cr_q.sql

    cr_cross_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                pg.Create(
                    StageGuestFeed,
                    email="a@herd.org",
                    first_name="One",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                    country="PT",
                )
            ],
            by_name=True,
            exclude=("country",),
        )
    )
    assert "INSERT INTO desk.guest (" in cr_cross_q.sql

    # 5. Table batch (same-table + cross-table + mixed omitted)
    g_b = Guest(
        guest_id=5,
        email="b@herd.org",
        first_name="Two",
        last_name="Herd",
        phone="+351",
    )
    g_b.created_at = now
    tbl_q = pg.compile(
        pg.insert_many(
            Guest,
            [
                Guest(email="a@herd.org", first_name="One", last_name="Herd", phone=None),
                g_b,
            ],
            by_name=True,
        )
    )
    assert "guest_id" not in tbl_q.sql

    class BnDated(pg.Table, schema="public"):
        bn_dated_id: Col[int] = pg.pk()
        sku: Col[str] = pg.col()
        ts: Col[datetime] = pg.col(default=pg.now())

    class BnDatedStage(pg.Table, temp=pg.enums.OnCommit.DROP):
        sku: Col[str] = pg.col()
        ts: Col[datetime] = pg.col(default=pg.now())

    mixed_tbl_q = pg.compile(
        pg.insert_many(
            BnDated,
            [BnDatedStage(sku="A"), BnDatedStage(sku="B", ts=now)],
            by_name=True,
        )
    )
    assert "ts" in mixed_tbl_q.sql

    # 6. STI variant batch auto-injects fixed variant
    @dataclass(frozen=True, kw_only=True, slots=True)
    class StiDto:
        booking_id: int
        amount: Decimal
        card_last4: str

    sti_q = pg.compile(
        pg.insert_many(
            CardPayment,
            [StiDto(booking_id=1, amount=Decimal("5.00"), card_last4="4242")],
            by_name=True,
        )
    )
    assert "payment_method_type_id" in sti_q.sql

    # 7. Empty insert_many(..., by_name=True) builds cleanly; compile raises ValueError
    empty_stmt = pg.insert_many(Guest, [], by_name=True)
    with pytest.raises(ValueError, match="at least 1 row"):
        pg.compile(empty_stmt)

    # 8. compile_stage_batch(..., StageOptions(by_name=True, exclude=...)) & empty stage
    batch = compile_stage_batch(
        StageGuestFeed,
        [ExtraGuestDto(email="s1@herd.org", first_name="One", last_name="Herd", scratch="drop")],
        StageOptions(
            by_name=True,
            exclude=("scratch",),
            index_on=(StageGuestFeed.email,),
            analyze=True,
        ),
    )
    assert len(batch) == 4
    assert "FROM unnest(" in batch[1].sql

    empty_batch = compile_stage_batch(StageGuestFeed, [], StageOptions(by_name=True, analyze=False))
    assert len(empty_batch) == 1

    # 9. Normal InsertMany with TypeDecorator fast/slow paths
    typed_many = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="  X@HERD.ORG ", first_name="Ex", last_name="Herd", phone=None)]
        )
    )
    assert "INSERT INTO desk.guest (" in typed_many.sql


def test_insert_and_conflict_by_name_error_guards() -> None:
    dto = GuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd")
    wrong_dto: Any = dto
    wrong_create: Any = pg.Create(
        StageGuestFeed,
        email="a@herd.org",
        first_name="Alpha",
        last_name="Herd",
        species_type_id=Species.SAVANNA,
    )
    bad_exclude: Any = "peanut_points"

    # Insert.values guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.insert(Guest).values(
            Guest(email="a@herd.org", first_name="Alpha", last_name="Herd"),
            exclude=("peanut_points",),
        )
    # Keyword overrides work with by_name=False without mutating the source row
    base_guest = Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
    c_typed_ovr = pg.compile(pg.insert(Guest).values(base_guest, peanut_points=2, phone=pg.UNSET))
    assert "peanut_points" in c_typed_ovr.sql
    assert base_guest.peanut_points == 0
    c_unset_only = pg.compile(pg.insert(Guest).values(base_guest, phone=pg.UNSET))
    assert "email" in c_unset_only.sql
    c_create_ovr = pg.compile(
        pg.insert(Guest).values(
            pg.Create(Guest, email="a@herd.org", first_name="Alpha", last_name="Herd"),
            peanut_points=pg.lit(1) + pg.lit(2),
        )
    )
    assert "$9 + $10" in c_create_ovr.sql
    with pytest.raises(TypeError, match="pass by_name=True"):
        pg.insert(Guest).values(wrong_dto)
    with pytest.raises(TypeError, match=r"got Create\[StageGuestFeed\]"):
        pg.insert(Guest).values(wrong_create)
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert(Guest).values(dto, by_name=True, exclude=bad_exclude)
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.insert(Guest).values(dto, by_name=True, exclude=("bogus",))
    with pytest.raises(pg.QueryBuildError, match="Unknown override column"):
        pg.insert(Guest).values(dto, by_name=True, bogus=1)
    with pytest.raises(pg.QueryBuildError, match="generated column"):
        pg.insert(Guest).values(dto, by_name=True, full_name="bad")
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.insert(Guest).values(
            ExtraGuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd", scratch="x"),
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="does not match a writable column"):
        pg.insert(Guest).values(
            {"email": "a@herd.org", "first_name": "Alpha", "last_name": "Herd", "full_name": "x"},
            by_name=True,
        )

    class BnBadStage(pg.Table, temp=pg.enums.OnCommit.DROP):
        email: Col[int] = pg.col()
        first_name: Col[str] = pg.col()
        last_name: Col[str] = pg.col()

    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.insert(Guest).values(
            BnBadStage(email=123, first_name="Alpha", last_name="Herd"), by_name=True
        )
    with pytest.raises(pg.QueryBuildError, match="Incompatible column type"):
        pg.insert(Guest).values(
            pg.Create(BnBadStage, email=123, first_name="Alpha", last_name="Herd"),
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="missing required cols"):
        pg.insert(Guest).values(KeyOnlyDto(email="a@herd.org"), by_name=True)
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert(Guest).values(42, by_name=True)
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert(Guest).values(GuestDto, by_name=True)

    # insert_many guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.insert_many(Guest, [], exclude=("peanut_points",))  # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert_many(Guest, [], by_name=True, exclude=bad_exclude)
    with pytest.raises(TypeError, match="pass by_name=True"):
        pg.insert_many(Guest, [wrong_dto])
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous StageGuestFeed"):
        pg.insert_many(
            Guest,
            [
                StageGuestFeed(
                    email="a@herd.org",
                    first_name="One",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                ),
                Guest(email="b@herd.org", first_name="Two", last_name="Herd"),
            ],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match=r"expected Create\[Guest\]"):
        pg.insert_many(
            Guest,
            [
                pg.Create(Guest, email="a@herd.org", first_name="One", last_name="Herd"),
                pg.Create(
                    StageGuestFeed,
                    email="b@herd.org",
                    first_name="Two",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                ),
            ],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous Mapping"):
        pg.insert_many(
            Guest,
            [{"email": "a@herd.org", "first_name": "One", "last_name": "Herd"}, dto],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="expected homogeneous GuestDto"):
        pg.insert_many(
            Guest,
            [dto, DuckBaseModel(email="b@herd.org", first_name="Two", last_name="Herd")],
            by_name=True,
        )
    with pytest.raises(pg.QueryBuildError, match="unsupported source type"):
        pg.insert_many(Guest, [42], by_name=True)
    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.insert_many(BnOptionalOnly, [{"label": "x"}], by_name=True, exclude=("label",))
    with pytest.raises(pg.QueryBuildError, match="missing required column 'first_name'"):
        pg.compile(
            pg.insert_many(
                Guest,
                [
                    {"email": "a@herd.org", "first_name": "One", "last_name": "Herd"},
                    {"email": "b@herd.org", "last_name": "Herd"},
                ],
                by_name=True,
            )
        )

    # compile_stage_batch / StageOptions guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        StageOptions(exclude=("country",))
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        StageOptions(by_name=True, exclude=bad_exclude)
    with pytest.raises(TypeError, match="StageOptions instance"):
        compile_stage_batch(StageGuestFeed, [], "bad")  # ty: ignore[invalid-argument-type]

    # on_conflict_do_update guards
    with pytest.raises(pg.QueryBuildError, match="does not belong"):
        pg.insert(Guest).on_conflict_do_update(StageGuestFeed.email, first_name="x")
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        pg.insert(Guest).on_conflict_do_update(
            Guest.email, exclude=("peanut_points",), first_name="x"
        )
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, by_name=True, exclude=bad_exclude)
    with pytest.raises(pg.QueryBuildError, match="Unknown exclude column"):
        pg.insert(Guest).on_conflict_do_update(Guest.email, by_name=True, exclude=("bogus",))
    _ = Room
