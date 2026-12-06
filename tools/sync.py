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

import argparse
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="tools/sync.py", description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--fast",
        action="store_true",
        help="Run fast 0-Docker sync steps only (default).",
    )
    mode.add_argument(
        "--live",
        action="store_true",
        help="Run live PG 18 snapshot updates before the fast sync steps.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned commands in order without executing them.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    plan = build_plan(live=bool(args.live))
    return run_plan(plan, dry_run=bool(args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
