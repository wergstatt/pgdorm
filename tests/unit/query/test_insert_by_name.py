from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import uuid4

import pytest

import pgdorm as pg
from pgdorm import Col
from pgdorm.query import compile_stage_batch
from tests.test_support.dorm import (
    CardPayment,
    CleaningTask,
    Guest,
    Room,
    Species,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import ExternalOrder, OrderAuditMeta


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


def test_insert_values_by_name_all_sources_and_overrides() -> None:
    # 1. @dataclass + nullable default=UNSET omitted + LowerEmail TypeDecorator bound
    c_dc = pg.compile(
        pg.insert(Guest).values(
            GuestDto(email="  A1@HERD.ORG ", first_name="Alpha", last_name="Herd"), by_name=True
        )
    )
    assert "INSERT INTO desk.guest (" in c_dc.sql
    assert "public_id" not in c_dc.sql
    assert "full_name" not in c_dc.sql
    c_opt = pg.compile(pg.insert(BnOptionalOnly).values({}, by_name=True))
    assert "DEFAULT VALUES" in c_opt.sql

    # 2. Duck-typed Pydantic v2 BaseModel + overrides (currval, param, UNSET)
    c_bm = pg.compile(
        pg.insert(Guest).values(
            DuckBaseModel(email="b1@herd.org", first_name="Beta", last_name="Herd"),
            by_name=True,
            peanut_points=pg.currval(Guest.guest_id),
            phone=pg.param("phone_p", str),
            pillow=pg.UNSET,
        )
    )
    assert "currval(pg_get_serial_sequence('desk.guest', 'guest_id'))" in c_bm.sql
    assert "phone" in c_bm.sql

    # 3. Mapping + exclude + override replacing source field
    c_map = pg.compile(
        pg.insert(Guest).values(
            {"email": "c1@herd.org", "first_name": "Old", "last_name": "Herd", "scratch": "drop"},
            by_name=True,
            exclude=("scratch",),
            first_name="Gamma",
        )
    )
    assert "INSERT INTO desk.guest (" in c_map.sql
    assert "scratch" not in c_map.sql

    # 4. Create (same-table and cross-table)
    c_create_same = pg.compile(
        pg.insert(Guest).values(
            pg.Create(Guest, email="d1@herd.org", first_name="Delta", last_name="Herd"),
            by_name=True,
        )
    )
    assert "email, first_name, last_name" in c_create_same.sql

    c_create_cross = pg.compile(
        pg.insert(Guest).values(
            pg.Create(
                StageGuestFeed,
                email="e1@herd.org",
                first_name="Eps",
                last_name="Herd",
                species_type_id=Species.SAVANNA,
                country="PT",
            ),
            by_name=True,
            exclude=(StageGuestFeed.country,),
        )
    )
    assert "INSERT INTO desk.guest (" in c_create_cross.sql

    # 5. Table sources: same-table hydrated (skips identity & server_managed) & cross-table
    hydrated = Guest(
        guest_id=99,
        email="f1@herd.org",
        first_name="Fox",
        last_name="Herd",
        phone=None,
    )
    hydrated.created_at = datetime(2026, 1, 1, tzinfo=UTC)
    c_same_tbl = pg.compile(pg.insert(Guest).values(hydrated, by_name=True))
    assert "guest_id" not in c_same_tbl.sql
    assert "created_at" not in c_same_tbl.sql

    c_cross_tbl = pg.compile(
        pg.insert(Guest).values(
            StageGuestFeed(
                email="g1@herd.org",
                first_name="Golf",
                last_name="Herd",
                species_type_id=Species.SAVANNA,
                peanut_points=4,
            ),
            by_name=True,
            exclude=("country",),
        )
    )
    assert "email, first_name, last_name" in c_cross_tbl.sql

    # 6. STI variant and disjoint CTI subtype auto-inject discriminator
    @dataclass(frozen=True, kw_only=True, slots=True)
    class StiDto:
        booking_id: int
        amount: Decimal
        card_last4: str

    @dataclass(frozen=True, kw_only=True, slots=True)
    class CtiDto:
        room_id: int
        summary: str

    assert (
        "payment_method_type_id"
        in pg.compile(
            pg.insert(CardPayment).values(
                StiDto(booking_id=1, amount=Decimal("5.00"), card_last4="4242"), by_name=True
            )
        ).sql
    )
    assert (
        "task_kind_type_id"
        in pg.compile(
            pg.insert(CleaningTask).values(CtiDto(room_id=1, summary="towels"), by_name=True)
        ).sql
    )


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

    class BnDatedStage(pg.Table, temp=True):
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

    # 8. compile_stage_batch(..., by_name=True, exclude=...) & empty stage
    batch = compile_stage_batch(
        StageGuestFeed,
        [ExtraGuestDto(email="s1@herd.org", first_name="One", last_name="Herd", scratch="drop")],
        by_name=True,
        exclude=("scratch",),
        index_on=(StageGuestFeed.email,),
        analyze=True,
    )
    assert len(batch) == 4
    assert "FROM unnest(" in batch[1].sql

    empty_batch = compile_stage_batch(StageGuestFeed, [], by_name=True, analyze=False)
    assert len(empty_batch) == 1

    # 9. Normal InsertMany with TypeDecorator fast/slow paths
    typed_many = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="  X@HERD.ORG ", first_name="Ex", last_name="Herd", phone=None)]
        )
    )
    assert "INSERT INTO desk.guest (" in typed_many.sql


