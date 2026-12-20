"""Zero-subprocess repository key and workspace overlay auto-detection."""

import os
from dataclasses import dataclass
from pathlib import Path

BASE_WORKSPACE = "main"
ENV_WORKSPACE_VAR = "PGDORM_CODEGRAPH_WORKSPACE"


@dataclass(frozen=True, kw_only=True, slots=True)
class WorkspaceScope:
    """Repository key and workspace selector for codegraph sync and queries."""

    repo_key: str
    workspace: str = BASE_WORKSPACE


def _detect_jj_base_repo(resolved: Path) -> Path | None:
    repo_pointer = resolved / ".jj" / "repo"
    if not repo_pointer.is_file():
        return None
    raw_target = repo_pointer.read_text(encoding="utf-8").strip()
    if not raw_target:
        return None
    pointer = (resolved / ".jj" / raw_target).resolve()
    if pointer.is_dir() and pointer.name == "repo" and pointer.parent.name == ".jj":
        return pointer.parent.parent
    return None


def _detect_git_worktree_base(resolved: Path) -> Path | None:
    git_pointer = resolved / ".git"
    if not git_pointer.is_file():
        return None
    content = git_pointer.read_text(encoding="utf-8").strip()
    if not content.startswith("gitdir:"):
        return None
    raw_target = content.removeprefix("gitdir:").strip()
    if not raw_target:
        return None
    gitdir = (resolved / raw_target).resolve()
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
        return gitdir.parent.parent.parent
    return None


def detect_workspace_context(root: Path) -> tuple[str, str]:
    """Infer `(repo_key, workspace)` from Jujutsu/Git pointers and env override."""
    resolved = root.resolve()
    env_ws = os.environ.get(ENV_WORKSPACE_VAR, "").strip() or None
    base_repo = _detect_jj_base_repo(resolved) or _detect_git_worktree_base(resolved)
    if base_repo is not None:
        return base_repo.name, env_ws or resolved.name
    return resolved.name, env_ws or BASE_WORKSPACE
