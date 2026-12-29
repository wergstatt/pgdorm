"""Unified generated-artifact sync entrypoint (`--fast` default / `--live`).

Default `--fast` (~3s, 0 Docker) runs in strict topological order:
  1. `tools/sync.py --starter-only` (regenerates `starter/` from `pgdorm init` template)
  2. `examples/_tools.py gen-erds`
  3. `tools/archmap update`
  4. `tools/docsgen sync`
  5. `pytest tests/architecture/test_readme.py --update-readmes`

`--live` (PG 19) refreshes live PostgreSQL snapshots first, then runs `--fast`:
  1. `pytest tests/docs/test_examples.py --update-examples`
  2. `pytest tests/integration/plans/test_plans.py --snapshot-update`
  3. All `--fast` steps in topological order.
"""

import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from cli_runner import run_typer_app

REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncStep:
    name: str
    cmd: tuple[str, ...]


def sync_starter(root: Path = REPO_ROOT) -> list[Path]:
    """Regenerate `starter/` directly from the single `pgdorm init` template."""
    from pgdorm.migrate._cli._init import scaffold_project  # noqa: PLC0415

    return scaffold_project("dorm", root / "starter", overwrite=True)


def build_plan(*, live: bool = False, python: str = sys.executable) -> tuple[SyncStep, ...]:
    fast_steps: tuple[SyncStep, ...] = (
        SyncStep(name="sync-starter", cmd=(python, "tools/sync.py", "--starter-only")),
        SyncStep(name="gen-erds", cmd=(python, "examples/_tools.py", "gen-erds")),
        SyncStep(name="archmap-update", cmd=(python, "tools/archmap", "update")),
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
    )
    if not live:
        return fast_steps
    live_steps: tuple[SyncStep, ...] = (
        SyncStep(
            name="update-examples",
            cmd=(python, "-m", "pytest", "tests/docs/test_examples.py", "--update-examples"),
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


_APP = typer.Typer(
    name="tools/sync.py",
    help=__doc__,
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    fast: Annotated[
        bool,
        typer.Option("--fast", help="Run fast 0-Docker sync steps only (default)."),
    ] = False,
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Run live PG 19 snapshot updates before the fast sync steps.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Print the planned commands in order without executing them.",
        ),
    ] = False,
    starter_only: Annotated[
        bool,
        typer.Option(
            "--starter-only",
            help="Regenerate starter/ from the single pgdorm init template and exit.",
        ),
    ] = False,
) -> None:
    if starter_only:
        written = sync_starter()
        print(f"Synced {len(written)} starter/ file(s) from pgdorm init template.")
        return
    if fast and live:
        print("Error: --fast and --live are mutually exclusive.", file=sys.stderr)
        raise typer.Exit(2)
    plan = build_plan(live=live)
    rc = run_plan(plan, dry_run=dry_run)
    if rc != 0:
        raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(_APP, argv)


if __name__ == "__main__":
    raise SystemExit(main())
