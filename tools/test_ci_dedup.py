import urllib.error
from pathlib import Path

import pytest
import yaml

from ci_dedup import (
    COVERAGE_JOBS,
    VERIFY_JOBS,
    fetch_succeeded_jobs,
    render_verify_suite,
    select_remaining_jobs,
)
from release import verify_release


class _GitLabYamlLoader(yaml.SafeLoader):
    pass


def _construct_reference(loader: yaml.SafeLoader, node: yaml.SequenceNode) -> list[object]:
    return loader.construct_sequence(node)


_GitLabYamlLoader.add_constructor("!reference", _construct_reference)

_TOP_LEVEL_KEYWORDS = frozenset({"default", "stages", "variables", "workflow"})
_REPO_CI = Path(__file__).resolve().parent.parent / ".gitlab-ci.yml"


def _parse_gitlab_yaml(text: str) -> dict[str, object]:
    loaded = yaml.load(text, Loader=_GitLabYamlLoader)  # noqa: S506 — SafeLoader subclass
    assert isinstance(loaded, dict)
    return loaded


def _job_names(doc: dict[str, object]) -> set[str]:
    return {
        k
        for k in doc
        if isinstance(k, str) and not k.startswith(".") and k not in _TOP_LEVEL_KEYWORDS
    }


def test_ci_dedup_full_mr_hit_emits_already_verified_stub() -> None:
    mr_succeeded = set(VERIFY_JOBS) | {"build-dist"}
    assert select_remaining_jobs(mr_succeeded) == ()

    rendered = render_verify_suite(mr_succeeded, ci_path=_REPO_CI)
    doc = _parse_gitlab_yaml(rendered)
    assert "stages" in doc
    assert "variables" in doc
    assert _job_names(doc) == {"already-verified"}
    stub = doc["already-verified"]
    assert isinstance(stub, dict)
    assert stub["image"] == "alpine:3.21"
    assert stub["needs"] == []


def test_ci_dedup_tier0_only_hit_runs_wheel_integration_and_coverage() -> None:
    tier0 = {"python-lint", "python-typecheck", "docs-check"}
    remaining = select_remaining_jobs(tier0)
    expected = {
        "build-dist",
        "unit-and-architecture",
        "wheel-smoke-test",
        "freethreaded-315t",
        "integration-pg19",
        "integration-pg18-smoke",
        "docs-examples",
        "coverage-combine",
        "integration-pgbouncer",
        "sql-coverage-combine",
        "bench-regression",
    }
    assert set(remaining) == expected
    assert remaining[0] == "build-dist"

    rendered = render_verify_suite(tier0, ci_path=_REPO_CI)
    doc = _parse_gitlab_yaml(rendered)
    assert "stages" in doc
    assert "variables" in doc
    assert _job_names(doc) == expected
    for key, val in doc.items():
        if isinstance(val, dict) and key not in _TOP_LEVEL_KEYWORDS:
            assert "rules" not in val, f"{key} should not carry parent rules in child pipeline"
    dist_job = doc["build-dist"]
    assert isinstance(dist_job, dict)
    assert dist_job["needs"] == []


def test_ci_dedup_coverage_combine_retains_cov_producers_and_wheel_gating() -> None:
    # Missing coverage-combine + integration-pg19 must retain unit + docs-examples too.
    partial = set(VERIFY_JOBS) - {"integration-pg19", "coverage-combine"}
    remaining = set(select_remaining_jobs(partial))
    assert remaining >= COVERAGE_JOBS
    assert "build-dist" in remaining
    assert "python-lint" not in remaining

    # Missing only docs-check (no wheel consumer) omits build-dist.
    only_docs_missing = set(VERIFY_JOBS) - {"docs-check"}
    assert select_remaining_jobs(only_docs_missing) == ("docs-check",)


