"""Shared text-mode subprocess helpers for allowlisted VCS and packaging CLIs."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_git(
    args: Sequence[str],
    *,
    cwd: Path = REPO_ROOT,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=check)


def run_jj(
    args: Sequence[str],
    *,
    cwd: Path = REPO_ROOT,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["jj", *args], cwd=cwd, text=True, capture_output=True, check=check)


def run_uv(
    args: Sequence[str],
    *,
    cwd: Path = REPO_ROOT,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["uv", *args], cwd=cwd, text=True, capture_output=True, check=check)
