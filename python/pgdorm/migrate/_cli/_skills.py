"""Installer and CI drift checker for bundled `pgdorm-*` Agent Skills (`SKILL.md`)."""

import importlib.metadata
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

BUNDLED_SKILLS: tuple[str, ...] = (
    "pgdorm-models",
    "pgdorm-queries",
    "pgdorm-pipelines",
    "pgdorm-testing",
    "pgdorm-migrate",
)
_SKILLS_ROOT = Path(__file__).resolve().parent / "_skills"
_DEFAULT_DIRS: tuple[Path, ...] = (Path(".agents/skills"), Path(".claude/skills"))


@dataclass(frozen=True, kw_only=True, slots=True)
class _SkillsScan:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    drifted: list[str] = field(default_factory=list)
    up_to_date: list[str] = field(default_factory=list)


def _package_version(dist_name: str = "pgdorm") -> str:
    try:
        return importlib.metadata.version(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return "0.0.0"


def _render_skill_text(name: str, version: str) -> str:
    src = (_SKILLS_ROOT / name / "SKILL.md").read_text(encoding="utf-8")
    return src.replace("__VERSION__", version)


def _process_skill(dest: Path, expected: str, *, check: bool, scan: _SkillsScan) -> None:
    if check:
        if not dest.exists():
            scan.missing.append(str(dest))
        elif dest.read_text(encoding="utf-8") != expected:
            scan.drifted.append(str(dest))
        else:
            scan.up_to_date.append(str(dest))
        return
    if dest.exists() and dest.read_text(encoding="utf-8") == expected:
        scan.unchanged.append(str(dest))
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(expected, encoding="utf-8")
    scan.written.append(str(dest))


def _format_check_result(scan: _SkillsScan, *, as_json: bool) -> tuple[int, str]:
    ok = not scan.missing and not scan.drifted
    rc = 0 if ok else 2
    if as_json:
        return rc, json.dumps(
            {
                "ok": ok,
                "up_to_date": scan.up_to_date,
                "missing": scan.missing,
                "drifted": scan.drifted,
            },
            indent=2,
        )
    if ok:
        return 0, f"All {len(scan.up_to_date)} pgdorm skills are up to date."
    lines = ["pgdorm skills drift detected:"]
    lines.extend(f"  missing: {m}" for m in scan.missing)
    lines.extend(f"  drifted: {d}" for d in scan.drifted)
    return 2, "\n".join(lines)


def install_skills(
    *,
    dirs: Sequence[Path] = (),
    check: bool = False,
    as_json: bool = False,
) -> tuple[int, str]:
    """Install or CI-check bundled `pgdorm-*` Agent Skills into target directories."""
    version = _package_version()
    targets = tuple(dirs) if dirs else _DEFAULT_DIRS
    scan = _SkillsScan()
    for base in targets:
        for name in BUNDLED_SKILLS:
            _process_skill(
                base / name / "SKILL.md", _render_skill_text(name, version), check=check, scan=scan
            )
    if check:
        return _format_check_result(scan, as_json=as_json)
    if as_json:
        return 0, json.dumps(
            {"ok": True, "written": scan.written, "unchanged": scan.unchanged}, indent=2
        )
    return (
        0,
        f"Installed pgdorm skills: {len(scan.written)} written, {len(scan.unchanged)} unchanged.",
    )
