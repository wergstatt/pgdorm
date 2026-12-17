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
    mr_succeeded = (set(VERIFY_JOBS) - {"rust-checks-release"}) | {"rust-checks", "build-dev-wheel"}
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
    tier0 = {"python-lint", "python-typecheck", "docs-check", "rust-checks"}
    remaining = select_remaining_jobs(tier0)
    expected = {
        "build-dev-wheel",
        "unit-and-architecture",
        "wheel-smoke-test",
        "freethreaded-315t",
        "integration-pg19",
        "integration-pg18-smoke",
        "docs-examples",
        "coverage-combine",
        "rust-coverage-combine",
        "integration-pgbouncer",
        "sql-coverage-combine",
        "bench-regression",
    }
    assert set(remaining) == expected
    assert remaining[0] == "build-dev-wheel"

    rendered = render_verify_suite(tier0, ci_path=_REPO_CI)
    doc = _parse_gitlab_yaml(rendered)
    assert "stages" in doc
    assert "variables" in doc
    assert _job_names(doc) == expected
    for key, val in doc.items():
        if isinstance(val, dict) and key not in _TOP_LEVEL_KEYWORDS:
            assert "rules" not in val, f"{key} should not carry parent rules in child pipeline"
    wheel_job = doc["build-dev-wheel"]
    assert isinstance(wheel_job, dict)
    assert wheel_job["needs"] == []


def test_ci_dedup_coverage_combine_retains_cov_producers_and_wheel_gating() -> None:
    # Missing coverage-combine + integration-pg19 must retain unit + docs-examples too.
    partial = (set(VERIFY_JOBS) - {"integration-pg19", "coverage-combine"}) | {"rust-checks"}
    remaining = set(select_remaining_jobs(partial))
    assert remaining >= COVERAGE_JOBS
    assert "build-dev-wheel" in remaining
    assert "python-lint" not in remaining

    # Missing only docs-check (no wheel consumer) omits build-dev-wheel.
    only_docs_missing = (set(VERIFY_JOBS) - {"docs-check", "rust-checks-release"}) | {"rust-checks"}
    assert select_remaining_jobs(only_docs_missing) == ("docs-check",)


def test_ci_dedup_fetch_succeeded_jobs_and_fail_closed() -> None:
    seen_urls: list[str] = []

    def _fake_fetch(url: str) -> object:
        seen_urls.append(url)
        if "/pipelines?" in url:
            return [{"id": 101}, {"id": 202}]
        if "/pipelines/101/jobs" in url:
            return [
                {"name": "python-lint", "status": "success"},
                {"name": "rust-checks", "status": "failed"},
            ]
        if "/pipelines/202/jobs" in url:
            return [
                {"name": "rust-checks", "status": "success"},
                {"name": "docs-check", "status": "manual"},
            ]
        raise AssertionError(f"Unexpected URL: {url}")

    got = fetch_succeeded_jobs(
        api_v4_url="https://gitlab.example/api/v4",
        project_id="42",
        commit_sha="abc123",
        fetch_json=_fake_fetch,
    )
    assert got == frozenset({"python-lint", "rust-checks"})
    assert seen_urls[0] == (
        "https://gitlab.example/api/v4/projects/42/pipelines?sha=abc123&status=success&per_page=100"
    )

    # Missing env vars -> fail closed (empty set -> full 12-job suite).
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
    assert set(full_suite) == set(VERIFY_JOBS) | {"build-dev-wheel"}
    doc = _parse_gitlab_yaml(render_verify_suite(failed, ci_path=_REPO_CI))
    assert _job_names(doc) == set(full_suite)
    rust_rel = doc["rust-checks-release"]
    assert isinstance(rust_rel, dict)
    assert rust_rel["needs"] == []


def test_verify_release_writes_verify_suite_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CI_API_V4_URL", raising=False)
    monkeypatch.delenv("CI_PROJECT_ID", raising=False)
    monkeypatch.delenv("CI_COMMIT_SHA", raising=False)

    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = []\n\n[workspace.package]\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (tmp_path / "Cargo.lock").write_text(
        '[[package]]\nname = "pgdorm-py"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (tmp_path / ".gitlab-ci.yml").write_text(_REPO_CI.read_text(encoding="utf-8"), encoding="utf-8")

    from ci_dedup import write_verify_suite_file

    suite_out = tmp_path / "verify-suite.yml"
    verify_release(tag="v0.1.0", check_commits=False, root=tmp_path)
    write_verify_suite_file(suite_out, ci_path=tmp_path / ".gitlab-ci.yml")
    doc = _parse_gitlab_yaml(suite_out.read_text(encoding="utf-8"))
    assert _job_names(doc) == set(VERIFY_JOBS) | {"build-dev-wheel"}
