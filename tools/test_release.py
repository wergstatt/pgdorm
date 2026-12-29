import subprocess
from pathlib import Path

import pytest

from release import (
    BumpLevel,
    Version,
    bump_version_files,
    check_mr,
    compute_required_bump,
    generate_release_notes,
    parse_conventional_commit,
    read_engine_version,
    read_init_version,
    read_project_version,
    verify_release,
)


def _write_project_version(
    root: Path,
    version: str,
    *,
    init_version: str | None = None,
    engine_version: str | None = None,
) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "pgdorm"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    init_path = root / "python" / "pgdorm" / "__init__.py"
    init_path.parent.mkdir(parents=True, exist_ok=True)
    init_ver = init_version if init_version is not None else version
    init_path.write_text(f'__version__ = "{init_ver}"\n', encoding="utf-8")
    opts_path = root / "python" / "pgdorm" / "runtime" / "_primitives" / "_options.py"
    opts_path.parent.mkdir(parents=True, exist_ok=True)
    eng_ver = engine_version if engine_version is not None else version
    opts_path.write_text(f'_ENGINE_VERSION = "{eng_ver}"\n', encoding="utf-8")


def test_version_parsing_and_ordering() -> None:
    v010a1 = Version.parse("0.1.0a1")
    v010rc1 = Version.parse("0.1.0rc1")
    v010 = Version.parse("0.1.0")
    v020 = Version.parse("0.2.0")
    v100 = Version.parse("1.0.0")

    assert v010a1 < v010rc1 < v010 < v020 < v100
    assert str(v010rc1) == "0.1.0rc1"
    assert Version.from_tag("v0.1.0") == v010

    with pytest.raises(ValueError, match="must start with 'v'"):
        Version.from_tag("0.1.0")
    with pytest.raises(ValueError, match="Invalid PEP 440"):
        Version.parse("1.2")


def test_version_bump_pre_and_post_1_0() -> None:
    v0 = Version.parse("0.1.2")
    assert v0.bump(BumpLevel.NONE) == v0
    assert v0.bump(BumpLevel.PATCH) == Version(major=0, minor=1, patch=3)
    assert v0.bump(BumpLevel.MINOR) == Version(major=0, minor=2, patch=0)
    assert v0.bump(BumpLevel.MAJOR) == Version(major=0, minor=2, patch=0)
    assert v0.bump(BumpLevel.MAJOR, promote_stable=True) == Version(major=1, minor=0, patch=0)

    v1 = Version.parse("1.2.3")
    assert v1.bump(BumpLevel.PATCH) == Version(major=1, minor=2, patch=4)
    assert v1.bump(BumpLevel.MINOR) == Version(major=1, minor=3, patch=0)
    assert v1.bump(BumpLevel.MAJOR) == Version(major=2, minor=0, patch=0)


def test_conventional_commit_parsing() -> None:
    assert parse_conventional_commit("docs(readme): add install snippet").bump is BumpLevel.NONE
    assert parse_conventional_commit("fix(wire): handle zero-row portal").bump is BumpLevel.PATCH
    assert parse_conventional_commit("perf(compiler): cache SQL fragments").bump is BumpLevel.PATCH
    assert parse_conventional_commit("feat(query): support QUALIFY").bump is BumpLevel.MINOR
    assert parse_conventional_commit("test(unit),feat(testing): add helper").bump is BumpLevel.MINOR
    assert parse_conventional_commit("ci,bench: add benchmark job").bump is BumpLevel.NONE
    assert parse_conventional_commit("feat(api)!: drop Python 3.13").bump is BumpLevel.MAJOR
    assert (
        parse_conventional_commit(
            "refactor(model): rename schema\n\nBREAKING CHANGE: pgdorm.schema moved to pgdorm.model"
        ).bump
        is BumpLevel.MAJOR
    )

    with pytest.raises(ValueError, match="Conventional Commits"):
        parse_conventional_commit("wip stuff")


