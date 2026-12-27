"""Unified diff hunk parser and VCS (`jj`/`git`) diff runner for line-scoped `affected`."""

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")


@dataclass(frozen=True, kw_only=True, slots=True)
class DiffSpecResult:
    spans: tuple[str, ...]
    diff_range: str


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


def _jj_diff_cmd(
    *, rev: str | None, from_rev: str | None, to_rev: str | None, stack: bool
) -> tuple[list[str], str]:
    base = ["jj", "--no-pager", "diff", "--git", "--context=0"]
    if stack:
        f_rev, t_rev = from_rev or "trunk()", to_rev or "@"
        return [*base, "--from", f_rev, "--to", t_rev], f"{f_rev}..{t_rev}"
    if from_rev or to_rev:
        f_rev, t_rev = from_rev or "@-", to_rev or "@"
        return [*base, "--from", f_rev, "--to", t_rev], f"{f_rev}..{t_rev}"
    if rev:
        return [*base, "-r", rev], rev
    return base, "@"


def _git_diff_cmd(
    *, rev: str | None, from_rev: str | None, to_rev: str | None, stack: bool
) -> tuple[list[str], str]:
    base = ["git", "diff", "-U0"]
    if stack:
        f_rev, t_rev = from_rev or "main", to_rev or "HEAD"
        return [*base, f"{f_rev}..{t_rev}"], f"{f_rev}..{t_rev}"
    if from_rev and to_rev:
        return [*base, f"{from_rev}..{to_rev}"], f"{from_rev}..{to_rev}"
    if from_rev:
        return [*base, from_rev], f"{from_rev}..WORKTREE"
    if to_rev:
        return [*base, f"HEAD~1..{to_rev}"], f"HEAD~1..{to_rev}"
    if rev:
        return [*base, rev], rev
    return base, "HEAD"


def detect_vcs_diff_command(
    root: Path,
    *,
    rev: str | None = None,
    from_rev: str | None = None,
    to_rev: str | None = None,
    stack: bool = False,
) -> list[str]:
    if (Path(root) / ".jj").exists():
        return _jj_diff_cmd(rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack)[0]
    return _git_diff_cmd(rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack)[0]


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


def collect_diff_result(
    root: Path,
    *,
    rev: str | None = None,
    from_rev: str | None = None,
    to_rev: str | None = None,
    stack: bool = False,
    runner: Callable[..., str] | None = None,
) -> DiffSpecResult:
    resolved = Path(root)
    is_jj = (resolved / ".jj").exists()
    argv, diff_range = (
        _jj_diff_cmd(rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack)
        if is_jj
        else _git_diff_cmd(rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack)
    )
    exec_fn = runner or _default_diff_runner
    if not is_jj and stack and from_rev is None:
        try:
            spans = parse_unified_diff_spans(exec_fn(argv, cwd=resolved))
        except ValueError:
            fb_argv = ["git", "diff", "-U0", f"HEAD~1..{to_rev or 'HEAD'}"]
            spans = parse_unified_diff_spans(exec_fn(fb_argv, cwd=resolved))
            diff_range = f"HEAD~1..{to_rev or 'HEAD'}"
        return DiffSpecResult(spans=spans, diff_range=diff_range)

    spans = parse_unified_diff_spans(exec_fn(argv, cwd=resolved))
    if is_jj and not spans and not rev and not from_rev and not to_rev and not stack:
        fb_argv = ["jj", "--no-pager", "diff", "--git", "--context=0", "-r", "@-"]
        try:
            fb_spans = parse_unified_diff_spans(exec_fn(fb_argv, cwd=resolved))
        except ValueError:
            return DiffSpecResult(spans=(), diff_range=diff_range)
        if fb_spans:
            return DiffSpecResult(spans=fb_spans, diff_range="@-")
    return DiffSpecResult(spans=spans, diff_range=diff_range)


def collect_diff_spans(
    root: Path,
    *,
    rev: str | None = None,
    from_rev: str | None = None,
    to_rev: str | None = None,
    stack: bool = False,
    runner: Callable[..., str] | None = None,
) -> tuple[str, ...]:
    return collect_diff_result(
        root, rev=rev, from_rev=from_rev, to_rev=to_rev, stack=stack, runner=runner
    ).spans
