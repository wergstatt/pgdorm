"""Unified diff hunk parser and VCS (`jj`/`git`) diff runner for line-scoped `affected`."""

import re
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


def _strip_diff_path(raw: str) -> str:
    cleaned = raw.strip().split("\t", maxsplit=1)[0]
    return cleaned[2:] if cleaned.startswith(("a/", "b/")) else cleaned


def _format_hunk_token(match: re.Match[str]) -> str:
    start = max(1, int(match.group("start")))
    count = int(match.group("count")) if match.group("count") is not None else 1
    if count == 0:
        return f"~{start}"
    return f"{start}" if count == 1 else f"{start}-{start + count - 1}"


def _parse_plus_header(raw: str, old_path: str | None, deleted: set[str]) -> str | None:
    if raw == "/dev/null":
        if old_path:
            deleted.add(old_path)
        return None
    return _strip_diff_path(raw)


def parse_unified_diff_spans(diff_text: str) -> tuple[str, ...]:
    tokens_by_file: dict[str, list[str]] = {}
    deleted: set[str] = set()
    old_path: str | None = None
    cur_path: str | None = None

    for line in diff_text.splitlines():
        if line.startswith("--- "):
            raw = line[4:].strip()
            old_path = None if raw == "/dev/null" else _strip_diff_path(raw)
            cur_path = None
        elif line.startswith("+++ "):
            cur_path = _parse_plus_header(line[4:].strip(), old_path, deleted)
        elif cur_path is not None and (m := _HUNK_RE.match(line)) is not None:
            tokens_by_file.setdefault(cur_path, []).append(_format_hunk_token(m))

    return tuple(
        path if path in deleted else f"{path}:{','.join(dict.fromkeys(tokens_by_file[path]))}"
        for path in sorted(deleted | set(tokens_by_file))
    )


def detect_vcs_diff_command(root: Path, *, rev: str | None = None) -> list[str]:
    if (Path(root) / ".jj").exists():
        cmd = ["jj", "--no-pager", "diff", "--git", "--context=0"]
        return [*cmd, "-r", rev] if rev else cmd
    cmd = ["git", "diff", "-U0"]
    return [*cmd, rev] if rev else cmd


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
    runner: Callable[..., str] | None = None,
) -> tuple[str, ...]:
    resolved = Path(root)
    argv = detect_vcs_diff_command(resolved, rev=rev)
    exec_fn = runner or _default_diff_runner
    return parse_unified_diff_spans(exec_fn(argv, cwd=resolved))