def test_compute_required_bump_takes_highest_and_reports_invalid() -> None:
    bump, invalid = compute_required_bump(
        [
            "docs: polish guide",
            "fix(pool): avoid stale statement",
            "feat(arrow): add ArrowStream",
        ]
    )
    assert bump is BumpLevel.MINOR
    assert invalid == []

    bump2, invalid2 = compute_required_bump(["not conventional", "fix!: drop old wire"])
    assert bump2 is BumpLevel.MAJOR
    assert len(invalid2) == 1


def test_generate_release_notes_and_bump_files(tmp_path: Path) -> None:
    notes = generate_release_notes(
        Version(major=0, minor=5, patch=0),
        [
            "feat(query)!: drop raw SQL helpers\n\nBREAKING CHANGE: removed raw API",
            "feat(query): add by_name inserts",
            "fix(ci): sign PEP 740 attestations",
            "perf(wire): fuse portal close",
            "docs(story): add Field Note 1",
            "refactor(release): drop manual changelog",
            "chore(deps): upgrade lockfiles",
            "chore(release): prepare v0.5.0 release",
            "Merge branch 'feat' into main",
        ],
        prev_tag="v0.4.0a2",
    )
    assert "### Breaking Changes\n\n- **query**: drop raw SQL helpers" in notes
    assert (
        "### Added\n\n- **query**: drop raw SQL helpers\n- **query**: add by_name inserts" in notes
    )
    assert "### Fixed\n\n- **ci**: sign PEP 740 attestations" in notes
    assert "### Performance\n\n- **wire**: fuse portal close" in notes
    assert "### Documentation\n\n- **story**: add Field Note 1" in notes
    assert "### Refactoring & Internals\n\n- **release**: drop manual changelog" in notes
    assert "### Build, CI & Dependencies\n\n- **deps**: upgrade lockfiles" in notes
    assert "prepare v0.5.0" not in notes
    assert (
        "[v0.4.0a2...v0.5.0](https://gitlab.com/wergstatt/pgdorm/-/compare/v0.4.0a2...v0.5.0)"
        in notes
    )

    empty_notes = generate_release_notes(
        Version(major=0, minor=1, patch=0),
        ["chore(release): prepare v0.1.0"],
    )
    assert empty_notes == "Release `v0.1.0`."

    _write_project_version(tmp_path, "0.1.0")
    assert read_project_version(tmp_path) == Version(major=0, minor=1, patch=0)
    assert read_init_version(tmp_path) == Version(major=0, minor=1, patch=0)

    out = tmp_path / "notes.md"
    env_out = tmp_path / "release.env"
    ver = verify_release(
        tag="v0.1.0",
        check_signature=False,
        check_commits=False,
        write_notes=out,
        write_dotenv=env_out,
        root=tmp_path,
    )
    assert ver == Version(major=0, minor=1, patch=0)
    assert out.read_text() == "Release `v0.1.0`.\n"
    assert env_out.read_text() == (
        "RELEASE_VERSION=0.1.0\nRELEASE_TAG=v0.1.0\nRELEASE_IS_LATEST=true\n"
    )

    with pytest.raises(ValueError, match="Version mismatch"):
        verify_release(tag="v0.2.0", check_commits=False, root=tmp_path)

    _write_project_version(tmp_path, "0.1.0", init_version="0.1.1")
    with pytest.raises(ValueError, match=r"Version mismatch: pyproject\.toml"):
        verify_release(tag="v0.1.0", check_commits=False, root=tmp_path)

    _write_project_version(tmp_path, "0.1.0", engine_version="0.0.9")
    with pytest.raises(ValueError, match=r"_ENGINE_VERSION"):
        verify_release(tag="v0.1.0", check_commits=False, root=tmp_path)

    _write_project_version(tmp_path, "0.1.0")
    (tmp_path / "starter").mkdir(parents=True, exist_ok=True)
    (tmp_path / "starter" / "pyproject.toml").write_text(
        '[project]\nname = "dorm"\ndependencies = ["pgdorm>=0.1.0"]\n',
        encoding="utf-8",
    )
    (tmp_path / "docs" / "guide").mkdir(parents=True, exist_ok=True)
    (tmp_path / "docs" / "guide" / "migrations-quickstart.md").write_text(
        "Copy [`starter/`](https://gitlab.com/wergstatt/pgdorm/-/tree/v0.1.0/starter).\n",
        encoding="utf-8",
    )
    bump_version_files(Version(major=0, minor=2, patch=0), root=tmp_path)
    assert 'version = "0.2.0"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert '__version__ = "0.2.0"' in (tmp_path / "python" / "pgdorm" / "__init__.py").read_text(
        encoding="utf-8"
    )
    assert read_engine_version(tmp_path) == Version(major=0, minor=2, patch=0)
    assert 'dependencies = ["pgdorm>=0.2.0"]' in (
        tmp_path / "starter" / "pyproject.toml"
    ).read_text(encoding="utf-8")
    assert "https://gitlab.com/wergstatt/pgdorm/-/tree/v0.2.0/starter" in (
        tmp_path / "docs" / "guide" / "migrations-quickstart.md"
    ).read_text(encoding="utf-8")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_check_mr_and_release_branch_guard(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    _write_project_version(tmp_path, "0.1.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: init")

    # Pre-0.1.0 (no v* tag yet): MR keeping 0.1.0 is allowed.
    _git(tmp_path, "checkout", "-b", "pre-rel")
    (tmp_path / "README.md").write_text("# pgdorm\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "docs: clear readme")
    ver, _ = check_mr(base_ref="main", root=tmp_path)
    assert ver == Version(major=0, minor=1, patch=0)

    # A tag publishes only from main or release/X.Y, not from an unmerged branch.
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "tag", "v0.1.0")
    _git(tmp_path, "update-ref", "refs/remotes/origin/feat/release/0.1", "main")
    with pytest.raises(ValueError, match=r"not on main or a release/X\.Y branch"):
        verify_release(tag="v0.1.0", check_branch=True, root=tmp_path)
    for branch in ("main", "release/0.1"):
        _git(tmp_path, "update-ref", f"refs/remotes/origin/{branch}", "main")
        verify_release(tag="v0.1.0", check_branch=True, root=tmp_path)
        _git(tmp_path, "update-ref", "-d", f"refs/remotes/origin/{branch}")

    # Only the highest version may replace the published docs.
    dotenv = tmp_path / "release.env"
    verify_release(tag="v0.1.0", write_dotenv=dotenv, root=tmp_path)
    assert "RELEASE_IS_LATEST=true\n" in dotenv.read_text(encoding="utf-8")
    _git(tmp_path, "tag", "v0.2.0")
    verify_release(tag="v0.1.0", write_dotenv=dotenv, root=tmp_path)
    assert "RELEASE_IS_LATEST=false\n" in dotenv.read_text(encoding="utf-8")
    _git(tmp_path, "tag", "-d", "v0.2.0")
    dotenv.unlink()

    # Once v0.1.0 is tagged, release MRs must increment the version.

    _git(tmp_path, "checkout", "-b", "feat-mr")
    (tmp_path / "a.txt").write_text("hi\n", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-m", "feat(query): add new op")

    # Same version as tagged v0.1.0 -> rejected.
    with pytest.raises(ValueError, match=r"already released as tag v0\.1\.0"):
        check_mr(base_ref="main", root=tmp_path)

    # Patch bump (0.1.1) for a feat: commit -> rejected (needs >= 0.2.0).
    _write_project_version(tmp_path, "0.1.1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: bump patch")
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        check_mr(base_ref="main", root=tmp_path)

    # Minor bump (0.2.0) -> accepted!
    _write_project_version(tmp_path, "0.2.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: bump minor")
    ver2, bump2 = check_mr(base_ref="main", root=tmp_path)
    assert ver2 == Version(major=0, minor=2, patch=0)
    assert bump2 is BumpLevel.MINOR


def test_prerelease_pep440_end_to_end(tmp_path: Path) -> None:
    v_a1 = Version.parse("0.4.0a1")
    v_b2 = Version.parse("0.4.0b2")
    v_rc1 = Version.parse("0.4.0rc1")
    v_final = Version.parse("0.4.0")

    assert str(v_a1) == "0.4.0a1"
    assert v_a1.release_base() == v_final
    assert v_a1 < v_b2 < v_rc1 < v_final

    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    _write_project_version(tmp_path, "0.3.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore(release): prepare v0.3.0")
    _git(tmp_path, "tag", "v0.3.0")

    # bump_version_files writes PEP 440 to pyproject.toml and __init__.py
    bump_version_files(v_a1, root=tmp_path)
    assert 'version = "0.4.0a1"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert '__version__ = "0.4.0a1"' in (tmp_path / "python" / "pgdorm" / "__init__.py").read_text(
        encoding="utf-8"
    )
    _git(tmp_path, "checkout", "--", ".")

    # 0.3.0 -> 0.3.1a1 with feat: must FAIL (base 0.3.1 < 0.4.0)
    _git(tmp_path, "checkout", "-b", "pre-mr")
    (tmp_path / "f1.txt").write_text("feat\n", encoding="utf-8")
    _write_project_version(tmp_path, "0.3.1a1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat(query): add by_name")
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        check_mr(base_ref="main", root=tmp_path)
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        verify_release(tag="v0.3.1a1", check_commits=True, root=tmp_path)

    # 0.3.0 -> 0.4.0a1 with feat: PASSES check_mr and verify_release!
    _write_project_version(tmp_path, "0.4.0a1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore(release): prepare v0.4.0a1")
    mr_ver, mr_bump = check_mr(base_ref="main", root=tmp_path)
    assert mr_ver == v_a1
    assert mr_bump is BumpLevel.MINOR
    dotenv = tmp_path / "release.env"
    notes_out = tmp_path / "release_notes.md"
    rel_ver = verify_release(
        tag="v0.4.0a1",
        check_commits=True,
        write_notes=notes_out,
        write_dotenv=dotenv,
        root=tmp_path,
    )
    assert rel_ver == v_a1
    assert dotenv.read_text(encoding="utf-8") == (
        "RELEASE_VERSION=0.4.0a1\nRELEASE_TAG=v0.4.0a1\nRELEASE_IS_LATEST=true\n"
    )
    assert "### Added\n\n- **query**: add by_name" in notes_out.read_text(encoding="utf-8")

    # Merge & tag v0.4.0a1, then verify 0.4.0a1 -> 0.4.0a2 and 0.4.0a2 -> 0.4.0 both PASS!
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "--ff-only", "pre-mr")
    _git(tmp_path, "tag", "v0.4.0a1")

    _git(tmp_path, "checkout", "-b", "pre-mr-2")
    _write_project_version(tmp_path, "0.4.0a2")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat(query): follow-up alpha feature")
    assert check_mr(base_ref="main", root=tmp_path)[0] == Version.parse("0.4.0a2")
    assert verify_release(tag="v0.4.0a2", check_commits=True, root=tmp_path) == Version.parse(
        "0.4.0a2"
    )

    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "--ff-only", "pre-mr-2")
    _git(tmp_path, "tag", "v0.4.0a2")

    _git(tmp_path, "checkout", "-b", "final-mr")
    _write_project_version(tmp_path, "0.4.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "fix(query): final polish for 0.4.0")
    assert check_mr(base_ref="main", root=tmp_path)[0] == v_final
    assert verify_release(tag="v0.4.0", check_commits=True, root=tmp_path) == v_final


def test_check_msg_validates_conventional_commits(tmp_path: Path) -> None:
    from release import main as release_main

    msg_file = tmp_path / "COMMIT_EDITMSG"
    for valid in (
        "fix(query): handle empty IN list\n# Please enter the commit message\n",
        "feat!: drop legacy option\n\nBREAKING CHANGE: removed old flag\n",
        "Merge branch 'main' into feature\n",
        'Revert "feat: something"\n',
    ):
        msg_file.write_text(valid, encoding="utf-8")
        assert release_main(["check-msg", str(msg_file)]) == 0

    for invalid in (
        "",
        "# comment only\n",
        "wip stuff\n",
        "updated readme\n",
    ):
        msg_file.write_text(invalid, encoding="utf-8")
        assert release_main(["check-msg", str(msg_file)]) == 1

    # Invalid git rev range fails cleanly with exit code 1 (no traceback).
    assert release_main(["check-commits", "--range", "nonexistent_ref_xyz..HEAD"]) == 1
