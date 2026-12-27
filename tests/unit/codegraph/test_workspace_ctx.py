"""Unit tests for workspace auto-detection and CLI `drop-workspace` validation."""

import importlib
import io
from pathlib import Path
from typing import Any

import pytest

import pgdorm.codegraph as cg

_cli: Any = importlib.import_module("pgdorm.codegraph._cli._app")

pytestmark = pytest.mark.unit


def _make_jj_workspace(tmp_path: Path, *, relative: bool = True) -> tuple[Path, Path]:
    base_repo = tmp_path / "pgdorm"
    jj_repo = base_repo / ".jj" / "repo"
    jj_repo.mkdir(parents=True)
    ws = tmp_path / "ws-alpha"
    (ws / ".jj").mkdir(parents=True)
    target = "../../pgdorm/.jj/repo" if relative else str(jj_repo)
    (ws / ".jj" / "repo").write_text(target, encoding="utf-8")
    return base_repo, ws


def _make_git_worktree(tmp_path: Path, *, relative: bool = False) -> tuple[Path, Path]:
    base_repo = tmp_path / "pgdorm"
    gitdir = base_repo / ".git" / "worktrees" / "feat-wt"
    gitdir.mkdir(parents=True)
    ws = tmp_path / "feat-wt"
    ws.mkdir()
    target = "../pgdorm/.git/worktrees/feat-wt" if relative else str(gitdir)
    (ws / ".git").write_text(f"gitdir: {target}\n", encoding="utf-8")
    return base_repo, ws


def test_detect_workspace_context_standalone_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(cg.ENV_WORKSPACE_VAR, raising=False)
    repo = tmp_path / "my_repo"
    repo.mkdir()
    assert cg.detect_workspace_context(repo) == ("my_repo", cg.BASE_WORKSPACE)

    monkeypatch.setenv(cg.ENV_WORKSPACE_VAR, "   ")
    assert cg.detect_workspace_context(repo) == ("my_repo", cg.BASE_WORKSPACE)

    monkeypatch.setenv(cg.ENV_WORKSPACE_VAR, " custom-ws ")
    assert cg.detect_workspace_context(repo) == ("my_repo", "custom-ws")


def test_detect_workspace_context_jj_and_git_pointers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(cg.ENV_WORKSPACE_VAR, raising=False)

    jj_rel_root = tmp_path / "jj_rel"
    base_jj, ws_jj = _make_jj_workspace(jj_rel_root, relative=True)
    assert cg.detect_workspace_context(ws_jj) == (base_jj.name, ws_jj.name)

    jj_abs_root = tmp_path / "jj_abs"
    base_jj_abs, ws_jj_abs = _make_jj_workspace(jj_abs_root, relative=False)
    assert cg.detect_workspace_context(ws_jj_abs) == (base_jj_abs.name, ws_jj_abs.name)

    git_root = tmp_path / "git_abs"
    base_git, ws_git = _make_git_worktree(git_root, relative=False)
    assert cg.detect_workspace_context(ws_git) == (base_git.name, ws_git.name)

    git_rel_root = tmp_path / "git_rel"
    base_git_rel, ws_git_rel = _make_git_worktree(git_rel_root, relative=True)
    assert cg.detect_workspace_context(ws_git_rel) == (base_git_rel.name, ws_git_rel.name)

    monkeypatch.setenv(cg.ENV_WORKSPACE_VAR, "override-ws")
    assert cg.detect_workspace_context(ws_jj) == (base_jj.name, "override-ws")
    assert cg.detect_workspace_context(ws_git) == (base_git.name, "override-ws")


