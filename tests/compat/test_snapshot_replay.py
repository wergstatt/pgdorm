"""Schema snapshots written by earlier releases must stay readable and diffable on HEAD.

Each release adds `tests/compat/snapshots/<version>.json` (the Elephant Dormitory schema as that
release saw it) via `write_release_snapshot("<version>")`.
"""

import json
from pathlib import Path

import pytest

import pgdorm.migrate as pgdm
from tests.test_support.dorm import ALL_TABLES

pytestmark = pytest.mark.unit

SNAPSHOTS = Path(__file__).parent / "snapshots"
STORED = sorted(SNAPSHOTS.glob("*.json"))


def _current() -> pgdm.SchemaSnapshot:
    return pgdm.snapshot_from_tables(*ALL_TABLES, schema="public")


def write_release_snapshot(version: str, *, out_dir: Path = SNAPSHOTS) -> Path:
    """Write the current Elephant Dormitory schema snapshot to `<out_dir>/<version>.json`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(_current().to_dict(), indent=1, sort_keys=True)
    target = out_dir / f"{version}.json"
    target.write_text(payload + "\n", encoding="utf-8")
    return target


def test_write_release_snapshot_round_trips(tmp_path: Path) -> None:
    written = write_release_snapshot("0.0.0-test", out_dir=tmp_path)
    assert written == tmp_path / "0.0.0-test.json"
    loaded = pgdm.SchemaSnapshot.from_dict(json.loads(written.read_text(encoding="utf-8")))
    assert loaded == _current()
    assert pgdm.diff_snapshots(loaded, _current()) == ()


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
