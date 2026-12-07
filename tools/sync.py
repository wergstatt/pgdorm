"""Unified generated-artifact sync entrypoint (`--fast` default / `--live`).

Default `--fast` (~3s, 0 Docker) runs in strict topological order:
  1. `examples/_tools.py gen-erds`
  2. `tools/docsgen sync`
  3. `pytest tests/architecture/test_readme.py --update-readmes`
  4. `tools/archmap update`

`--live` (PG 18) refreshes live PostgreSQL snapshots first, then runs `--fast`:
  1. `pytest -m docs --update-examples`
  2. `pytest tests/integration/plans/test_plans.py --snapshot-update`
  3. `pytest tests/integration/migrations/onboarding/ --update-onboarding`
  4. All `--fast` steps in topological order.
"""

import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncStep:
    name: str
    cmd: tuple[str, ...]


def build_plan(*, live: bool = False, python: str = sys.executable) -> tuple[SyncStep, ...]:
    fast_steps: tuple[SyncStep, ...] = (
        SyncStep(name="gen-erds", cmd=(python, "examples/_tools.py", "gen-erds")),
        SyncStep(name="docsgen-sync", cmd=(python, "tools/docsgen", "sync")),
        SyncStep(
            name="tests-readme",
            cmd=(
                python,
                "-m",
                "pytest",
                "tests/architecture/test_readme.py",
                "--update-readmes",
                "-q",
            ),
        ),
        SyncStep(name="archmap-update", cmd=(python, "tools/archmap", "update")),
    )
    if not live:
        return fast_steps
    live_steps: tuple[SyncStep, ...] = (
        SyncStep(
            name="update-examples",
            cmd=(python, "-m", "pytest", "-m", "docs", "--update-examples"),
        ),
        SyncStep(
            name="update-plans",
            cmd=(
                python,
                "-m",
                "pytest",
                "tests/integration/plans/test_plans.py",
                "--snapshot-update",
            ),
        ),
        SyncStep(
            name="update-onboarding",
            cmd=(
                python,
                "-m",
                "pytest",
                "tests/integration/migrations/onboarding/",
                "--update-onboarding",
            ),
        ),
    )
    return (*live_steps, *fast_steps)


def run_plan(steps: Sequence[SyncStep], *, dry_run: bool = False, cwd: Path = REPO_ROOT) -> int:
    for idx, step in enumerate(steps, start=1):
        rendered = " ".join(step.cmd)
        print(f"[{idx}/{len(steps)}] {step.name}: {rendered}", flush=True)
        if dry_run:
            continue
        res = subprocess.run(step.cmd, cwd=cwd, check=False)
        if res.returncode != 0:
            print(f"FAIL: step {step.name!r} exited with {res.returncode}", file=sys.stderr)
            return res.returncode
    return 0


_APP = App(name="tools/sync.py", help=__doc__)


@_APP.default
def _run_cli(
    *,
    fast: Annotated[
        bool,
        Parameter(negative="", help="Run fast 0-Docker sync steps only (default)."),
    ] = False,
    live: Annotated[
        bool,
        Parameter(
            negative="",
            help="Run live PG 19 snapshot updates before the fast sync steps.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        Parameter(
            negative="",
            help="Print the planned commands in order without executing them.",
        ),
    ] = False,
) -> int:
    if fast and live:
        print("Error: --fast and --live are mutually exclusive.", file=sys.stderr)
        return 2
    plan = build_plan(live=live)
    return run_plan(plan, dry_run=dry_run)


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
