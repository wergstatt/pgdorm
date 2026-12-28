"""Manage isolated Jujutsu workspaces under `/tmp/pgdorm-ws`.

Usage:
    uv run --no-sync python tools/ws.py add my-ws [-r @]
    uv run --no-sync python tools/ws.py list
    uv run --no-sync python tools/ws.py clean [my-ws]
"""

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from subproc import REPO_ROOT, run_jj

type JjRunner = Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]]

DEFAULT_WS_BASE = Path("/tmp/pgdorm-ws")  # noqa: S108

app = typer.Typer(
    name="ws.py",
    help="Create, list, and clean isolated Jujutsu workspaces.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@dataclass(frozen=True, kw_only=True, slots=True)
class CleanResult:
    removed: tuple[str, ...]
    forgotten_errors: tuple[str, ...]


def _default_jj_runner(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return run_jj(args, cwd=cwd)


def _validate_ws_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"Invalid workspace name {name!r}: expected a single directory name.")
    return cleaned


def add_workspace(
    name: str,
    *,
    rev: str = "@",
    base: Path = DEFAULT_WS_BASE,
    jj_root: Path = REPO_ROOT,
    runner: JjRunner | None = None,
) -> Path:
    """Create an isolated jj workspace under `base / name` and return its resolved path."""
    valid_name = _validate_ws_name(name)
    base.mkdir(parents=True, exist_ok=True)
    target = base / valid_name
    exec_jj = runner or _default_jj_runner
    proc = exec_jj(
        ["--no-pager", "workspace", "add", "--name", valid_name, "-r", rev, str(target)],
        jj_root,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"jj workspace add failed (exit {proc.returncode}): {detail}")
    return target.resolve()


def list_workspaces(
    *,
    jj_root: Path = REPO_ROOT,
    runner: JjRunner | None = None,
) -> str:
    """Return formatted output from `jj --no-pager workspace list`."""
    exec_jj = runner or _default_jj_runner
    proc = exec_jj(["--no-pager", "workspace", "list"], jj_root)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"jj workspace list failed (exit {proc.returncode}): {detail}")
    return proc.stdout


def _forget_and_remove(name: str, target: Path, jj_root: Path, exec_jj: JjRunner) -> str | None:
    proc = exec_jj(["--no-pager", "workspace", "forget", name], jj_root)
    forget_err: str | None = None
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        forget_err = f"{name}: {detail or f'exit {proc.returncode}'}"
    if target.exists():
        shutil.rmtree(target)
    return forget_err


def clean_workspaces(
    name: str | None = None,
    *,
    base: Path = DEFAULT_WS_BASE,
    jj_root: Path = REPO_ROOT,
    runner: JjRunner | None = None,
) -> CleanResult:
    """Forget and delete one workspace under `base`, or all workspaces under `base`."""
    exec_jj = runner or _default_jj_runner
    if name is not None:
        valid_name = _validate_ws_name(name)
        targets = [(valid_name, base / valid_name)]
    elif base.is_dir():
        targets = [(entry.name, entry) for entry in sorted(base.iterdir()) if entry.is_dir()]
    else:
        targets = []

    removed: list[str] = []
    errors: list[str] = []
    for ws_name, ws_path in targets:
        err = _forget_and_remove(ws_name, ws_path, jj_root, exec_jj)
        if err is not None:
            errors.append(err)
        removed.append(ws_name)
    return CleanResult(removed=tuple(removed), forgotten_errors=tuple(errors))


@app.command(name="add", help="Create an isolated jj workspace under /tmp/pgdorm-ws.")
def _cmd_add(
    name: Annotated[str, typer.Argument(help="Workspace name (single directory segment).")],
    *,
    rev: Annotated[
        str,
        typer.Option("-r", "--rev", help="Revision to check out (default: @)."),
    ] = "@",
    base: Annotated[
        Path, typer.Option("--base", help="Parent directory for workspaces.")
    ] = DEFAULT_WS_BASE,
) -> None:
    try:
        target = add_workspace(name, rev=rev, base=base)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"Workspace add failed: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    print(f"Created {target}")


@app.command(name="list", help="List Jujutsu workspaces.")
def _cmd_list() -> None:
    try:
        out = list_workspaces()
    except RuntimeError as exc:
        print(f"Workspace list failed: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    print(out, end="" if out.endswith("\n") else "\n")


@app.command(name="clean", help="Forget and remove one or all workspaces under /tmp/pgdorm-ws.")
def _cmd_clean(
    name: Annotated[
        str | None,
        typer.Argument(help="Workspace name to clean (omit to clean all under base)."),
    ] = None,
    *,
    base: Annotated[
        Path, typer.Option("--base", help="Parent directory for workspaces.")
    ] = DEFAULT_WS_BASE,
) -> None:
    try:
        res = clean_workspaces(name, base=base)
    except ValueError as exc:
        print(f"Workspace clean failed: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    if not res.removed:
        print(f"No workspaces found under {base}.")
    else:
        print(f"Cleaned workspace(s): {', '.join(res.removed)}")
    for err in res.forgotten_errors:
        print(f"Warning (jj forget): {err}", file=sys.stderr)
    if res.forgotten_errors:
        raise typer.Exit(1)


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(app)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=app.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
