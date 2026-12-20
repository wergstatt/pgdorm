"""Unified diff hunk parsing for `pgdorm-codegraph affected --diff`."""

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@")


class DiffRunner(Protocol):
    """Callable executing a VCS diff command and returning stdout text."""

    def __call__(self, argv: Sequence[str], *, cwd: Path) -> str: ...


def _strip_diff_prefix(raw: str) -> str:
    cleaned = raw.strip().split("\t", maxsplit=1)[0]
    if cleaned.startswith(("a/", "b/")):
        return cleaned[2:]
    return cleaned


def _record_hunk(
    path: str,
    new_start: int,
    new_count: int,
    parts_by_file: dict[str, list[str]],
) -> None:
    if new_count == 0:
        anchor = max(1, new_start)
        parts_by_file.setdefault(path, []).append(f"~{anchor}")
        return
    start = max(1, new_start)
    end = start + new_count - 1
    token = f"{start}" if end == start else f"{start}-{end}"
    parts_by_file.setdefault(path, []).append(token)


def _parse_hunk_header(line: str) -> tuple[int, int] | None:
    match = _HUNK_RE.match(line)
    if match is None:
        return None
    count_raw = match.group("new_count")
    return int(match.group("new_start")), int(count_raw) if count_raw is not None else 1


def _build_diff_specs(
    parts_by_file: dict[str, list[str]],
    deleted_files: set[str],
) -> tuple[str, ...]:
    specs: list[str] = []
    for path in sorted(deleted_files | set(parts_by_file)):
        if path in deleted_files:
            specs.append(path)
        else:
            unique_parts = list(dict.fromkeys(parts_by_file[path]))
            specs.append(f"{path}:{','.join(unique_parts)}")
    return tuple(specs)


def _handle_plus_header(raw_line: str, old_path: str | None, deleted_files: set[str]) -> str | None:
    raw = raw_line[4:].strip()
    if raw == "/dev/null":
        if old_path:
            deleted_files.add(old_path)
        return None
    return _strip_diff_prefix(raw)


def parse_unified_diff_spans(diff_text: str) -> tuple[str, ...]:
    """Parse `@@ -a,b +c,d @@` unified diff hunks into `file:span` specs."""
    old_path: str | None = None
    cur_path: str | None = None
    parts_by_file: dict[str, list[str]] = {}
    deleted_files: set[str] = set()

    for line in diff_text.splitlines():
        if line.startswith("--- "):
            raw = line[4:].strip()
            old_path = None if raw == "/dev/null" else _strip_diff_prefix(raw)
            cur_path = None
        elif line.startswith("+++ "):
            cur_path = _handle_plus_header(line, old_path, deleted_files)
        elif cur_path is not None and (hunk := _parse_hunk_header(line)) is not None:
            _record_hunk(cur_path, hunk[0], hunk[1], parts_by_file)

    return _build_diff_specs(parts_by_file, deleted_files)


def detect_vcs_diff_command(root: Path, *, rev: str | None = None) -> list[str]:
    """Choose `jj` when `.jj` exists, otherwise `git`."""
    if (root / ".jj").exists():
        cmd = ["jj", "--no-pager", "diff", "--git", "--context=0"]
        if rev:
            cmd.extend(["-r", rev])
        return cmd
    cmd = ["git", "diff", "-U0"]
    if rev:
        cmd.append(rev)
    return cmd


def _default_diff_runner(argv: Sequence[str], *, cwd: Path) -> str:
    try:
        proc = subprocess.run(  # noqa: S603
            list(argv),
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ValueError(f"Diff command failed: {exc}") from exc
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise ValueError(f"Diff command failed: {detail}")
    return proc.stdout


def collect_diff_spans(
    root: Path,
    *,
    rev: str | None = None,
    runner: DiffRunner | None = None,
) -> tuple[str, ...]:
    """Run VCS diff in `root` and parse changed hunks into `file:span` specs."""
    cmd = detect_vcs_diff_command(root, rev=rev)
    exec_fn = runner if runner is not None else _default_diff_runner
    return parse_unified_diff_spans(exec_fn(cmd, cwd=root))
