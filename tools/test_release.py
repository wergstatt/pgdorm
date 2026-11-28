from datetime import date
from pathlib import Path

import pytest

from release import (
    BumpLevel,
    Version,
    bump_version_files,
    compute_required_bump,
    extract_changelog_section,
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
    assert v0.bump(BumpLevel.PATCH) == Version(0, 1, 3)
    assert v0.bump(BumpLevel.MINOR) == Version(0, 2, 0)
    assert v0.bump(BumpLevel.MAJOR) == Version(0, 2, 0)
    assert v0.bump(BumpLevel.MAJOR, promote_stable=True) == Version(1, 0, 0)

    v1 = Version.parse("1.2.3")
    assert v1.bump(BumpLevel.PATCH) == Version(1, 2, 4)
    assert v1.bump(BumpLevel.MINOR) == Version(1, 3, 0)
    assert v1.bump(BumpLevel.MAJOR) == Version(2, 0, 0)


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


def test_extract_changelog_section_and_bump_files(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = []\n\n[workspace.package]\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname = "pgdorm-py"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [Unreleased]\n\n- Added new feature\n\n"
        "## [0.1.0] - 2026-11-28\n\n- Initial release.\n",
        encoding="utf-8",
    )

    notes = extract_changelog_section((tmp_path / "CHANGELOG.md").read_text(), Version(0, 1, 0))
    assert notes == "- Initial release."

    out = tmp_path / "notes.md"
    ver = verify_release(
        tag="v0.1.0",
        check_signature=False,
        check_commits=False,
        write_notes=out,
        root=tmp_path,
    )
    assert ver == Version(0, 1, 0)
    assert out.read_text() == "- Initial release.\n"

    with pytest.raises(ValueError, match="Version mismatch"):
        verify_release(tag="v0.2.0", check_commits=False, root=tmp_path)

    bump_version_files(Version(0, 2, 0), today=date(2026, 12, 1), root=tmp_path)
    assert 'version = "0.2.0"' in (tmp_path / "Cargo.toml").read_text()
    cl = (tmp_path / "CHANGELOG.md").read_text()
    assert "## [Unreleased]\n\n## [0.2.0] - 2026-12-01\n\n- Added new feature" in cl
