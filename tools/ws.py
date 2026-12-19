"""Manage isolated Jujutsu workspaces seeded with CodeGraph and compiled extensions.

Usage:
    uv run --no-sync python tools/ws.py add my-ws [-r @]
    uv run --no-sync python tools/ws.py seed [--target .] [--source /path/to/repo]
    uv run --no-sync python tools/ws.py list
    uv run --no-sync python tools/ws.py clean [my-ws]
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from subproc import REPO_ROOT, run_jj

type JjRunner = Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]]
type SyncRunner = Callable[[Path, Path], subprocess.CompletedProcess[str]]
type CgDropRunner = Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]]

DEFAULT_SOURCE = Path("/Users/jawerg/wergstatt/pgdorm")
DEFAULT_WS_BASE = Path("/tmp/pgdorm-ws")  # noqa: S108
_CODEGRAPH_DB_REL = Path(".codegraph") / "codegraph.db"
_EXT_DIR_REL = Path("python") / "pgdorm"
_EXT_GLOB = "_pgdorm*.so"
_CG_DSN_ENV = "PGDORM_CODEGRAPH_DSN"

app = App(
    name="ws.py",
    help="Create, seed, list, and clean isolated Jujutsu workspaces.",
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SeedResult:
    target: Path
    source: Path
    copied_db: bool
    copied_extensions: tuple[str, ...]
    synced_codegraph: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class CleanResult:
    removed: tuple[str, ...]
    forgotten_errors: tuple[str, ...]
    cg_warnings: tuple[str, ...] = ()


def _default_jj_runner(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return run_jj(args, cwd=cwd)


def find_codegraph_bin() -> Path | None:
    """Locate the `codegraph` CLI on PATH or under `~/.local/bin`."""
    found = shutil.which("codegraph")
    if found:
        return Path(found)
    local_bin = Path.home() / ".local" / "bin" / "codegraph"
    return local_bin if local_bin.is_file() else None


def _default_sync_runner(codegraph_bin: Path, target: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(codegraph_bin), "sync", str(target)],
        cwd=target,
        text=True,
        capture_output=True,
        check=False,
    )


def _validate_ws_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"Invalid workspace name {name!r}: expected a single directory name.")
    return cleaned


def _copy_if_different(src: Path, dst: Path) -> bool:
    if not src.is_file():
        return False
    if src.resolve() == dst.resolve():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def _copy_extensions(src_dir: Path, dst_dir: Path) -> tuple[str, ...]:
    if not src_dir.is_dir():
        return ()
    copied: list[str] = []
    for ext in sorted(src_dir.glob(_EXT_GLOB)):
        if _copy_if_different(ext, dst_dir / ext.name):
            copied.append(ext.name)
    return tuple(copied)


def _maybe_sync_codegraph(
    target: Path,
    *,
    codegraph_bin: Path | None,
    sync_runner: SyncRunner | None,
) -> bool:
    cg_bin = codegraph_bin if codegraph_bin is not None else find_codegraph_bin()
    if cg_bin is None:
        return False
    runner = sync_runner or _default_sync_runner
    proc = runner(cg_bin, target)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"codegraph sync failed (exit {proc.returncode}): {detail}")
    return True


def seed_workspace(
    *,
    target: Path,
    source: Path = DEFAULT_SOURCE,
    sync_codegraph: bool = True,
    codegraph_bin: Path | None = None,
    sync_runner: SyncRunner | None = None,
) -> SeedResult:
    """Copy `.codegraph/codegraph.db` and `_pgdorm*.so` into `target`, then sync CodeGraph."""
    resolved_target = target.resolve()
    resolved_source = source.resolve()
    if not resolved_target.is_dir():
        raise FileNotFoundError(f"Target workspace directory does not exist: {resolved_target}")

    copied_db = _copy_if_different(
        resolved_source / _CODEGRAPH_DB_REL,
        resolved_target / _CODEGRAPH_DB_REL,
    )
    copied_exts = _copy_extensions(resolved_source / _EXT_DIR_REL, resolved_target / _EXT_DIR_REL)
    synced = (
        _maybe_sync_codegraph(resolved_target, codegraph_bin=codegraph_bin, sync_runner=sync_runner)
        if sync_codegraph
        else False
    )

    return SeedResult(
        target=resolved_target,
        source=resolved_source,
        copied_db=copied_db,
        copied_extensions=copied_exts,
        synced_codegraph=synced,
    )


def add_workspace(
    name: str,
    *,
    rev: str = "@",
    base: Path = DEFAULT_WS_BASE,
    source: Path = DEFAULT_SOURCE,
    jj_root: Path = REPO_ROOT,
    sync_codegraph: bool = True,
    runner: JjRunner | None = None,
) -> SeedResult:
    """Create an isolated jj workspace under `base / name` and seed it."""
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
    return seed_workspace(target=target, source=source, sync_codegraph=sync_codegraph)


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


def find_pgdorm_codegraph_bin(jj_root: Path) -> Path | None:
    """Locate `pgdorm-codegraph` in `<jj_root>/.venv/bin` or on `PATH`."""
    venv_bin = jj_root / ".venv" / "bin" / "pgdorm-codegraph"
    if venv_bin.is_file():
        return venv_bin
    found = shutil.which("pgdorm-codegraph")
    return Path(found) if found else None


def _default_cg_drop_runner(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, text=True, capture_output=True, check=False)


def _maybe_drop_codegraph_workspace(
    ws_name: str,
    jj_root: Path,
    *,
    cg_drop_runner: CgDropRunner | None,
) -> str | None:
    if not os.environ.get(_CG_DSN_ENV, "").strip():
        return None
    cg_bin = find_pgdorm_codegraph_bin(jj_root)
    if cg_bin is None:
        return None
    exec_cg = cg_drop_runner or _default_cg_drop_runner
    cmd = [str(cg_bin), "drop-workspace", ws_name, "--repo-key", jj_root.name]
    try:
        proc = exec_cg(cmd, jj_root)
    except OSError as exc:
        return f"{ws_name}: {exc}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        return f"{ws_name}: {detail or f'exit {proc.returncode}'}"
    return None


def clean_workspaces(
    name: str | None = None,
    *,
    base: Path = DEFAULT_WS_BASE,
    jj_root: Path = REPO_ROOT,
    runner: JjRunner | None = None,
    cg_drop_runner: CgDropRunner | None = None,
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
    cg_warnings: list[str] = []
    for ws_name, ws_path in targets:
        err = _forget_and_remove(ws_name, ws_path, jj_root, exec_jj)
        if err is not None:
            errors.append(err)
        cg_warn = _maybe_drop_codegraph_workspace(ws_name, jj_root, cg_drop_runner=cg_drop_runner)
        if cg_warn is not None:
            cg_warnings.append(cg_warn)
        removed.append(ws_name)
    return CleanResult(
        removed=tuple(removed),
        forgotten_errors=tuple(errors),
        cg_warnings=tuple(cg_warnings),
    )


def _format_seed_summary(res: SeedResult) -> str:
    parts = [
        f"db={'copied' if res.copied_db else 'skipped'}",
        f"ext={len(res.copied_extensions)}",
        f"codegraph_sync={'ok' if res.synced_codegraph else 'skipped'}",
    ]
    return f"Seeded {res.target} ({', '.join(parts)})"


@app.command(name="seed", help="Copy CodeGraph DB and _pgdorm*.so into a workspace.")
def _cmd_seed(
    *,
    target: Annotated[
        Path | None,
        Parameter(help="Target workspace directory (default: current directory)."),
    ] = None,
    source: Annotated[
        Path,
        Parameter(help="Source repository containing pre-seeded DB and extension."),
    ] = DEFAULT_SOURCE,
    sync: Annotated[
        bool,
        Parameter(negative="--no-sync", help="Run `codegraph sync <target>` when installed."),
    ] = True,
) -> int:
    resolved_target = target if target is not None else Path.cwd()
    try:
        res = seed_workspace(target=resolved_target, source=source, sync_codegraph=sync)
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"Seed failed: {exc}", file=sys.stderr)
        return 1
    print(_format_seed_summary(res))
    return 0


@app.command(name="add", help="Create and seed an isolated jj workspace under /tmp/pgdorm-ws.")
def _cmd_add(
    name: Annotated[str, Parameter(help="Workspace name (single directory segment).")],
    *,
    rev: Annotated[
        str,
        Parameter(name=["-r", "--rev"], help="Revision to check out (default: @)."),
    ] = "@",
    base: Annotated[Path, Parameter(help="Parent directory for workspaces.")] = DEFAULT_WS_BASE,
    source: Annotated[
        Path,
        Parameter(help="Source repository to seed DB and extension from."),
    ] = DEFAULT_SOURCE,
) -> int:
    try:
        res = add_workspace(name, rev=rev, base=base, source=source)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"Workspace add failed: {exc}", file=sys.stderr)
        return 1
    print(_format_seed_summary(res))
    return 0


@app.command(name="list", help="List Jujutsu workspaces.")
def _cmd_list() -> int:
    try:
        out = list_workspaces()
    except RuntimeError as exc:
        print(f"Workspace list failed: {exc}", file=sys.stderr)
        return 1
    print(out, end="" if out.endswith("\n") else "\n")
    return 0


@app.command(name="clean", help="Forget and remove one or all workspaces under /tmp/pgdorm-ws.")
def _cmd_clean(
    name: Annotated[
        str | None,
        Parameter(help="Workspace name to clean (omit to clean all under base)."),
    ] = None,
    *,
    base: Annotated[Path, Parameter(help="Parent directory for workspaces.")] = DEFAULT_WS_BASE,
) -> int:
    try:
        res = clean_workspaces(name, base=base)
    except ValueError as exc:
        print(f"Workspace clean failed: {exc}", file=sys.stderr)
        return 1
    if not res.removed:
        print(f"No workspaces found under {base}.")
    else:
        print(f"Cleaned workspace(s): {', '.join(res.removed)}")
    for err in res.forgotten_errors:
        print(f"Warning (jj forget): {err}", file=sys.stderr)
    for warn in res.cg_warnings:
        print(f"Warning (codegraph drop-workspace): {warn}", file=sys.stderr)
    return 1 if res.forgotten_errors else 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = app(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
