import subprocess
from pathlib import Path

import pytest

from giants import (
    DEFAULT_LOCKFILE,
    GiantSpec,
    check_giant_drift,
    head_sha,
    load_lockfile,
    main,
    select_giants,
    sync_giant,
    validate_spec,
    verify_giant,
)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _make_local_upstream(tmp_path: Path) -> tuple[Path, str, str]:
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _git(upstream, "init", "-q")
    _git(upstream, "config", "user.email", "test@example.com")
    _git(upstream, "config", "user.name", "Test")
    _git(upstream, "config", "uploadpack.allowFilter", "true")
    _git(upstream, "config", "uploadpack.allowAnySHA1InWant", "true")

    (upstream / "tests" / "suite").mkdir(parents=True)
    (upstream / "tests" / "suite" / "test_ok.py").write_text("assert True\n", encoding="utf-8")
    (upstream / "ignored.txt").write_text("not sparse\n", encoding="utf-8")
    _git(upstream, "add", ".")
    _git(upstream, "commit", "-q", "-m", "initial")
    sha1 = _git(upstream, "rev-parse", "HEAD")

    (upstream / "tests" / "suite" / "test_ok.py").write_text("assert 1 == 1\n", encoding="utf-8")
    _git(upstream, "add", ".")
    _git(upstream, "commit", "-q", "-m", "second")
    sha2 = _git(upstream, "rev-parse", "HEAD")
    return upstream, sha1, sha2


def test_real_lockfile_is_valid() -> None:
    specs = load_lockfile(DEFAULT_LOCKFILE)
    names = {s.name for s in specs}
    assert names == {"fastapi_users", "langgraph", "apscheduler", "eventsourcing"}
    for spec in specs:
        assert validate_spec(spec) == []


def test_select_giants_rejects_unknown() -> None:
    specs = load_lockfile(DEFAULT_LOCKFILE)
    assert len(select_giants(specs, "langgraph")) == 1
    with pytest.raises(ValueError, match="unknown giant"):
        select_giants(specs, "nonexistent")


def test_sync_verify_and_check_against_local_git_repo(tmp_path: Path) -> None:
    upstream, sha1, sha2 = _make_local_upstream(tmp_path)
    cache_dir = tmp_path / "cache"
    lockfile = tmp_path / "giants.lock.toml"
    lockfile.write_text(
        f"""
[giants.demo]
repo = "{upstream.as_uri()}"
ref = "HEAD"
commit = "{sha1}"
licence = "MIT"
sparse_paths = ["tests/suite"]
""",
        encoding="utf-8",
    )

    specs = load_lockfile(lockfile)
    assert len(specs) == 1
    spec = specs[0]

    # Before sync, verify reports missing materialization.
    assert any("not materialized" in e for e in verify_giant(spec, cache_dir=cache_dir))

    # Sync materializes only sparse paths at the pinned SHA.
    dest = sync_giant(spec, cache_dir=cache_dir)
    assert head_sha(dest) == sha1
    assert (dest / "tests" / "suite" / "test_ok.py").exists()
    assert not (dest / "ignored.txt").exists()
    assert verify_giant(spec, cache_dir=cache_dir) == []

    # Re-syncing is a fast idempotent no-op.
    assert sync_giant(spec, cache_dir=cache_dir) == dest

    # Drift check detects that upstream HEAD moved to sha2.
    drift = check_giant_drift(spec)
    assert drift.drifted is True
    assert drift.pinned == sha1
    assert drift.upstream == sha2

    # CLI subcommands return expected exit codes.
    assert main(["--lockfile", str(lockfile), "--cache-dir", str(cache_dir), "verify"]) == 0
    assert main(["--lockfile", str(lockfile), "--cache-dir", str(cache_dir), "check"]) == 1


def test_validate_spec_reports_bad_fields() -> None:
    bad = GiantSpec(
        name="bad", repo="", ref="HEAD", commit="not-a-sha", licence="", sparse_paths=()
    )
    errs = validate_spec(bad)
    assert len(errs) == 4