def test_ci_dedup_fetch_succeeded_jobs_and_fail_closed() -> None:
    seen_urls: list[str] = []

    def _fake_fetch(url: str) -> object:
        seen_urls.append(url)
        if url.endswith("&source=parent_pipeline"):
            return [{"id": 303}]
        if "/pipelines?" in url:
            return [{"id": 101}, {"id": 202}]
        if "/pipelines/303/jobs" in url:
            return [{"name": "integration-pg19", "status": "success"}]
        if "/pipelines/101/jobs" in url:
            return [
                {"name": "python-lint", "status": "success"},
                {"name": "python-typecheck", "status": "failed"},
            ]
        if "/pipelines/202/jobs" in url:
            return [
                {"name": "python-typecheck", "status": "success"},
                {"name": "docs-check", "status": "manual"},
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    got = fetch_succeeded_jobs(
        api_v4_url="https://gitlab.example/api/v4",
        project_id="42",
        commit_sha="abc123",
        fetch_json=_fake_fetch,
    )
    assert got == frozenset({"python-lint", "python-typecheck", "integration-pg19"})
    assert seen_urls[0] == (
        "https://gitlab.example/api/v4/projects/42/pipelines?sha=abc123&status=success&per_page=100"
    )

    # Missing env vars -> fail closed (empty set -> full suite).
    assert fetch_succeeded_jobs(api_v4_url="", project_id="42", commit_sha="abc") == frozenset()

    # Network / HTTP errors -> fail closed.
    def _boom(_url: str) -> object:
        raise urllib.error.URLError("offline")

    failed = fetch_succeeded_jobs(
        api_v4_url="https://gitlab.example/api/v4",
        project_id="42",
        commit_sha="abc123",
        fetch_json=_boom,
    )
    assert failed == frozenset()
    full_suite = select_remaining_jobs(failed)
    assert set(full_suite) == set(VERIFY_JOBS) | {"build-dist"}
    doc = _parse_gitlab_yaml(render_verify_suite(failed, ci_path=_REPO_CI))
    assert _job_names(doc) == set(full_suite)
    dist_job = doc["build-dist"]
    assert isinstance(dist_job, dict)
    assert dist_job["needs"] == []


def test_verify_release_writes_verify_suite_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CI_API_V4_URL", raising=False)
    monkeypatch.delenv("CI_PROJECT_ID", raising=False)
    monkeypatch.delenv("CI_COMMIT_SHA", raising=False)

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "pgdorm"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    init_path = tmp_path / "python" / "pgdorm" / "__init__.py"
    init_path.parent.mkdir(parents=True)
    init_path.write_text('__version__ = "0.1.0"\n', encoding="utf-8")
    (tmp_path / ".gitlab-ci.yml").write_text(_REPO_CI.read_text(encoding="utf-8"), encoding="utf-8")

    from ci_dedup import write_verify_suite_file

    suite_out = tmp_path / "verify-suite.yml"
    verify_release(tag="v0.1.0", check_commits=False, root=tmp_path)
    write_verify_suite_file(suite_out, ci_path=tmp_path / ".gitlab-ci.yml")
    doc = _parse_gitlab_yaml(suite_out.read_text(encoding="utf-8"))
    assert _job_names(doc) == set(VERIFY_JOBS) | {"build-dist"}


def _rule_conditions(job: object) -> list[object]:
    assert isinstance(job, dict)
    return [rule["if"] for rule in job["rules"]]


def test_only_release_tags_publish() -> None:
    doc = _parse_gitlab_yaml(_REPO_CI.read_text(encoding="utf-8"))
    on_tag = _rule_conditions({"rules": [doc[".is-release-tag"]]})
    for name in (
        "verify-release",
        "build-release-dist",
        "release-smoke-test",
        "pages",
        "publish-pypi",
        "gitlab-release",
    ):
        assert _rule_conditions(doc[name]) == on_tag, name

    workflow = doc["workflow"]
    assert set(on_tag) < set(_rule_conditions(workflow))
    for name in ("plan-verify-suite", "run-verify-suite", "security-audit"):
        conditions = _rule_conditions(doc[name])
        assert set(on_tag) < set(conditions), name
        assert any("$CI_DEFAULT_BRANCH" in str(cond) for cond in conditions), name


def test_child_pipeline_avoids_server_side_ci_project_dir_uv_cache_expansion() -> None:
    root_doc = _parse_gitlab_yaml(_REPO_CI.read_text(encoding="utf-8"))
    root_vars = root_doc["variables"]
    assert isinstance(root_vars, dict)
    uv_cache_dir = root_vars["UV_CACHE_DIR"]
    assert isinstance(uv_cache_dir, str)
    assert "CI_PROJECT_DIR" not in uv_cache_dir
    assert not uv_cache_dir.startswith("/")

    bridge = root_doc["run-verify-suite"]
    assert isinstance(bridge, dict)
    trigger = bridge["trigger"]
    assert isinstance(trigger, dict)
    forward = trigger["forward"]
    assert isinstance(forward, dict)
    assert forward["yaml_variables"] is False
    assert forward["pipeline_variables"] is True

    rendered = render_verify_suite(set(), ci_path=_REPO_CI)
    child_doc = _parse_gitlab_yaml(rendered)
    child_vars = child_doc["variables"]
    assert isinstance(child_vars, dict)
    assert child_vars["UV_CACHE_DIR"] == uv_cache_dir
