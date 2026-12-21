import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from release import (
    BumpLevel,
    Version,
    build_macos_wheel,
    bump_version_files,
    check_mr,
    compute_required_bump,
    generate_release_notes,
    parse_conventional_commit,
    verify_release,
)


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

    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = []\n\n[workspace.package]\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname = "pgdorm-py"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )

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
    assert env_out.read_text() == "RELEASE_VERSION=0.1.0\nRELEASE_TAG=v0.1.0\n"

    with pytest.raises(ValueError, match="Version mismatch"):
        verify_release(tag="v0.2.0", check_commits=False, root=tmp_path)

    bump_version_files(Version(major=0, minor=2, patch=0), root=tmp_path)
    assert 'version = "0.2.0"' in (tmp_path / "Cargo.toml").read_text()


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def test_check_mr_and_duplicate_release_guard(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    def _write_ver(v: str) -> None:
        (tmp_path / "Cargo.toml").write_text(
            "[workspace]\nmembers = []\n\n[workspace.package]\n"
            f'version = "{v}"\nedition = "2021"\n',
            encoding="utf-8",
        )
        (tmp_path / "Cargo.lock").write_text(
            f'[[package]]\nname = "pgdorm-py"\nversion = "{v}"\n',
            encoding="utf-8",
        )

    _write_ver("0.1.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: init")

    # Pre-0.1.0 (no v* tag yet): MR keeping 0.1.0 is allowed.
    _git(tmp_path, "checkout", "-b", "pre-rel")
    (tmp_path / "README.md").write_text("# pgdorm\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-m", "docs: clear readme")
    ver, _ = check_mr(base_ref="main", root=tmp_path)
    assert ver == Version(major=0, minor=1, patch=0)

    # Now tag v0.1.0 on main: duplicate release & non-incrementing MRs must fail!
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "tag", "v0.1.0")
    with pytest.raises(ValueError, match="Duplicate release blocked"):
        verify_release(tag="v0.1.0", check_commits=False, check_unique=True, root=tmp_path)

    _git(tmp_path, "checkout", "-b", "feat-mr")
    (tmp_path / "a.txt").write_text("hi\n", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-m", "feat(query): add new op")

    # Same version as tagged v0.1.0 -> rejected.
    with pytest.raises(ValueError, match=r"already released as tag v0\.1\.0"):
        check_mr(base_ref="main", root=tmp_path)

    # Patch bump (0.1.1) for a feat: commit -> rejected (needs >= 0.2.0).
    _write_ver("0.1.1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: bump patch")
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        check_mr(base_ref="main", root=tmp_path)

    # Minor bump (0.2.0) -> accepted!
    _write_ver("0.2.0")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: bump minor")
    ver2, bump2 = check_mr(base_ref="main", root=tmp_path)
    assert ver2 == Version(major=0, minor=2, patch=0)
    assert bump2 is BumpLevel.MINOR


def test_prerelease_cargo_semver_and_pep440_end_to_end(tmp_path: Path) -> None:
    v_a1_pep = Version.parse("0.4.0a1")
    v_a1_cargo = Version.parse("0.4.0-alpha.1")
    v_b2 = Version.parse("0.4.0-beta.2")
    v_rc1 = Version.parse("0.4.0-rc.1")
    v_final = Version.parse("0.4.0")

    assert v_a1_pep == v_a1_cargo
    assert str(v_a1_cargo) == "0.4.0a1"
    assert v_a1_pep.cargo_str() == "0.4.0-alpha.1"
    assert v_b2.cargo_str() == "0.4.0-beta.2"
    assert v_rc1.cargo_str() == "0.4.0-rc.1"
    assert v_final.cargo_str() == "0.4.0"
    assert v_a1_pep.release_base() == v_final
    assert v_a1_pep < v_b2 < v_rc1 < v_final

    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.name", "Test")
    _git(tmp_path, "config", "user.email", "test@example.com")

    def _write_ver(v: Version) -> None:
        (tmp_path / "Cargo.toml").write_text(
            "[workspace]\nmembers = []\n\n[workspace.package]\n"
            f'version = "{v.cargo_str()}"\nedition = "2021"\n',
            encoding="utf-8",
        )
        (tmp_path / "Cargo.lock").write_text(
            f'[[package]]\nname = "pgdorm-py"\nversion = "{v.cargo_str()}"\n',
            encoding="utf-8",
        )

    _write_ver(Version.parse("0.3.0"))
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore(release): prepare v0.3.0")
    _git(tmp_path, "tag", "v0.3.0")

    # bump_version_files writes Cargo SemVer to Cargo.toml
    bump_version_files(v_a1_pep, root=tmp_path)
    assert 'version = "0.4.0-alpha.1"' in (tmp_path / "Cargo.toml").read_text(encoding="utf-8")
    _git(tmp_path, "checkout", "--", ".")

    # 0.3.0 -> 0.3.1a1 with feat: must FAIL (base 0.3.1 < 0.4.0)
    _git(tmp_path, "checkout", "-b", "pre-mr")
    (tmp_path / "f1.txt").write_text("feat\n", encoding="utf-8")
    _write_ver(Version.parse("0.3.1a1"))
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat(query): add by_name")
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        check_mr(base_ref="main", root=tmp_path)
    with pytest.raises(ValueError, match="Insufficient SemVer bump"):
        verify_release(tag="v0.3.1a1", check_commits=True, root=tmp_path)

    # 0.3.0 -> 0.4.0a1 with feat: PASSES check_mr and verify_release!
    _write_ver(v_a1_pep)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore(release): prepare v0.4.0a1")
    mr_ver, mr_bump = check_mr(base_ref="main", root=tmp_path)
    assert mr_ver == v_a1_pep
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
    assert rel_ver == v_a1_pep
    assert dotenv.read_text(encoding="utf-8") == "RELEASE_VERSION=0.4.0a1\nRELEASE_TAG=v0.4.0a1\n"
    assert "### Added\n\n- **query**: add by_name" in notes_out.read_text(encoding="utf-8")

    # Merge & tag v0.4.0a1, then verify 0.4.0a1 -> 0.4.0a2 and 0.4.0a2 -> 0.4.0 both PASS!
    _git(tmp_path, "checkout", "main")
    _git(tmp_path, "merge", "--ff-only", "pre-mr")
    _git(tmp_path, "tag", "v0.4.0a1")

    _git(tmp_path, "checkout", "-b", "pre-mr-2")
    _write_ver(Version.parse("0.4.0a2"))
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
    _write_ver(v_final)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "fix(query): final polish for 0.4.0")
    assert check_mr(base_ref="main", root=tmp_path)[0] == v_final
    assert verify_release(tag="v0.4.0", check_commits=True, root=tmp_path) == v_final


