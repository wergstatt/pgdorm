"""ADR-0001 Upstream Giants Conformance Suite — lockfile & materialized tree check."""

import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.cases]

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCKFILE = Path(__file__).parent / "giants.lock.toml"
CACHE_DIR = REPO_ROOT / ".research" / "giants"


def test_giants_materialized_trees_match_lockfile() -> None:
    """Verify `.research/giants/<name>` matches `giants.lock.toml` SHAs and sparse paths."""
    data = tomllib.loads(LOCKFILE.read_text(encoding="utf-8"))
    giants: dict[str, dict[str, Any]] = data["giants"]
    if not CACHE_DIR.exists():
        pytest.skip(
            "Upstream giants not materialized (offline); run: "
            "uv run --no-sync python tools/giants.py sync"
        )
    for name, spec in giants.items():
        dest = CACHE_DIR / name
        if not (dest / ".git").exists():
            pytest.skip(
                f"Giant {name!r} not materialized; run: "
                "uv run --no-sync python tools/giants.py sync"
            )
        actual = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=dest,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert actual.lower() == str(spec["commit"]).lower(), f"{name}: HEAD mismatch"
        for rel in spec["sparse_paths"]:
            assert (dest / rel).exists(), f"{name}: missing sparse path {rel!r}"
