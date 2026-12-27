"""Opt-in Python 3.15 Tachyon (`profiling.sampling`, PEP 799) profiling helper.

Profiles either a built-in `bench` workload (against `--dsn` or a disposable PG 18 container)
or any user Python script/module with `pgdorm`-friendly defaults (`--native`, `--mode`,
`--async-aware`, `--opcodes`, flamegraph/heatmap/diff-flamegraph outputs).

Examples:
    # Profile pgdorm's bulk_read_oltp workload into an interactive flamegraph:
    uv run --no-sync python -m bench.profile --orm pgdorm --scenario bulk_read_oltp \\
        --format flamegraph -o /tmp/pgdorm-read.html

    # Profile any user script with native C/libpq frames & GIL contention mode:
    uv run --no-sync python -m bench.profile --mode gil --format heatmap \\
        -o /tmp/app-heatmap -- my_service.py

Note:
    On macOS, out-of-process sampling requires elevated permissions (`sudo -E`) unless
    your Python binary carries the `com.apple.security.cs.debugger` entitlement.
    Use `--dry-run` to inspect or copy the exact `profiling.sampling` command.
"""

import shlex
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import typer

from bench.adapters import ADAPTER_ORDER
from bench.worker import ALL_SCENARIOS

type FormatKind = Literal[
    "pstats",
    "flamegraph",
    "heatmap",
    "collapsed",
    "gecko",
    "jsonl",
    "binary",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class TachyonOptions:
    python: str = sys.executable
    is_module: bool = False
    mode: str = "cpu"
    rate: str = "2khz"
    fmt: FormatKind = "flamegraph"
    output: str | None = None
    diff_baseline: str | None = None
    native: bool = True
    async_aware: bool = False
    opcodes: bool = False
    all_threads: bool = False
    live: bool = False


def build_tachyon_command(
    target_args: Sequence[str],
    opts: TachyonOptions | None = None,
) -> list[str]:
    """Build the `python -m profiling.sampling run ...` command line."""
    cfg = opts or TachyonOptions()
    cmd: list[str] = [cfg.python, "-m", "profiling.sampling", "run", "-r", cfg.rate]
    if cfg.live:
        cmd.append("--live")
    if cfg.native:
        cmd.append("--native")
    if cfg.opcodes:
        cmd.append("--opcodes")
    if cfg.all_threads:
        cmd.append("--all-threads")
    if cfg.async_aware:
        cmd.append("--async-aware")
    else:
        cmd.extend(["--mode", cfg.mode])

    if cfg.diff_baseline is not None:
        cmd.extend(["--diff-flamegraph", cfg.diff_baseline])
    elif not cfg.live:
        cmd.append(f"--{cfg.fmt}")

    if cfg.output is not None:
        cmd.extend(["-o", cfg.output])
    if cfg.is_module:
        cmd.append("-m")
    cmd.extend(target_args)
    return cmd


def _run_tachyon(cmd: list[str], *, dry_run: bool) -> int:
    quoted = shlex.join(cmd)
    if dry_run:
        print(quoted)
        return 0
    print(f"[tachyon] {quoted}", file=sys.stderr)
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0 and sys.platform == "darwin":
        print(
            "\n[tachyon] Tip: on macOS, out-of-process sampling requires elevated privileges.\n"
            f"Run with: sudo -E {quoted}",
            file=sys.stderr,
        )
    return res.returncode


@dataclass(frozen=True, kw_only=True, slots=True)
class _ProfileOptions:
    orm: str = "pgdorm"
    scenario: str = "bulk_read_oltp"
    scale: Literal["quick", "full"] = "quick"
    dsn: str | None = None
    mode: Literal["wall", "cpu", "gil", "exception"] = "cpu"
    rate: str = "2khz"
    fmt: FormatKind = "flamegraph"
    output: str | None = None
    diff_flamegraph: str | None = None
    no_native: bool = False
    async_aware: bool = False
    opcodes: bool = False
    all_threads: bool = False
    live: bool = False
    dry_run: bool = False

    def to_tachyon_options(self, *, is_module: bool) -> TachyonOptions:
        return TachyonOptions(
            is_module=is_module,
            mode=self.mode,
            rate=self.rate,
            fmt=self.fmt,
            output=self.output,
            diff_baseline=self.diff_flamegraph,
            native=not self.no_native,
            async_aware=self.async_aware,
            opcodes=self.opcodes,
            all_threads=self.all_threads,
            live=self.live,
        )


def _execute_profile(target: Sequence[str], opts: _ProfileOptions) -> int:
    if opts.orm not in ADAPTER_ORDER:
        print(
            f"Error: invalid --orm {opts.orm!r} (expected one of {ADAPTER_ORDER}).", file=sys.stderr
        )
        return 2
    if opts.scenario not in ALL_SCENARIOS:
        print(
            f"Error: invalid --scenario {opts.scenario!r} (expected one of {ALL_SCENARIOS}).",
            file=sys.stderr,
        )
        return 2

    if target:
        cmd = build_tachyon_command(list(target), opts.to_tachyon_options(is_module=False))
        return _run_tachyon(cmd, dry_run=opts.dry_run)

    with tempfile.TemporaryDirectory(prefix="pgdorm-tachyon-") as tmp_dir:
        out_json = str(Path(tmp_dir) / "worker.json")
        if opts.dsn or opts.dry_run:
            dsn = opts.dsn or "postgresql://postgres:postgres@127.0.0.1:5432/postgres"
            worker_args = [
                "bench.worker",
                "--adapter",
                opts.orm,
                "--dsn",
                dsn,
                "--scale",
                opts.scale,
                "--scenarios",
                opts.scenario,
                "--out",
                out_json,
            ]
            cmd = build_tachyon_command(worker_args, opts.to_tachyon_options(is_module=True))
            return _run_tachyon(cmd, dry_run=opts.dry_run)

        from bench.run import _ensure_rls_role
        from pgdorm.testing import postgres_container

        with postgres_container() as pg_box:
            dsn = pg_box.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
            _ensure_rls_role(dsn)
            worker_args = [
                "bench.worker",
                "--adapter",
                opts.orm,
                "--dsn",
                dsn,
                "--scale",
                opts.scale,
                "--scenarios",
                opts.scenario,
                "--out",
                out_json,
            ]
            cmd = build_tachyon_command(worker_args, opts.to_tachyon_options(is_module=True))
            return _run_tachyon(cmd, dry_run=False)


_APP = typer.Typer(
    name="python -m bench.profile",
    help="Profile a pgdorm benchmark workload or user script with Python 3.15 Tachyon.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def _run_cli(
    ctx: typer.Context,
    *,
    orm: Annotated[
        str,
        typer.Option(
            "--orm",
            help="ORM adapter to profile when no custom script target is passed (default: pgdorm).",
        ),
    ] = "pgdorm",
    scenario: Annotated[
        str,
        typer.Option("--scenario", help="Benchmark scenario to profile (default: bulk_read_oltp)."),
    ] = "bulk_read_oltp",
    scale: Annotated[
        Literal["quick", "full"],
        typer.Option("--scale", help="Dataset scale for benchmark profiling (default: quick)."),
    ] = "quick",
    dsn: Annotated[
        str | None,
        typer.Option(
            "--dsn",
            help="Existing PostgreSQL 18+ DSN (spawns a disposable PG container if omitted).",
        ),
    ] = None,
    mode: Annotated[
        Literal["wall", "cpu", "gil", "exception"],
        typer.Option(
            "--mode", help="Tachyon sampling mode (default: cpu; ignored with --async-aware)."
        ),
    ] = "cpu",
    rate: Annotated[
        str,
        typer.Option("--rate", help="Sampling frequency passed to Tachyon -r (default: 2khz)."),
    ] = "2khz",
    fmt: Annotated[
        FormatKind,
        typer.Option("--format", help="Output visualization format (default: flamegraph)."),
    ] = "flamegraph",
    output: Annotated[
        str | None,
        typer.Option(
            "-o",
            "--output",
            help="Output path (file or heatmap directory; auto-generated by Tachyon if omitted).",
        ),
    ] = None,
    diff_flamegraph: Annotated[
        str | None,
        typer.Option(
            "--diff-flamegraph",
            help=(
                "Path to a baseline Tachyon --binary profile to generate a differential flamegraph."
            ),
        ),
    ] = None,
    no_native: Annotated[
        bool,
        typer.Option("--no-native", help="Disable synthetic <native> C boundary frames."),
    ] = False,
    async_aware: Annotated[
        bool,
        typer.Option(
            "--async-aware", help="Reconstruct asyncio call stacks across await boundaries."
        ),
    ] = False,
    opcodes: Annotated[
        bool,
        typer.Option("--opcodes", help="Include CPython 3.15 bytecode specialization opcodes."),
    ] = False,
    all_threads: Annotated[
        bool,
        typer.Option(
            "--all-threads",
            help="Sample all threads (useful with free-threaded Python 3.15t).",
        ),
    ] = False,
    live: Annotated[
        bool,
        typer.Option("--live", help="Open Tachyon's interactive TUI instead of writing a file."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print the exact Tachyon command without executing it."),
    ] = False,
) -> None:
    opts = _ProfileOptions(
        orm=orm,
        scenario=scenario,
        scale=scale,
        dsn=dsn,
        mode=mode,
        rate=rate,
        fmt=fmt,
        output=output,
        diff_flamegraph=diff_flamegraph,
        no_native=no_native,
        async_aware=async_aware,
        opcodes=opcodes,
        all_threads=all_threads,
        live=live,
        dry_run=dry_run,
    )
    rc = _execute_profile(list(ctx.args), opts)
    if rc != 0:
        raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
