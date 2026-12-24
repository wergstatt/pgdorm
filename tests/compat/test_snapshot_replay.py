"""Schema snapshots written by earlier releases must stay readable and diffable on HEAD.

Each release adds `tests/compat/snapshots/<version>.json` (the Elephant Dormitory schema as that
release saw it) via `PGDORM_WRITE_SNAPSHOT=<version> pytest tests/compat`.
"""

import json
import os
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from tests.test_support.dorm import ALL_TABLES

pytestmark = pytest.mark.unit

SNAPSHOTS = Path(__file__).parent / "snapshots"
STORED = sorted(SNAPSHOTS.glob("*.json"))


def _current() -> pgdm.SchemaSnapshot:
    return pgdm.snapshot_from_tables(*ALL_TABLES, schema="public")


def test_write_release_snapshot() -> None:
    version = os.environ.get("PGDORM_WRITE_SNAPSHOT")
    if not version:
        pytest.skip("set PGDORM_WRITE_SNAPSHOT=<version> when preparing a release")
    SNAPSHOTS.mkdir(exist_ok=True)
    payload = json.dumps(_current().to_dict(), indent=1, sort_keys=True)
    (SNAPSHOTS / f"{version}.json").write_text(payload + "\n", encoding="utf-8")


def test_at_least_one_release_snapshot_is_stored() -> None:
    assert STORED, "no release snapshots; see this module's docstring"


@pytest.mark.parametrize("path", STORED, ids=[p.stem for p in STORED])
def test_released_snapshot_loads_round_trips_and_diffs(path: Path) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))
    old = pgdm.SchemaSnapshot.from_dict(raw)
    round_tripped = json.loads(json.dumps(old.to_dict(), sort_keys=True))
    reloaded = pgdm.SchemaSnapshot.from_dict(round_tripped)
    assert reloaded == old
    assert json.loads(json.dumps(reloaded.to_dict(), sort_keys=True)) == round_tripped
    assert pgdm.diff_snapshots(old, old) == ()
    # Upgrading from that release's schema to today's models plans cleanly (no exception).
    pgdm.diff_snapshots(old, _current())
