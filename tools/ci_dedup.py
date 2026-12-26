"""Fail-closed SHA job deduplication and child pipeline rendering for GitLab CI."""

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from pathlib import Path

from _compat import frozendict

__all__ = [
    "COVERAGE_JOBS",
    "JOB_SATISFIERS",
    "SQL_COVERAGE_JOBS",
    "VERIFY_JOBS",
    "WHEEL_CONSUMERS",
    "fetch_succeeded_jobs",
    "render_verify_suite",
    "select_remaining_jobs",
    "write_verify_suite_file",
]

REPO_ROOT = Path(__file__).resolve().parent.parent

VERIFY_JOBS: tuple[str, ...] = (
    "python-lint",
    "python-typecheck",
    "docs-check",
    "rust-checks-release",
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
)

JOB_SATISFIERS: frozendict[str, frozenset[str]] = frozendict(
    {
        "rust-checks-release": frozenset({"rust-checks", "rust-checks-release"}),
    }
)

COVERAGE_JOBS: frozenset[str] = frozenset(
    {
        "unit-and-architecture",
        "docs-examples",
        "integration-pg19",
        "coverage-combine",
        "rust-coverage-combine",
    }
)

SQL_COVERAGE_JOBS: frozenset[str] = frozenset(
    {
        "docs-examples",
        "integration-pg19",
        "integration-pgbouncer",
        "sql-coverage-combine",
    }
)

WHEEL_CONSUMERS: frozenset[str] = frozenset(
    {
        "unit-and-architecture",
        "wheel-smoke-test",
        "freethreaded-315t",
        "integration-pg19",
        "integration-pg18-smoke",
        "docs-examples",
        "rust-coverage-combine",
        "integration-pgbouncer",
        "sql-coverage-combine",
        "bench-regression",
    }
)

_CHILD_TEMPLATES: tuple[str, ...] = (
    ".uv-cache",
    ".rust-cache",
    ".rust-toolchain",
    ".uv-python-base",
    ".integration-base",
    ".pg19-service-base",
    ".rust-checks-base",
)

_JOBS_WITH_PARENT_NEEDS: frozenset[str] = frozenset(
    {
        "rust-checks-release",
        "build-dev-wheel",
    }
)

_ALREADY_VERIFIED_JOB = """\
already-verified:
  image: alpine:3.21
  stage: test
  needs: []
  script:
    - 'echo "All verification jobs already succeeded on ${CI_COMMIT_SHA}; skipping duplicate run."'
"""


def _default_fetch_json(url: str, timeout: float = 10.0) -> object:
    # Unauthenticated GET: GitLab returns 401 on /pipelines with CI_JOB_TOKEN,
    # while public projects with public_jobs=true return 200 OK without a PAT.
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise ValueError(f"Unexpected HTTP status {resp.status} for {url}")
        return json.loads(resp.read().decode("utf-8"))


def _collect_pipeline_jobs(
    base_url: str,
    pipeline: object,
    getter: Callable[[str], object],
) -> set[str]:
    if not isinstance(pipeline, dict):
        return set()
    pid = pipeline.get("id")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return set()
    jobs = getter(f"{base_url}/pipelines/{pid}/jobs?per_page=100")
    if not isinstance(jobs, list):
        return set()
    return {
        name
        for job in jobs
        if isinstance(job, dict)
        and job.get("status") == "success"
        and isinstance((name := job.get("name")), str)
    }


def fetch_succeeded_jobs(
    *,
    api_v4_url: str | None = None,
    project_id: str | None = None,
    commit_sha: str | None = None,
    fetch_json: Callable[[str], object] | None = None,
) -> frozenset[str]:
    """Return job names that already succeeded on the exact commit SHA, failing closed."""
    api_url = (
        api_v4_url if api_v4_url is not None else os.environ.get("CI_API_V4_URL", "")
    ).rstrip("/")
    proj_id = project_id if project_id is not None else os.environ.get("CI_PROJECT_ID", "")
    sha = commit_sha if commit_sha is not None else os.environ.get("CI_COMMIT_SHA", "")
    if not api_url or not proj_id or not sha:
        return frozenset()

    getter = fetch_json or _default_fetch_json
    base = f"{api_url}/projects/{urllib.parse.quote(proj_id, safe='')}"
    pipelines_url = (
        f"{base}/pipelines?sha={urllib.parse.quote(sha, safe='')}&status=success&per_page=100"
    )
    try:
        pipelines = getter(pipelines_url)
        if not isinstance(pipelines, list):
            return frozenset()
        succeeded: set[str] = set()
        for pipe in pipelines:
            succeeded.update(_collect_pipeline_jobs(base, pipe, getter))
        return frozenset(succeeded)
    except urllib.error.URLError, TimeoutError, OSError, ValueError:
        return frozenset()