def test_detect_workspace_context_malformed_pointers_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(cg.ENV_WORKSPACE_VAR, raising=False)

    empty_jj = tmp_path / "empty_jj"
    (empty_jj / ".jj").mkdir(parents=True)
    (empty_jj / ".jj" / "repo").write_text("  \n", encoding="utf-8")
    assert cg.detect_workspace_context(empty_jj) == ("empty_jj", cg.BASE_WORKSPACE)

    bad_jj = tmp_path / "bad_jj"
    (bad_jj / ".jj").mkdir(parents=True)
    other_dir = tmp_path / "not_jj_repo"
    other_dir.mkdir()
    (bad_jj / ".jj" / "repo").write_text(str(other_dir), encoding="utf-8")
    assert cg.detect_workspace_context(bad_jj) == ("bad_jj", cg.BASE_WORKSPACE)

    bad_git_prefix = tmp_path / "bad_git_prefix"
    bad_git_prefix.mkdir()
    (bad_git_prefix / ".git").write_text("not-a-gitdir-file\n", encoding="utf-8")
    assert cg.detect_workspace_context(bad_git_prefix) == ("bad_git_prefix", cg.BASE_WORKSPACE)

    empty_gitdir = tmp_path / "empty_gitdir"
    empty_gitdir.mkdir()
    (empty_gitdir / ".git").write_text("gitdir:   \n", encoding="utf-8")
    assert cg.detect_workspace_context(empty_gitdir) == ("empty_gitdir", cg.BASE_WORKSPACE)

    non_wt_git = tmp_path / "non_wt_git"
    non_wt_git.mkdir()
    (non_wt_git / ".git").write_text(f"gitdir: {other_dir}\n", encoding="utf-8")
    assert cg.detect_workspace_context(non_wt_git) == ("non_wt_git", cg.BASE_WORKSPACE)


async def test_cli_drop_workspace_guards_main_and_missing_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(cg.ENV_DSN_VAR, raising=False)
    out = io.StringIO()
    err = io.StringIO()
    rc_main = await _cli.run_cli(["drop-workspace", "main"], out_stream=out, err_stream=err)
    assert rc_main == 1
    assert "Cannot drop base workspace 'main'" in err.getvalue()

    err_dsn = io.StringIO()
    rc_dsn = await _cli.run_cli(["drop-workspace", "feat"], out_stream=out, err_stream=err_dsn)
    assert rc_dsn == 1
    assert cg.ENV_DSN_VAR in err_dsn.getvalue()


async def test_overlay_entity_counts_sum_base_and_telemetry_commits_in_1_rtt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager

    overlay_mod: Any = importlib.import_module("pgdorm.codegraph._query._overlay")
    tel_mod: Any = importlib.import_module("pgdorm.codegraph._sync._telemetry")

    # 1. _count_ws_entities sums overlay + unmasked base counts for files, nodes, and edges
    class _CountHandle:
        def __init__(self, n: int) -> None:
            self._n = n

        def one(self) -> tuple[int]:
            return (self._n,)

    class _CountPipe:
        def __init__(self) -> None:
            self._vals = [1, 2, 3, 10, 20, 30]

        def add(self, _q: object) -> _CountHandle:
            return _CountHandle(self._vals.pop(0))

    class _CountPool:
        @asynccontextmanager
        async def pipeline(self) -> AsyncGenerator[_CountPipe]:
            yield _CountPipe()

    ws_ov = overlay_mod.ResolvedWorkspace(
        repo_id=1,
        ws_id=2,
        base_ws_id=1,
        repo_key="demo",
        workspace="feat",
        root_path="/repo",
        is_base=False,
        fallback_to_base=False,
        overlay_paths=frozenset({"python/a.py"}),
        tombstones=frozenset(),
    )
    assert await overlay_mod._count_ws_entities(_CountPool(), ws_ov) == (11, 22, 33)

    # 2. ingest_sql_coverage opens tx.pipeline(commit=True) for 1-RTT fused COMMIT
    commit_flags: list[bool] = []

    class _RecPipe:
        def add(self, _q: object) -> None:
            return None

    class _RecTx:
        @asynccontextmanager
        async def pipeline(self, *, commit: bool = False) -> AsyncGenerator[_RecPipe]:
            commit_flags.append(commit)
            yield _RecPipe()

    class _RecPool:
        @asynccontextmanager
        async def transaction(self) -> AsyncGenerator[_RecTx]:
            yield _RecTx()

    async def _fake_ws_ids(*_a: object, **_kw: object) -> tuple[int, int | None]:
        return (1, None)

    async def _fake_spans(*_a: object, **_kw: object) -> tuple[dict[str, object], dict[str, str]]:
        return ({}, {})

    monkeypatch.setattr(tel_mod, "_resolve_ws_ids", _fake_ws_ids)
    monkeypatch.setattr(tel_mod, "_load_effective_spans_and_tables", _fake_spans)
    stats = await tel_mod.ingest_sql_coverage(
        _RecPool(), {"queries": []}, repo_key="demo", workspace="main"
    )
    assert stats == cg.TelemetryStats(sql_shapes_upserted=0, sql_edges_written=0)
    assert commit_flags == [True]
