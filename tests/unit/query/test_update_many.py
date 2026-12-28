"""Unit tests for constant-shape `pg.update_many()`."""

from dataclasses import dataclass
from typing import Any, cast

import pytest

import pgdorm as pgd
from tests.test_support.dorm import Guest, Room, Species, StageGuestFeed
from tests.test_support.model_fixtures import DormBulletin, SoftDeleteNote

pytestmark = pytest.mark.unit


@dataclass(frozen=True, slots=True)
class _GuestPointsDto:
    guest_id: int
    first_name: str
    peanut_points: int


def test_update_many_constant_shape_keys_stamps_and_default_filter() -> None:
    g1 = Guest(guest_id=1, email="a@dorm.test", first_name="A", last_name="One", peanut_points=10)
    g2 = Guest(guest_id=2, email="b@dorm.test", first_name="B", last_name="Two", peanut_points=20)
    g3 = Guest(guest_id=3, email="c@dorm.test", first_name="C", last_name="Three", peanut_points=30)

    c_small = pgd.compile(
        pgd.update_many(Guest, [g1, g2], fields=(Guest.first_name, Guest.peanut_points))
    )
    c_larger = pgd.compile(
        pgd.update_many(
            Guest, [g1, g2, g3], fields=(Guest.first_name, Guest.peanut_points, Guest.first_name)
        )
    )
    assert c_small.sql == c_larger.sql
    assert c_small.shape_hash == c_larger.shape_hash
    assert "FROM unnest(" in c_small.sql
    assert "guest.guest_id = _u.guest_id" in c_small.sql

    # Explicit single-column unique key and composite UNIQUE key.
    c_email = pgd.compile(
        pgd.update_many(Guest, [g1], key=Guest.email, fields=(Guest.peanut_points,))
    )
    assert "guest.email = _u.email" in c_email.sql

    c_comp = pgd.compile(
        pgd.update_many(
            Room,
            [{"dormitory_id": 1, "number": "101", "out_of_service": True}],
            key=(Room.dormitory_id, Room.number),
            fields=(Room.out_of_service,),
            by_name=True,
        )
    )
    assert "room.dormitory_id = _u.dormitory_id" in c_comp.sql
    assert "room.number = _u.number" in c_comp.sql

    # by_name=True accepts dataclass DTOs and mappings alike.
    c_dto = pgd.compile(
        pgd.update_many(
            Guest,
            [_GuestPointsDto(guest_id=1, first_name="Kofi", peanut_points=99)],
            fields=(Guest.first_name, Guest.peanut_points),
            by_name=True,
        ).returning(Guest.guest_id, Guest.peanut_points)
    )
    assert "RETURNING desk.guest.guest_id" in c_dto.sql or "RETURNING guest.guest_id" in c_dto.sql

    # Honors pg.updated_at(ignore=...) and Table.__default_filter__.
    b_row = DormBulletin(dorm_bulletin_id=1, slug="b1", title="T", view_count=5)
    c_ignored = pgd.compile(
        pgd.update_many(DormBulletin, [b_row], fields=(DormBulletin.view_count,))
    )
    assert "updated_at = now()" not in c_ignored.sql
    c_stamped = pgd.compile(pgd.update_many(DormBulletin, [b_row], fields=(DormBulletin.title,)))
    assert "updated_at = now()" in c_stamped.sql

    note = SoftDeleteNote(soft_delete_note_id=1, body="updated")
    c_scoped = pgd.compile(pgd.update_many(SoftDeleteNote, [note], fields=(SoftDeleteNote.body,)))
    assert "deleted_at IS NULL" in c_scoped.sql
    c_unfiltered = pgd.compile(
        pgd.update_many(SoftDeleteNote, [note], fields=(SoftDeleteNote.body,)).unfiltered(
            reason="admin_audit"
        )
    )
    assert "deleted_at IS NULL" not in c_unfiltered.sql