def test_build_macos_wheel_commands_and_error_guards(tmp_path: Path) -> None:
    out_dir = tmp_path / "dist"
    with pytest.raises(RuntimeError, match="requires macOS"):
        build_macos_wheel(out_dir=out_dir, root=tmp_path, platform_name="linux")

    invoked: list[list[str]] = []

    def _ok_runner(args: Sequence[str], _root: Path) -> subprocess.CompletedProcess[str]:
        invoked.append(list(args))
        if "maturin" in args:
            (out_dir / "pgdorm-0.117.0-cp315-abi3.abi3t-macosx_11_0_arm64.whl").write_bytes(b"whl")
        return subprocess.CompletedProcess(list(args), 0, stdout="PASSED", stderr="")

    wheels = build_macos_wheel(
        out_dir=out_dir,
        root=tmp_path,
        platform_name="darwin",
        runner=_ok_runner,
    )
    assert [w.name for w in wheels] == ["pgdorm-0.117.0-cp315-abi3.abi3t-macosx_11_0_arm64.whl"]
    assert invoked[0][:9] == [
        "run",
        "--no-sync",
        "maturin",
        "build",
        "--locked",
        "--release",
        "--strip",
        "--target",
        "aarch64-apple-darwin",
    ]
    assert invoked[1][:4] == ["tool", "run", "twine", "check"]

    def _fail_build(args: Sequence[str], _root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 2, stdout="", stderr="cargo failed")

    with pytest.raises(RuntimeError, match="maturin build failed"):
        build_macos_wheel(
            out_dir=tmp_path / "empty",
            root=tmp_path,
            platform_name="darwin",
            runner=_fail_build,
        )

    def _no_wheel(args: Sequence[str], _root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    with pytest.raises(RuntimeError, match="No macOS arm64 wheel found"):
        build_macos_wheel(
            out_dir=tmp_path / "empty2",
            root=tmp_path,
            platform_name="darwin",
            runner=_no_wheel,
        )

    def _fail_twine(args: Sequence[str], _root: Path) -> subprocess.CompletedProcess[str]:
        if "twine" in args:
            return subprocess.CompletedProcess(list(args), 1, stdout="", stderr="bad metadata")
        return subprocess.CompletedProcess(list(args), 0, stdout="", stderr="")

    with pytest.raises(RuntimeError, match="twine check failed"):
        build_macos_wheel(
            out_dir=out_dir,
            root=tmp_path,
            platform_name="darwin",
            runner=_fail_twine,
        )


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
