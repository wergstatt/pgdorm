import sys
from dataclasses import dataclass

import pytest

import pgdorm as pg
from tests.test_support.dorm import Charge, Guest, StayPreferences

pytestmark = pytest.mark.unit


@dataclass(frozen=True, kw_only=True, slots=True)
class Preferences:
    pillow: str
    quiet_room: bool


def test_dataclass_json_target_validates_through_pydantic() -> None:
    from pydantic import TypeAdapter

    adapter = Guest.preferences.json_adapter
    assert adapter is not None
    value = adapter.validate_python({})
    assert value == StayPreferences()
    assert TypeAdapter(Charge).json_schema()["properties"]["unit_price"] is not None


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
