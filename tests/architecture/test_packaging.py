import re
import tomllib

from tests.architecture._common import REPO_ROOT

# Dev tooling, not a runtime capability: `[all]` deliberately leaves it out.
_DEV_ONLY_EXTRAS = frozenset({"testing", "wirecov"})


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
