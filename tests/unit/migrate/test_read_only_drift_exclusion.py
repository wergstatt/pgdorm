"""Unit tests verifying declared `read_only=True` tables are excluded from live drift and plans."""

import importlib

import pytest

import pgdorm.migrate as pgdm
from tests.test_support.dorm import DoorEventDefault, Region

pytestmark = pytest.mark.unit


def test_read_only_ignore_tables_and_filter_active_rels() -> None:
    policy_mod = importlib.import_module("pgdorm.migrate._exec._policy")
    from_pg_mod = importlib.import_module("pgdorm.migrate._catalog._from_pg")

    ro_ignore = policy_mod.read_only_ignore_tables(
        (Region, DoorEventDefault), primary_schema="core"
    )
    assert ro_ignore == frozenset({"security.door_event_default"})

    # Live catalog: managed Region, declared read_only DoorEventDefault, and undeclared rogue
    rel_rows = [
        (1, "core", "region", "r", None, False, False, False, None),
        (2, "security", "door_event_default", "r", None, False, False, False, None),
        (3, "security", "rogue_unmanaged", "r", None, False, False, False, None),
    ]
    active_rels, target_rels, active_keys = from_pg_mod._filter_active_rels(
        rel_rows, ro_ignore, multi=True
    )
    assert [r[2] for r in active_rels] == ["region", "rogue_unmanaged"]
    assert target_rels == [("core", "region"), ("security", "rogue_unmanaged")]
    assert active_keys == {"core.region", "security.rogue_unmanaged"}

    # MigrationApp exposes declared read_only tables in ignore_tables and _effective_policy
    app = pgdm.MigrationApp(
        tables=(Region, DoorEventDefault),
        schemas=("core", "security"),
    )
    assert "security.door_event_default" in app.ignore_tables
    eff = app._effective_policy(pgdm.MigrationPolicy(allow_destructive=True))
    assert "security.door_event_default" in eff.ignore_tables
