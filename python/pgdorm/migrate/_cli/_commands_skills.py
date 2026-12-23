"""Install and drift-check bundled, version-pinned `pgdorm` Agent Skills (`SKILL.md`)."""

import json
from pathlib import Path

from pgdorm.migrate._catalog import JsonDict
from pgdorm.migrate._cli._config import pgdorm_version
from pgdorm.migrate._cli._types import CmdResult, SkillsInstallCmd

DEFAULT_SKILL_DIRS: tuple[Path, ...] = (Path(".agents/skills"), Path(".claude/skills"))
SKILL_PREFIX = "pgdorm-"
BUNDLED_SKILLS: tuple[str, ...] = (
    "pgdorm-models",
    "pgdorm-queries",
    "pgdorm-pipelines",
    "pgdorm-testing",
    "pgdorm-migrate",
)
_VERSION_PLACEHOLDER = "__VERSION__"
_SKILLS_ROOT = Path(__file__).resolve().parent / "_skills"


def _render_skill_markdown(name: str, version: str) -> str:
    template = (_SKILLS_ROOT / name / "SKILL.md").read_text(encoding="utf-8")
    return template.replace(_VERSION_PLACEHOLDER, version)


def _check_skill_dirs(
    dirs: tuple[Path, ...], rendered: dict[str, str], version: str, *, as_json: bool
) -> CmdResult:
    missing: list[str] = []
    drifted: list[str] = []
    ok: list[str] = []
    for base in dirs:
        for name, expected in rendered.items():
            target = base / name / "SKILL.md"
            if not target.is_file():
                missing.append(str(target))
            elif target.read_text(encoding="utf-8") != expected:
                drifted.append(str(target))
            else:
                ok.append(str(target))
    is_clean = not missing and not drifted
    if as_json:
        payload: JsonDict = {
            "version": version,
            "ok": is_clean,
            "up_to_date": ok,
            "missing": missing,
            "drifted": drifted,
        }
        return CmdResult(output=json.dumps(payload, indent=2), exit_code=0 if is_clean else 2)
    if is_clean:
        return CmdResult(
            output=f"All {len(ok)} pgdorm skills are up to date (v{version}).",
            exit_code=0,
        )
    lines = [f"pgdorm skills drift detected (expected v{version}):"]
    lines.extend(f"  missing: {p}" for p in missing)
    lines.extend(f"  drifted: {p}" for p in drifted)
    lines.append("Run `pgdorm skills install` to refresh framework-owned pgdorm-* skills.")
    return CmdResult(output="\n".join(lines), exit_code=2)


def _install_skill_dirs(
    dirs: tuple[Path, ...], rendered: dict[str, str], version: str, *, as_json: bool
) -> CmdResult:
    written: list[str] = []
    unchanged: list[str] = []
    for base in dirs:
        for name, expected in rendered.items():
            target = base / name / "SKILL.md"
            if target.is_file() and target.read_text(encoding="utf-8") == expected:
                unchanged.append(str(target))
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(expected, encoding="utf-8")
            written.append(str(target))
    if as_json:
        payload: JsonDict = {
            "version": version,
            "written": written,
            "unchanged": unchanged,
        }
        return CmdResult(output=json.dumps(payload, indent=2), exit_code=0)
    lines = [
        f"Installed pgdorm Agent Skills (v{version}): "
        f"{len(written)} written, {len(unchanged)} unchanged."
    ]
    lines.extend(f"  wrote {p}" for p in written)
    return CmdResult(output="\n".join(lines), exit_code=0)


def run_skills_install_command(cmd: SkillsInstallCmd, *, as_json: bool = False) -> CmdResult:
    """Install or verify version-pinned `pgdorm-*` Agent Skills without touching user skills."""
    version = pgdorm_version()
    dirs = cmd.dirs or DEFAULT_SKILL_DIRS
    rendered = {name: _render_skill_markdown(name, version) for name in BUNDLED_SKILLS}
    if cmd.check:
        return _check_skill_dirs(dirs, rendered, version, as_json=as_json)
    return _install_skill_dirs(dirs, rendered, version, as_json=as_json)
