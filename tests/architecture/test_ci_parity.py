import ast
import shlex

from tests.architecture._common import REPO_ROOT


def test_no_future_annotations_import() -> None:
    """Enforce native Python 3.15 PEP 649 (forbid `from __future__ import annotations`)."""
    hits: list[str] = []
    for dirname in ("python", "tests", "examples", "tools", "bench"):
        for p in sorted((REPO_ROOT / dirname).rglob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "__future__"
                    and any(a.name == "annotations" for a in node.names)
                ):
                    hits.append(f"{p.relative_to(REPO_ROOT)}:{node.lineno}")
    assert not hits, (
        "`from __future__ import annotations` is forbidden (Python 3.15 PEP 649 is native):\n  "
        + "\n  ".join(hits)
    )


def _extract_cmd_targets(cmd: str, tool: str) -> list[str]:
    tokens = shlex.split(cmd)
    idx = tokens.index(tool)
    rest = tokens[idx + 1 :]
    if tool == "ty" and rest and rest[0] == "check":
        rest = rest[1:]
    targets: list[str] = []
    skip_next = False
    for tok in rest:
        if skip_next:
            skip_next = False
            continue
        if tok == "--error":
            skip_next = True
            continue
        if not tok.startswith("-"):
            targets.append(tok)
    return targets


def _find_hook_entry(pre_commit_lines: list[str], hook_id: str) -> str:
    in_hook = False
    for line in pre_commit_lines:
        stripped = line.strip()
        if stripped.startswith("- id:"):
            in_hook = stripped == f"- id: {hook_id}"
        elif in_hook and stripped.startswith("entry:"):
            return stripped.removeprefix("entry:").strip()
    raise AssertionError(f"Hook {hook_id!r} not found in .pre-commit-config.yaml")


def test_ci_and_pre_commit_typecheck_parity() -> None:
    """`.gitlab-ci.yml` `python-typecheck` and `.pre-commit-config.yaml` cover the same roots."""
    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    pc_ty = _extract_cmd_targets(_find_hook_entry(pc_lines, "ty-check"), "ty")
    pc_mypy = _extract_cmd_targets(_find_hook_entry(pc_lines, "mypy-check"), "mypy")

    ci_lines = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8").splitlines()
    in_job = False
    ci_scripts: list[str] = []
    for line in ci_lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_job = line.startswith("python-typecheck:")
        elif in_job and line.lstrip().startswith("- "):
            ci_scripts.append(line.lstrip().removeprefix("- ").strip())

    ci_ty_cmd = next((s for s in ci_scripts if "ty check" in s), None)
    ci_mypy_cmd = next((s for s in ci_scripts if "mypy " in s), None)
    assert ci_ty_cmd is not None, "ty check command missing from .gitlab-ci.yml python-typecheck"
    assert ci_mypy_cmd is not None, "mypy command missing from .gitlab-ci.yml python-typecheck"

    assert _extract_cmd_targets(ci_ty_cmd, "ty") == pc_ty, (
        "CI and pre-commit `ty check` targets drifted"
    )
    assert _extract_cmd_targets(ci_mypy_cmd, "mypy") == pc_mypy, (
        "CI and pre-commit `mypy` targets drifted"
    )


def test_ci_publish_pypi_signs_pep740_attestations() -> None:
    """`publish-pypi` must sign PEP 740 attestations and pass `dist/*` to `uv publish`."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    job_body = ci_text.split("\npublish-pypi:\n", 1)[1].split("\ngitlab-release:\n", 1)[0]
    assert "SIGSTORE_ID_TOKEN:" in job_body
    assert "pypi-attestations sign dist/*.whl dist/*.tar.gz" in job_body
    assert "--no-build" in job_body
    assert "uv publish --trusted-publishing always dist/*" in job_body
    assert job_body.index("pypi-attestations sign") < job_body.index("uv publish")