def select_remaining_jobs(succeeded: AbstractSet[str]) -> tuple[str, ...]:
    """Compute the verification jobs still required on this SHA, preserving artifact deps."""
    remaining: set[str] = set()
    for job in VERIFY_JOBS:
        satisfiers = JOB_SATISFIERS.get(job, frozenset({job}))
        if not (succeeded & satisfiers):
            remaining.add(job)

    if remaining & {"coverage-combine", "rust-coverage-combine"}:
        remaining.update(COVERAGE_JOBS)
    if "sql-coverage-combine" in remaining:
        remaining.update(SQL_COVERAGE_JOBS)

    if not remaining:
        return ()

    ordered: list[str] = []
    if remaining & WHEEL_CONSUMERS:
        ordered.append("build-dev-wheel")
    for job in VERIFY_JOBS:
        if job in remaining:
            ordered.append(job)
    return tuple(ordered)


def _trim_block_tail(lines: list[str]) -> str:
    end = len(lines)
    while end > 0 and (not lines[end - 1].strip() or lines[end - 1].startswith("#")):
        end -= 1
    return "\n".join(lines[:end])


def _extract_top_level_blocks(ci_text: str) -> dict[str, str]:
    blocks: dict[str, list[str]] = {}
    current_key: str | None = None
    for line in ci_text.splitlines():
        if line and not line[0].isspace() and not line.startswith("#") and ":" in line:
            current_key = line.split(":", 1)[0].strip()
            blocks[current_key] = [line]
        elif current_key is not None:
            blocks[current_key].append(line)
    return {key: _trim_block_tail(lines) for key, lines in blocks.items()}


def _is_two_space_key(line: str) -> bool:
    if not line.startswith("  ") or line.startswith("   "):
        return False
    stripped = line[2:]
    return bool(stripped) and not stripped.startswith(("-", "#")) and ":" in stripped


def _strip_subkey(block: str, subkey: str) -> str:
    prefix = f"  {subkey}:"
    out: list[str] = []
    skipping = False
    for line in block.splitlines():
        if skipping:
            if _is_two_space_key(line):
                skipping = False
            else:
                continue
        if line == prefix or line.startswith(f"{prefix} "):
            skipping = True
            continue
        out.append(line)
    return "\n".join(out).rstrip()


def _sanitize_job_block(job_name: str, block: str) -> str:
    cleaned = _strip_subkey(block, "rules")
    if job_name in _JOBS_WITH_PARENT_NEEDS:
        cleaned = _strip_subkey(cleaned, "needs") + "\n  needs: []"
    return cleaned


def render_verify_suite(
    succeeded: AbstractSet[str],
    *,
    ci_path: Path = REPO_ROOT / ".gitlab-ci.yml",
) -> str:
    """Render a valid GitLab CI child pipeline YAML for the remaining verification jobs."""
    blocks = _extract_top_level_blocks(ci_path.read_text(encoding="utf-8"))
    remaining = select_remaining_jobs(succeeded)

    header_parts = [
        "# Generated by tools/ci_dedup.py from .gitlab-ci.yml.",
        blocks["default"],
        blocks["stages"],
        blocks["variables"],
    ]

    if not remaining:
        header_parts.append(_ALREADY_VERIFIED_JOB.rstrip())
        return "\n\n".join(header_parts) + "\n"

    for tmpl in _CHILD_TEMPLATES:
        if tmpl in blocks:
            header_parts.append(_strip_subkey(blocks[tmpl], "rules"))

    for job in remaining:
        if job not in blocks:
            raise ValueError(f"Job {job!r} not found in {ci_path}")
        header_parts.append(_sanitize_job_block(job, blocks[job]))

    return "\n\n".join(header_parts) + "\n"


def write_verify_suite_file(
    out_path: Path,
    *,
    ci_path: Path = REPO_ROOT / ".gitlab-ci.yml",
) -> tuple[str, ...]:
    """Query succeeded jobs on the current SHA and write the child pipeline YAML."""
    succeeded = fetch_succeeded_jobs()
    remaining = select_remaining_jobs(succeeded)
    out_path.write_text(render_verify_suite(succeeded, ci_path=ci_path), encoding="utf-8")
    if remaining:
        print(f"Verify suite: scheduling {len(remaining)} job(s): {', '.join(remaining)}.")
    else:
        print("Verify suite: all verification jobs already succeeded on SHA (stub emitted).")
    return remaining
