import re
import tomllib

from tests.architecture._common import REPO_ROOT

# Dev tooling, not a runtime capability: `[all]` deliberately leaves it out.
_DEV_ONLY_EXTRAS = frozenset({"testing"})


def _project() -> dict[str, object]:
    project: dict[str, object] = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]
    return project


def test_core_install_has_no_third_party_dependencies() -> None:
    """`pip install pgdorm` ships only the compiled wheel; integrations are opt-in extras."""
    assert _project().get("dependencies", []) == []


def test_all_extra_bundles_every_runtime_extra() -> None:
    extras = _project()["optional-dependencies"]
    assert isinstance(extras, dict)
    (spec,) = extras["all"]
    match = re.fullmatch(r"pgdorm\[(?P<names>[a-z,]+)\]", spec)
    assert match, spec
    bundled = set(match["names"].split(","))
    assert bundled == set(extras) - {"all"} - _DEV_ONLY_EXTRAS


def test_bundled_agent_skills_present_and_included_in_wheel_package() -> None:
    """Bundled `pgdorm-*` Agent Skills live inside `python/pgdorm/` and are not excluded."""
    skills_root = REPO_ROOT / "python" / "pgdorm" / "migrate" / "_cli" / "_skills"
    expected = (
        "pgdorm-models",
        "pgdorm-queries",
        "pgdorm-pipelines",
        "pgdorm-testing",
        "pgdorm-migrate",
    )
    for name in expected:
        skill_file = skills_root / name / "SKILL.md"
        assert skill_file.is_file(), f"Missing bundled skill: {skill_file}"

    cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wheel_cfg = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert "python/pgdorm" in wheel_cfg["packages"]
    excludes = wheel_cfg.get("exclude", [])
    assert not any("_skills" in pat or "SKILL.md" in pat or "python/" in pat for pat in excludes)
