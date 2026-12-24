"""Unit tests for `pgdorm skills install` and bundled Agent Skills (`SKILL.md`)."""

import ast
import importlib.metadata
import json
import re
from pathlib import Path

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.testing as pgdt

pytestmark = pytest.mark.unit

_BUNDLED_SKILLS = (
    "pgdorm-models",
    "pgdorm-queries",
    "pgdorm-pipelines",
    "pgdorm-testing",
    "pgdorm-migrate",
)
_SYMBOL_RE = re.compile(r"\b(pg|pgm|pgtest)\.([A-Za-z_][A-Za-z0-9_]*)\b")
_PYTHON_FENCE_RE = re.compile(r"```python\n(.*?)```", re.DOTALL)


async def test_skills_install_default_dirs_idempotent_and_preserves_user_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    user_skill = tmp_path / ".agents" / "skills" / "custom-team-rule" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("# Team custom skill\n", encoding="utf-8")

    # Initial install writes all 5 skills into both .agents/skills and .claude/skills.
    rc = await pgdm.run_cli(["skills", "install"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "10 written, 0 unchanged" in out

    pkg_version = importlib.metadata.version("pgdorm")
    for root in (Path(".agents/skills"), Path(".claude/skills")):
        for name in _BUNDLED_SKILLS:
            text = (tmp_path / root / name / "SKILL.md").read_text(encoding="utf-8")
            assert f"<!-- pgdorm-skill-version: {pkg_version} -->" in text
            assert "__VERSION__" not in text
            assert f"name: {name}\n" in text
            assert "## What `pgdorm` Intentionally Does Not Do" in text

    # User-owned skills outside the pgdorm-* prefix remain untouched.
    assert user_skill.read_text(encoding="utf-8") == "# Team custom skill\n"

    # Second install is idempotent (0 written, 10 unchanged).
    rc = await pgdm.run_cli(["skills", "install"])
    assert rc == 0
    assert "0 written, 10 unchanged" in capsys.readouterr().out

    # --check exits 0 when everything matches.
    rc = await pgdm.run_cli(["skills", "install", "--check"])
    assert rc == 0
    assert "All 10 pgdorm skills are up to date" in capsys.readouterr().out


async def test_skills_install_custom_dirs_check_drift_and_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dir_a = tmp_path / "skills-a"
    dir_b = tmp_path / "skills-b"

    # --check against empty dirs exits 2 without creating files.
    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--check"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "pgdorm skills drift detected" in out
    assert "missing:" in out
    assert not dir_a.exists()

    # JSON check output reports missing entries and ok=False.
    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--check", "--json"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert len(payload["missing"]) == len(_BUNDLED_SKILLS)
    assert payload["drifted"] == []

    # Install into repeatable --dir with --json.
    rc = await pgdm.run_cli(
        ["skills", "install", "--dir", str(dir_a), "--dir", str(dir_b), "--json"]
    )
    assert rc == 0
    installed = json.loads(capsys.readouterr().out)
    assert len(installed["written"]) == 2 * len(_BUNDLED_SKILLS)
    assert installed["unchanged"] == []

    # Mutating one installed skill triggers --check drift detection (exit 2).
    drifted_file = dir_a / "pgdorm-models" / "SKILL.md"
    drifted_file.write_text("stale content\n", encoding="utf-8")

    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--check"])
    assert rc == 2
    drift_out = capsys.readouterr().out
    assert "drifted:" in drift_out
    assert str(drifted_file) in drift_out

    # JSON --check shows 4 up_to_date and 1 drifted; re-installing repairs only the drifted file.
    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--check", "--json"])
    assert rc == 2
    drift_json = json.loads(capsys.readouterr().out)
    assert drift_json["ok"] is False
    assert len(drift_json["up_to_date"]) == len(_BUNDLED_SKILLS) - 1
    assert drift_json["drifted"] == [str(drifted_file)]

    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--json"])
    assert rc == 0
    repaired = json.loads(capsys.readouterr().out)
    assert repaired["written"] == [str(drifted_file)]
    assert len(repaired["unchanged"]) == len(_BUNDLED_SKILLS) - 1

    # Fresh JSON --check exits 0 with ok=True.
    rc = await pgdm.run_cli(["skills", "install", "--dir", str(dir_a), "--check", "--json"])
    assert rc == 0
    ok_json = json.loads(capsys.readouterr().out)
    assert ok_json["ok"] is True
    assert len(ok_json["up_to_date"]) == len(_BUNDLED_SKILLS)


async def test_bundled_skills_api_references_and_code_blocks_are_valid(tmp_path: Path) -> None:
    """Every `pg.*`, `pgm.*`, `pgtest.*` symbol and Python snippet in shipped skills is valid."""
    target = tmp_path / "skills"
    assert await pgdm.run_cli(["skills", "install", "--dir", str(target)]) == 0

    modules = {"pg": pgd, "pgm": pgdm, "pgtest": pgdt}
    # Intentional non-goals mentioned in the "What pgdorm Intentionally Does Not Do" section.
    disclaimed = {("pg", "raw")}

    for name in _BUNDLED_SKILLS:
        text = (target / name / "SKILL.md").read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{name}: missing YAML frontmatter"
        frontmatter, body = text.split("---\n", 2)[1:]
        assert f"name: {name}" in frontmatter
        assert "description:" in frontmatter

        for match in _SYMBOL_RE.finditer(body):
            prefix, attr = match.group(1), match.group(2)
            if (prefix, attr) in disclaimed:
                continue
            assert hasattr(modules[prefix], attr), (
                f"{name}/SKILL.md references missing symbol {prefix}.{attr}"
            )

        blocks = _PYTHON_FENCE_RE.findall(body)
        assert blocks, f"{name}/SKILL.md should contain at least one Python code example"
        for block in blocks:
            wrapped = block
            if "async with " in block and "async def " not in block:
                indented = "\n".join(f"    {line}" for line in block.splitlines())
                wrapped = f"async def _snippet() -> None:\n{indented}\n"
            ast.parse(wrapped, filename=f"{name}/SKILL.md")
