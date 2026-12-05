import sys
from dataclasses import dataclass

import pytest

import pgdorm as pg

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class Preferences:
    pillow: str
    quiet_room: bool


def test_dataclass_json_target_validates_through_pydantic() -> None:
    class GuestProfile(pg.Table, schema="public"):
        guest_profile_id: pg.Col[int] = pg.pk(default=pg.identity())
        preferences: pg.Col[pg.Jsonb[Preferences]] = pg.col()

    adapter = GuestProfile.preferences.json_adapter
    assert adapter is not None
    value = adapter.validate_python({"pillow": "feather", "quiet_room": True})
    assert value == Preferences(pillow="feather", quiet_room=True)


def test_plain_json_target_needs_no_pydantic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "pydantic", None)

    class GuestNote(pg.Table, schema="public"):
        guest_note_id: pg.Col[int] = pg.pk(default=pg.identity())
        body: pg.Col[pg.Jsonb[pg.JsonObject]] = pg.col()

    assert GuestNote.body.json_adapter is None


def test_dataclass_json_target_without_pydantic_names_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "pydantic", None)

    with pytest.raises(pg.SchemaLintError, match=r"pgdorm\[pydantic\]"):

        class GuestWish(pg.Table, schema="public"):
            guest_wish_id: pg.Col[int] = pg.pk(default=pg.identity())
            preferences: pg.Col[pg.Jsonb[Preferences]] = pg.col()
