import contextlib
import io
from pathlib import Path

import pytest
from importlinter import cli as importlinter_cli

from archmap.cli import stale_diagrams
from archmap.metrics import budget_violations, load_budget
from archmap.snapshot import drift

REPO_ROOT = Path(__file__).resolve().parents[2]
_FIX = "run `uv run --no-sync python tools/archmap update`"


def test_import_contracts_hold() -> None:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = importlinter_cli.lint_imports(
            config_filename=str(REPO_ROOT / "pyproject.toml"), no_cache=True, no_logo=True
        )
    assert code == 0, f"import-linter contracts broken (see `lint-imports`):\n{out.getvalue()}"


def test_size_and_complexity_stay_within_budget() -> None:
    problems = budget_violations(load_budget())
    assert not problems, (
        "Parameter count or cognitive complexity over budget (tools/archmap/budget.toml). "
        "Cognitive complexity has zero grandfathering (split the function to <= 15). "
        "For parameter counts, group parameters into a frozen dataclass; to knowingly grandfather "
        "a public API cap, run `uv run --no-sync python tools/archmap update --accept-new-debt` "
        "and justify the budget.toml diff in review:\n  " + "\n  ".join(problems)
    )


@pytest.mark.parametrize("kind", ["snapshot", "diagrams"])
def test_architecture_map_is_fresh(kind: str) -> None:
    # The cargo-modules Rust maps take ~10 s to rebuild, so `archmap check --rust` covers them.
    stale = drift() if kind == "snapshot" else stale_diagrams(rust_modules=False)
    assert not stale, f"Stale architecture {kind} {stale}: {_FIX}"