def test_on_conflict_do_update_by_name_both_orders_and_partial_payloads() -> None:
    # 1. Insert.values(Table).on_conflict_do_update(..., by_name=True, exclude=...) skips uuidv7()
    q1 = pg.compile(
        pg.insert(Guest)
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=2))
        .on_conflict_do_update(Guest.email, by_name=True, exclude=(Guest.peanut_points,))
    )
    assert "public_id" not in q1.sql
    assert "guest_id" not in q1.sql
    assert "created_at" not in q1.sql
    assert "full_name" not in q1.sql
    assert "peanut_points = EXCLUDED" not in q1.sql
    assert "first_name = EXCLUDED.first_name" in q1.sql
    assert "last_name = EXCLUDED.last_name" in q1.sql

    # 2. Reversed order: .on_conflict_do_update(..., by_name=True).values(Table) matches exact SQL!
    q2 = pg.compile(
        pg.insert(Guest)
        .on_conflict_do_update(Guest.email, by_name=True, exclude=("peanut_points",))
        .values(Guest(email="a@herd.org", first_name="Alpha", last_name="Herd", peanut_points=2))
    )
    assert q2.sql == q1.sql

    # 3. Partial Create & partial DTO payloads NEVER overwrite omitted Python-defaulted cols!
    q_create = pg.compile(
        pg.insert(Guest)
        .values(pg.Create(Guest, email="a@herd.org", first_name="Alpha", last_name="Herd"))
        .on_conflict_do_update(Guest.email, by_name=True)
    )
    upd_part = q_create.sql.split("DO UPDATE SET")[1]
    assert "first_name = EXCLUDED.first_name" in upd_part
    assert "peanut_points" not in upd_part
    assert "preferences" not in upd_part
    assert "public_id" not in upd_part

    q_dto_rev = pg.compile(
        pg.insert(Guest)
        .on_conflict_do_update(Guest.email, by_name=True)
        .values(
            DuckBaseModel(email="a@herd.org", first_name="Alpha", last_name="Herd"), by_name=True
        )
    )
    assert "first_name = EXCLUDED.first_name" in q_dto_rev.sql
    assert "last_name = EXCLUDED.last_name" in q_dto_rev.sql

    # 4. InsertMany + by_name=True (both Table rows and DTO rows) + explicit overrides + UNSET
    q_many_tbl = pg.compile(
        pg.insert_many(
            Guest, [Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")]
        ).on_conflict_do_update(
            Guest.email,
            by_name=True,
            exclude=(Guest.pillow,),
            peanut_points=Guest.peanut_points + 1,
            phone=pg.UNSET,
            assignments=[Guest.first_name.to(pg.excluded(Guest.first_name))],
            update_cols=(Guest.first_name,),
        )
    )
    upd_many = q_many_tbl.sql.split("DO UPDATE SET")[1]
    assert "public_id" not in upd_many
    assert "pillow" not in upd_many
    assert "peanut_points = guest.peanut_points + $" in upd_many

    q_many_dto = pg.compile(
        pg.insert_many(
            Guest,
            [DuckBaseModel(email="a@herd.org", first_name="Alpha", last_name="Herd")],
            by_name=True,
        ).on_conflict_do_update(Guest.email, by_name=True)
    )
    assert "first_name = EXCLUDED.first_name" in q_many_dto.sql

    # 5. Reversed order fails if 0 sets remain, succeeds if explicit set present
    with pytest.raises(pg.QueryBuildError, match="matched 0 columns"):
        pg.insert(BnOptionalOnly).on_conflict_do_update(
            BnOptionalOnly.bn_optional_only_id, by_name=True
        ).values({}, by_name=True)

    q_keep_explicit = pg.compile(
        pg.insert(BnOptionalOnly)
        .on_conflict_do_update(BnOptionalOnly.bn_optional_only_id, by_name=True, label="kept")
        .values({}, by_name=True)
    )
    assert "label = $" in q_keep_explicit.sql

    # Empty InsertMany with on_conflict_do_update(by_name=True) builds cleanly
    stmt_empty = pg.insert_many(Guest, [], by_name=True).on_conflict_do_update(
        Guest.email, by_name=True
    )
    assert stmt_empty._on_conflict is not None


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

    class BnBadStage(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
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

    # compile_stage_batch guards
    with pytest.raises(pg.QueryBuildError, match="requires by_name=True"):
        compile_stage_batch(StageGuestFeed, [], exclude=("country",))  # ty: ignore[no-matching-overload]
    with pytest.raises(pg.QueryBuildError, match="not a bare str"):
        compile_stage_batch(StageGuestFeed, [], by_name=True, exclude=bad_exclude)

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


def test_insert_expr_values_and_insert_many_expr_rejection() -> None:
    # 1. SQL Expr via keyword override (by_name=False and by_name=True)
    row = Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
    c_ovr = pg.compile(
        pg.insert(Guest).values(
            row,
            first_name=pg.func("upper", pg.lit("alpha")),
            peanut_points=pg.lit(10) + pg.lit(5),
        )
    )
    assert "upper(" in c_ovr.sql
    assert " + " in c_ovr.sql

    c_bn_ovr = pg.compile(
        pg.insert(Guest).values(
            GuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd"),
            by_name=True,
            first_name=pg.func("lower", pg.lit("ALPHA")),
        )
    )
    assert "lower(" in c_bn_ovr.sql

    # 2. SQL Expr directly on Table(...) attribute (regular table + CTI root column)
    expr_first: Any = pg.func("trim", pg.lit("  Alpha  "))
    c_attr = pg.compile(
        pg.insert(Guest).values(Guest(email="a@herd.org", first_name=expr_first, last_name="Herd"))
    )
    assert "trim(" in c_attr.sql

    expr_summary: Any = pg.func("upper", pg.lit("towels"))
    c_cti = pg.compile(
        pg.insert(CleaningTask).values(CleaningTask(room_id=1, summary=expr_summary))
    )
    assert "upper(" in c_cti.sql

    # 3. insert_many rejects SQL Expr values on both by_name=False and by_name=True paths
    bad_row = Guest(email="a@herd.org", first_name=expr_first, last_name="Herd")
    with pytest.raises(pg.QueryBuildError, match=r"pg\.insert\(\.\.\.\)\.values"):
        pg.compile(pg.insert_many(Guest, [bad_row]))

    with pytest.raises(pg.QueryBuildError, match=r"pipe\.stage\(\.\.\.\) \+ pg\.merge"):
        pg.compile(
            pg.insert_many(
                Guest,
                [{"email": "a@herd.org", "first_name": expr_first, "last_name": "Herd"}],
                by_name=True,
            )
        )


def test_immutable_column_dml_guards_and_auto_skip() -> None:
    uid = uuid4()
    order = ExternalOrder(
        order_uuid=uid,
        region_id=1,
        auth_user_id=10,
        legacy_customer_id=20,
        unique_auth_user_id=10,
        uq_auth_user_id=10,
        partial_auth_user_id=10,
        created_code="INIT",
        audit_meta=OrderAuditMeta(actor="alice", seq=1),
        notes="initial",
    )

    # Insert, InsertMany, InsertFromSelect allow immutable columns
    ins_sql = pg.compile(pg.insert(ExternalOrder).values(order)).sql
    assert "created_code" in ins_sql
    assert "order_uuid" in ins_sql
    assert "audit_meta" in ins_sql

    ins_many_sql = pg.compile(pg.insert_many(ExternalOrder, [order])).sql
    assert "created_code" in ins_many_sql

    ins_sel_sql = pg.compile(
        pg.insert(ExternalOrder).from_select(
            pg.select(ExternalOrder).columns(
                ExternalOrder.order_uuid,
                ExternalOrder.region_id,
                ExternalOrder.auth_user_id,
                ExternalOrder.legacy_customer_id,
                ExternalOrder.unique_auth_user_id,
                ExternalOrder.uq_auth_user_id,
                ExternalOrder.partial_auth_user_id,
                ExternalOrder.created_code,
                ExternalOrder.audit_meta,
                ExternalOrder.notes,
            ),
            columns=(
                ExternalOrder.order_uuid,
                ExternalOrder.region_id,
                ExternalOrder.auth_user_id,
                ExternalOrder.legacy_customer_id,
                ExternalOrder.unique_auth_user_id,
                ExternalOrder.uq_auth_user_id,
                ExternalOrder.partial_auth_user_id,
                ExternalOrder.created_code,
                ExternalOrder.audit_meta,
                ExternalOrder.notes,
            ),
        )
    ).sql
    assert "created_code" in ins_sel_sql

    # Update.set rejects immutable columns (col, fk, logical_fk, self_fk, jsonb, public_id, pk)
    for col_name, bad_val in (
        ("created_code", "MUTATED"),
        ("region_id", 2),
        ("auth_user_id", 20),
        ("parent_external_order_id", 99),
        ("audit_meta", OrderAuditMeta(actor="bob", seq=2)),
        ("order_uuid", uuid4()),
        ("external_order_id", 5),
    ):
        with pytest.raises(
            pg.QueryBuildError,
            match=rf"Cannot UPDATE immutable column '{col_name}' in Update\.set on ExternalOrder",
        ):
            pg.update(ExternalOrder).set(**{col_name: bad_val})

    # Mutable column updates succeed
    assert (
        "notes"
        in pg.compile(
            pg.update(ExternalOrder)
            .set(notes="updated")
            .where(ExternalOrder.external_order_id == 1)
        ).sql
    )

    # on_conflict_do_update rejects explicit immutable column
    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in on_conflict_do_update on ExternalOrder"
        ),
    ):
        pg.insert(ExternalOrder).values(order).on_conflict_do_update(
            ExternalOrder.order_uuid, created_code="MUTATED"
        )

    # on_conflict_do_update(by_name=True) auto-skips immutable columns
    upsert_sql = pg.compile(
        pg.insert(ExternalOrder)
        .values(order)
        .on_conflict_do_update(ExternalOrder.order_uuid, by_name=True)
    ).sql
    set_clause = upsert_sql.split("DO UPDATE SET", 1)[1]
    set_cols = {line.strip().split(" =", 1)[0] for line in set_clause.splitlines() if " = " in line}
    assert "notes" in set_cols
    for imm in (
        "created_code",
        "region_id",
        "auth_user_id",
        "parent_external_order_id",
        "audit_meta",
        "order_uuid",
        "server_uuid",
        "external_order_id",
    ):
        assert imm not in set_cols

    # Merge.when_matched_update / when_not_matched_by_source_update reject immutable columns
    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in Merge\.when_matched_update on ExternalOrder"
        ),
    ):
        pg.merge(ExternalOrder).using(ExternalOrder).on(
            ExternalOrder.order_uuid
        ).when_matched_update(created_code=ExternalOrder.created_code)

    with pytest.raises(
        pg.QueryBuildError,
        match=(
            r"Cannot UPDATE immutable column 'created_code' "
            r"in Merge\.when_not_matched_by_source_update"
        ),
    ):
        pg.merge(ExternalOrder).using(ExternalOrder).on(
            ExternalOrder.order_uuid
        ).when_not_matched_by_source_update(created_code=pg.lit("MUTATED"))

    # Merge.when_matched_update(by_name=True) skips immutable cols; insert allows them
    merge_sql = pg.compile(
        pg.merge(ExternalOrder)
        .using(ExternalOrder)
        .on(ExternalOrder.order_uuid)
        .when_matched_update(by_name=True)
        .when_not_matched_insert(
            order_uuid=ExternalOrder.order_uuid,
            region_id=ExternalOrder.region_id,
            auth_user_id=ExternalOrder.auth_user_id,
            legacy_customer_id=ExternalOrder.legacy_customer_id,
            unique_auth_user_id=ExternalOrder.unique_auth_user_id,
            uq_auth_user_id=ExternalOrder.uq_auth_user_id,
            partial_auth_user_id=ExternalOrder.partial_auth_user_id,
            created_code=ExternalOrder.created_code,
            audit_meta=ExternalOrder.audit_meta,
            notes=ExternalOrder.notes,
        )
    ).sql
    matched_part, insert_part = merge_sql.split("WHEN NOT MATCHED", 1)
    assert "notes = s.notes" in matched_part
    assert "created_code =" not in matched_part
    assert "audit_meta =" not in matched_part
    assert "created_code" in insert_part
    assert "audit_meta" in insert_part


def test_by_name_namedtuple_and_preserve_removal() -> None:
    from typing import NamedTuple

    class GuestTuple(NamedTuple):
        email: str
        first_name: str
        last_name: str

    row = GuestTuple(email="nt@herd.org", first_name="Nala", last_name="Herd")
    q_single = pg.compile(pg.insert(Guest).values(row, by_name=True))
    assert "INSERT INTO desk.guest" in q_single.sql
    q_many = pg.compile(pg.insert_many(Guest, [row], by_name=True))
    assert "unnest(" in q_many.sql

    with pytest.raises(pg.QueryBuildError, match="unsupported source type: tuple"):
        pg.insert_many(Guest, [("a@b.c", "A", "B")], by_name=True)

    with pytest.raises(pg.QueryBuildError, match="preserve"):
        pg.insert(Guest).values(
            Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
        ).on_conflict_do_update(Guest.email, preserve=(Guest.first_name,))
