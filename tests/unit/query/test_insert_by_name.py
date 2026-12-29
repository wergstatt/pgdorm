from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar

import pytest

import pgdorm as pgd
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


class BnOptionalOnly(pgd.Table, schema="public"):
    bn_optional_only_id: Col[int] = pgd.pk()
    label: Col[str | None] = pgd.col()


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
    stage_q = pgd.compile(
        pgd.insert_many(
            StageGuestFeed,
            [
                StageGuestDto(email="a1@herd.org", first_name="Alpha", last_name="Herd"),
                StageGuestDto(email="b1@herd.org", first_name="Beta", last_name="Herd"),
            ],
            by_name=True,
        )
    )
    assert "FROM unnest(" in stage_q.sql
    dc_q = pgd.compile(
        pgd.insert_many(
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
    bm_q = pgd.compile(
        pgd.insert_many(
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
    hom_q = pgd.compile(
        pgd.insert_many(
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
    sparse_q = pgd.compile(
        pgd.insert_many(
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

    sparse_room_q = pgd.compile(
        pgd.insert_many(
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
    sparse_opt_q = pgd.compile(pgd.insert_many(BnOptionalOnly, [{}, {"label": "x"}], by_name=True))
    assert "label" in sparse_opt_q.sql

    # 4. Create batch (same-table & cross-table)
    cr_q = pgd.compile(
        pgd.insert_many(
            Guest,
            [
                pgd.Create(Guest, email="a@herd.org", first_name="One", last_name="Herd"),
                pgd.Create(
                    Guest, email="b@herd.org", first_name="Two", last_name="Herd", peanut_points=5
                ),
            ],
            by_name=True,
        )
    )
    assert "peanut_points" in cr_q.sql

    cr_cross_q = pgd.compile(
        pgd.insert_many(
            Guest,
            [
                pgd.Create(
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
    tbl_q = pgd.compile(
        pgd.insert_many(
            Guest,
            [
                Guest(email="a@herd.org", first_name="One", last_name="Herd", phone=None),
                g_b,
            ],
            by_name=True,
        )
    )
    assert "guest_id" not in tbl_q.sql

    class BnDated(pgd.Table, schema="public"):
        bn_dated_id: Col[int] = pgd.pk()
        sku: Col[str] = pgd.col()
        ts: Col[datetime] = pgd.col(default=pgd.fn.now())

    class BnDatedStage(pgd.Table, temp=pgd.enums.OnCommit.DROP):
        sku: Col[str] = pgd.col()
        ts: Col[datetime] = pgd.col(default=pgd.fn.now())

    mixed_tbl_q = pgd.compile(
        pgd.insert_many(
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

    sti_q = pgd.compile(
        pgd.insert_many(
            CardPayment,
            [StiDto(booking_id=1, amount=Decimal("5.00"), card_last4="4242")],
            by_name=True,
        )
    )
    assert "payment_method_type_id" in sti_q.sql

    # 7. Empty insert_many(..., by_name=True) builds cleanly; compile raises ValueError
    empty_stmt = pgd.insert_many(Guest, [], by_name=True)
    with pytest.raises(ValueError, match="at least 1 row"):
        pgd.compile(empty_stmt)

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
    typed_many = pgd.compile(
        pgd.insert_many(
            Guest, [Guest(email="  X@HERD.ORG ", first_name="Ex", last_name="Herd", phone=None)]
        )
    )
    assert "INSERT INTO desk.guest (" in typed_many.sql


_Q = pgd.errors.QueryBuildError
_T = TypeError
_BN_DTO = GuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd")
_BN_DUCK = DuckBaseModel(email="b@herd.org", first_name="Two", last_name="Herd")
_BN_EXTRA = ExtraGuestDto(email="a@herd.org", first_name="Alpha", last_name="Herd", scratch="x")
_BN_G_A = Guest(email="a@herd.org", first_name="Alpha", last_name="Herd")
_BN_G_B = Guest(email="b@herd.org", first_name="Two", last_name="Herd")
_BN_S_A = StageGuestFeed(
    email="a@herd.org", first_name="One", last_name="Herd", species_type_id=Species.SAVANNA
)
_BN_C_G = pgd.Create(Guest, email="a@herd.org", first_name="One", last_name="Herd")
_BN_C_S = pgd.Create(
    StageGuestFeed,
    email="a@herd.org",
    first_name="Alpha",
    last_name="Herd",
    species_type_id=Species.SAVANNA,
)
_BN_ROW = {"email": "a@herd.org", "first_name": "One", "last_name": "Herd"}
_BN_ROW_MISS = {"email": "b@herd.org", "last_name": "Herd"}
_BAD_EX: Any = "peanut_points"
_BY_NAME: dict[str, Any] = {"by_name": True}
_BN_EX_PT: dict[str, Any] = {"exclude": ("peanut_points",)}
_BN_EX_STR: dict[str, Any] = {"by_name": True, "exclude": _BAD_EX}
_BN_EX_BAD: dict[str, Any] = {"by_name": True, "exclude": ("bogus",)}


class _BnBadStage(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    email: Col[int] = pgd.col()
    first_name: Col[str] = pgd.col()
    last_name: Col[str] = pgd.col()


_BN_BAD_ROW = _BnBadStage(email=123, first_name="Alpha", last_name="Herd")
_BN_BAD_CR = pgd.Create(_BnBadStage, email=123, first_name="Alpha", last_name="Herd")


def test_insert_values_keyword_overrides_without_mutating_source() -> None:
    c_ovr = pgd.compile(pgd.insert(Guest).values(_BN_G_A, peanut_points=2, phone=pgd.UNSET))
    assert "peanut_points" in c_ovr.sql
    assert _BN_G_A.peanut_points == 0
    assert "email" in pgd.compile(pgd.insert(Guest).values(_BN_G_A, phone=pgd.UNSET)).sql
    c_cr = pgd.compile(
        pgd.insert(Guest).values(
            pgd.Create(Guest, email="a@herd.org", first_name="Alpha", last_name="Herd"),
            peanut_points=pgd.lit(1) + pgd.lit(2),
        )
    )
    assert "$9 + $10" in c_cr.sql
    _ = Room


@pytest.mark.parametrize(
    ("exc", "match", "src", "kw"),
    [
        (_Q, "requires by_name=True", _BN_G_A, _BN_EX_PT),
        (_T, "pass by_name=True", _BN_DTO, {}),
        (_T, r"got Create\[StageGuestFeed\]", _BN_C_S, {}),
        (_Q, "not a bare str", _BN_DTO, _BN_EX_STR),
        (_Q, "Unknown exclude column", _BN_DTO, _BN_EX_BAD),
        (_Q, "Unknown override column", _BN_DTO, {**_BY_NAME, "bogus": 1}),
        (_Q, "generated column", _BN_DTO, {**_BY_NAME, "full_name": "bad"}),
        (_Q, "does not match a writable column", _BN_EXTRA, _BY_NAME),
        (_Q, "does not match a writable column", {**_BN_ROW, "full_name": "x"}, _BY_NAME),
        (_Q, "Incompatible column type", _BN_BAD_ROW, _BY_NAME),
        (_Q, "Incompatible column type", _BN_BAD_CR, _BY_NAME),
        (_Q, "missing required cols", KeyOnlyDto(email="a@herd.org"), _BY_NAME),
        (_Q, "unsupported source type", 42, _BY_NAME),
        (_Q, "unsupported source type", GuestDto, _BY_NAME),
    ],
)
def test_insert_values_by_name_errors(exc: type[Exception], match: str, src: Any, kw: Any) -> None:
    with pytest.raises(exc, match=match):
        pgd.insert(Guest).values(src, **kw)


@pytest.mark.parametrize(
    ("exc", "match", "tbl", "rows", "kw"),
    [
        (_Q, "requires by_name=True", Guest, [], _BN_EX_PT),
        (_Q, "not a bare str", Guest, [], _BN_EX_STR),
        (_T, "pass by_name=True", Guest, [_BN_DTO], {}),
        (_Q, "expected homogeneous StageGuestFeed", Guest, [_BN_S_A, _BN_G_B], _BY_NAME),
        (_Q, r"expected Create\[Guest\]", Guest, [_BN_C_G, _BN_C_S], _BY_NAME),
        (_Q, "expected homogeneous Mapping", Guest, [_BN_ROW, _BN_DTO], _BY_NAME),
        (_Q, "expected homogeneous GuestDto", Guest, [_BN_DTO, _BN_DUCK], _BY_NAME),
        (_Q, "unsupported source type", Guest, [42], _BY_NAME),
        (
            _Q,
            "matched 0 columns",
            BnOptionalOnly,
            [{"label": "x"}],
            {"by_name": True, "exclude": ("label",)},
        ),
        (_Q, "missing required column 'first_name'", Guest, [_BN_ROW, _BN_ROW_MISS], _BY_NAME),
    ],
)
def test_insert_many_by_name_errors(
    exc: type[Exception], match: str, tbl: Any, rows: Any, kw: Any
) -> None:
    with pytest.raises(exc, match=match):
        pgd.compile(pgd.insert_many(tbl, rows, **kw))


@pytest.mark.parametrize(
    ("exc", "match", "col", "kw"),
    [
        (_Q, "does not belong", StageGuestFeed.email, {"first_name": "x"}),
        (_Q, "requires by_name=True", Guest.email, {**_BN_EX_PT, "first_name": "x"}),
        (_Q, "not a bare str", Guest.email, _BN_EX_STR),
        (_Q, "Unknown exclude column", Guest.email, _BN_EX_BAD),
    ],
)
def test_on_conflict_by_name_errors(exc: type[Exception], match: str, col: Any, kw: Any) -> None:
    with pytest.raises(exc, match=match):
        pgd.insert(Guest).on_conflict_do_update(col, **kw)


@pytest.mark.parametrize(
    ("exc", "match", "kw"),
    [
        (_Q, "requires by_name=True", {"exclude": ("country",)}),
        (_Q, "not a bare str", _BN_EX_STR),
    ],
)
def test_stage_options_errors(exc: type[Exception], match: str, kw: Any) -> None:
    with pytest.raises(exc, match=match):
        StageOptions(**kw)


def test_compile_stage_batch_rejects_bad_options() -> None:
    with pytest.raises(TypeError, match="StageOptions instance"):
        compile_stage_batch(StageGuestFeed, [], "bad")  # ty: ignore[invalid-argument-type]