def test_update_many_validation_and_guardrails() -> None:
    g1 = Guest(guest_id=1, email="a@dorm.test", first_name="A", last_name="One")

    with pytest.raises(TypeError, match="expects a sequence of rows"):
        pgd.update_many(Guest, cast(Any, "not_rows"), fields=(Guest.first_name,))
    with pytest.raises(pgd.QueryBuildError, match="requires at least one row"):
        pgd.update_many(Guest, [], fields=(Guest.first_name,))
    with pytest.raises(TypeError, match="expects Guest instances"):
        pgd.update_many(Guest, cast(Any, [{"guest_id": 1}]), fields=(Guest.first_name,))

    with pytest.raises(TypeError, match="not raw strings"):
        pgd.update_many(Guest, [g1], fields=cast(Any, ("first_name",)))
    with pytest.raises(TypeError, match="expects Col descriptors"):
        pgd.update_many(Guest, [g1], fields=cast(Any, (123,)))
    with pytest.raises(TypeError, match="expects a sequence of Col descriptors"):
        pgd.update_many(Guest, [g1], fields=cast(Any, "first_name"))
    with pytest.raises(pgd.QueryBuildError, match="requires at least one column"):
        pgd.update_many(Guest, [g1], fields=())
    with pytest.raises(pgd.QueryBuildError, match="does not accept aliased columns"):
        pgd.update_many(Guest, [g1], fields=(Guest.alias("g").first_name,))
    with pytest.raises(pgd.QueryBuildError, match="does not belong to Guest"):
        pgd.update_many(Guest, [g1], fields=(Room.number,))
    with pytest.raises(pgd.QueryBuildError, match="cannot update join key column"):
        pgd.update_many(Guest, [g1], fields=(Guest.guest_id,))
    with pytest.raises(pgd.QueryBuildError, match="cannot bind array column"):
        pgd.update_many(
            Room,
            [{"room_id": 1, "amenities": ["spa"]}],
            fields=(Room.amenities,),
            by_name=True,
        )

    # Key validation: missing PK, invalid key types, empty/duplicate/non-unique keys.
    feed = StageGuestFeed(
        email="a@b.test", first_name="A", last_name="B", species_type_id=Species.SAVANNA
    )
    with pytest.raises(pgd.QueryBuildError, match="has no primary key"):
        pgd.update_many(StageGuestFeed, [feed], fields=(StageGuestFeed.first_name,))
    with pytest.raises(TypeError, match="expects a Col or sequence of Cols"):
        pgd.update_many(Guest, [g1], key=cast(Any, "guest_id"), fields=(Guest.first_name,))
    with pytest.raises(pgd.QueryBuildError, match="requires at least one key column"):
        pgd.update_many(Guest, [g1], key=(), fields=(Guest.first_name,))
    with pytest.raises(pgd.QueryBuildError, match="Duplicate column"):
        pgd.update_many(
            Guest, [g1], key=(Guest.guest_id, Guest.guest_id), fields=(Guest.first_name,)
        )
    with pytest.raises(pgd.JoinLintError, match="not a primary key or UNIQUE"):
        pgd.update_many(Guest, [g1], key=Guest.first_name, fields=(Guest.last_name,))

    # Missing attributes/keys and NULL for key or non-nullable column.
    g_no_id = Guest(email="a@dorm.test", first_name="A", last_name="One")
    with pytest.raises(pgd.QueryBuildError, match="received None for key column"):
        pgd.update_many(Guest, [g_no_id], fields=(Guest.first_name,))
    with pytest.raises(pgd.QueryBuildError, match="missing required key/field"):
        pgd.update_many(Guest, [{"guest_id": 1}], fields=(Guest.first_name,), by_name=True)
    with pytest.raises(pgd.QueryBuildError, match="missing attribute"):
        pgd.update_many(Guest, [object()], fields=(Guest.first_name,), by_name=True)
    with pytest.raises(pgd.QueryBuildError, match="received None for non-nullable column"):
        pgd.update_many(
            Guest,
            [{"guest_id": 1, "first_name": None}],
            fields=(Guest.first_name,),
            by_name=True,
        )
    # Homogeneous non-Mapping NULL on non-nullable column + nullable column + heterogeneous rows
    with pytest.raises(pgd.QueryBuildError, match="received None for non-nullable column"):
        pgd.update_many(
            Guest,
            [_GuestPointsDto(guest_id=1, first_name=cast(Any, None), peanut_points=5)],
            fields=(Guest.first_name,),
            by_name=True,
        )
    stmt_mixed = pgd.update_many(
        Guest,
        [
            {"guest_id": 1, "first_name": "Ada", "peanut_points": 5},
            _GuestPointsDto(guest_id=2, first_name="Bram", peanut_points=10),
        ],
        fields=(Guest.first_name, Guest.peanut_points),
        by_name=True,
    )
    assert stmt_mixed.col_arrays[1] == ("first_name", ("Ada", "Bram"))
    with pytest.raises(pgd.QueryBuildError, match="missing attribute"):
        pgd.update_many(
            Guest,
            [{"guest_id": 1, "first_name": "Ada"}, object()],
            fields=(Guest.first_name,),
            by_name=True,
        )
    note_null_del = SoftDeleteNote(soft_delete_note_id=1, body="ok", deleted_at=None)
    stmt_nullable = pgd.update_many(
        SoftDeleteNote, [note_null_del], fields=(SoftDeleteNote.deleted_at,)
    )
    assert stmt_nullable.col_arrays[1] == ("deleted_at", (None,))

    # Homogeneous None check uses identity/type rather than invoking __eq__(None)
    class _StrictEqVal:
        __hash__ = None

        def __eq__(self, other: object) -> bool:
            raise AssertionError(f"unexpected __eq__({other!r})")

    @dataclass(frozen=True, slots=True)
    class _StrictRow:
        guest_id: int
        first_name: object

    stmt_eq = pgd.update_many(
        Guest,
        [_StrictRow(guest_id=1, first_name=_StrictEqVal())],
        fields=(Guest.first_name,),
        by_name=True,
    )
    assert len(stmt_eq.col_arrays) == 2


def test_update_many_col_arrays_skipped_in_cte_walk() -> None:
    import importlib

    cte_mod = importlib.import_module("pgdorm.query._compile._compile_cte")
    upd_mod = importlib.import_module("pgdorm.query._ast._update_many")
    assert "col_arrays" not in cte_mod._slot_attrs_for_type(upd_mod.UpdateMany)
    g1 = Guest(guest_id=1, email="a@dorm.test", first_name="A", last_name="One", peanut_points=10)
    stmt = pgd.update_many(Guest, [g1], fields=(Guest.first_name,))
    out: list[Any] = []
    cte_mod.collect_unbound_ctes(stmt, set(), out)
    assert out == []
