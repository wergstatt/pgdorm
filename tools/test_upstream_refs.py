from pathlib import Path

import pytest

import upstream_common
import upstream_git
from upstream_common import git_blob_sha
from upstream_git import GitFiles, git_drift
from upstream_image import ImageDump, image_drift
from upstream_refs import stamp_fresh, verify_all


def test_git_blob_sha_matches_git() -> None:
    # `printf 'hello\n' | git hash-object --stdin`
    assert git_blob_sha(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_vendored_references_match_their_pins() -> None:
    assert verify_all() == []


def test_git_source_drift_detects_changed_and_new_upstream_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upstream_git, "REPO_ROOT", tmp_path)
    case_dir = tmp_path / "cases" / "demo"
    case_dir.mkdir(parents=True)
    sha = "a" * 40
    (case_dir / "source.toml").write_text(
        '[[file]]\nlocal = "schema.sql"\nupstream_path = "sql/schema.sql"\n'
        f'upstream_sha = "{sha}"\n',
        encoding="utf-8",
    )
    src = GitFiles(
        name="demo",
        repo="example/demo",
        ref="main",
        dirs=("sql",),
        files=("sql/schema.sql",),
        title="Demo",
        licence="MIT",
        root="cases/demo",
    )
    upstream = {"sql/schema.sql": sha}
    assert git_drift(src, upstream) == []
    upstream["sql/schema.sql"] = "0" * 40
    upstream["sql/migrations/01_new.sql"] = "1" * 40
    changed = {d.path for d in git_drift(src, upstream)}
    assert changed == {"sql/schema.sql", "sql/migrations/01_new.sql"}


def test_stamp_freshness_window(tmp_path: Path) -> None:
    stamp = tmp_path / "stamp"
    assert not stamp_fresh(1000.0, stamp)
    stamp.write_text("1000.0")
    assert stamp_fresh(1000.0 + 3600, stamp)
    assert not stamp_fresh(1000.0 + 25 * 3600, stamp)


def test_image_drift_detects_moved_tags_and_newer_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(upstream_common, "PROVING_DIR", tmp_path)
    case_dir = tmp_path / "demo"
    case_dir.mkdir(parents=True)
    tag, digest = "1.2.3", "sha256:abc"
    (case_dir / "source.toml").write_text(
        f'tag = "{tag}"\ndigest = "{digest}"\n',
        encoding="utf-8",
    )
    src = ImageDump(
        name="demo",
        registry="dockerhub",
        repo="example/demo",
        tag_pattern=r"1\.\d+\.\d+",
        migrate=("migrate",),
        env_dsn="DATABASE_URL",
        dsn_scheme="postgresql",
        title="Demo",
        licence="MIT",
    )
    assert image_drift(src, {tag: digest}) == []
    moved = image_drift(src, {tag: "sha256:other"})
    assert [d.path for d in moved] == [f"{src.repo}:{tag}"]
    newer = "1.2.4"
    assert [d.upstream for d in image_drift(src, {tag: digest, newer: "sha256:x"})] == [newer]
