import shlex
import subprocess
import tomllib
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from tools.verify_tasks import build_tasks

from repo_lint import lint_repo_cached
from repo_lint_subproc import INTEGRATION_TEST_ALLOWED_BINARIES, UNIT_TEST_ALLOWED_BINARIES
from tests.architecture._common import REPO_ROOT
from tests.test_support.hermetic import check_subprocess_event


def test_no_future_annotations_import() -> None:
    """Enforce native Python 3.14+ PEP 649 (forbid `from __future__ import annotations`)."""
    hits = lint_repo_cached().errors_for("future-annotations")
    assert not hits, (
        "`from __future__ import annotations` is forbidden (Python 3.14+ PEP 649 is native):\n  "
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


def _assert_mypy_consumer_override() -> None:
    """CI runs mypy with `--no-install-project`; keep `pgdorm.*` silent like site-packages."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    overrides = pyproject.get("tool", {}).get("mypy", {}).get("overrides", [])
    has_override = any(
        isinstance(ov, dict)
        and ov.get("follow_imports") == "silent"
        and set(ov.get("module", ())) >= {"pgdorm", "pgdorm.*"}
        for ov in overrides
    )
    assert has_override, (
        "pyproject.toml must set [[tool.mypy.overrides]] module=['pgdorm', 'pgdorm.*'] "
        "follow_imports='silent' so CI (--no-install-project) matches installed wheel semantics"
    )


def test_ci_and_pre_commit_typecheck_parity(tmp_path: Path) -> None:
    """`.gitlab-ci.yml`, `.pre-commit-config.yaml`, and `verify_tasks` share typecheck roots."""
    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    ci_lines = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8").splitlines()
    in_job = False
    ci_scripts: list[str] = []
    for line in ci_lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_job = line.startswith("python-typecheck:")
        elif in_job and line.lstrip().startswith("- "):
            ci_scripts.append(line.lstrip().removeprefix("- ").strip())

    verify_by_name = {
        t.name: " ".join(t.cmd) for t in build_tasks(stage="pre-push", cpus=4, cov_dir=tmp_path)
    }
    for hook_id, tool, needle in (
        ("ty-check", "ty", "ty check"),
        ("pyright-check", "basedpyright", "basedpyright"),
        ("mypy-check", "mypy", "mypy"),
    ):
        pc_targets = _extract_cmd_targets(_find_hook_entry(pc_lines, hook_id), tool)
        ci_cmd = next((s for s in ci_scripts if needle in s), None)
        assert ci_cmd is not None, f"{needle!r} missing from .gitlab-ci.yml python-typecheck"
        assert _extract_cmd_targets(ci_cmd, tool) == pc_targets, (
            f"CI and pre-commit `{needle}` targets drifted"
        )
        assert _extract_cmd_targets(verify_by_name[hook_id], tool) == pc_targets, (
            f"verify_tasks and pre-commit `{needle}` targets drifted"
        )
    _assert_mypy_consumer_override()


def test_ci_and_pre_push_pgbouncer_parity() -> None:
    """`pre-push` (`tools/verify.py`) mirrors CI `integration-pgbouncer`."""
    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    entry = _find_hook_entry(pc_lines, "verify-pre-push")
    assert "tools/verify.py" in entry

    verify_text = (REPO_ROOT / "tools/verify_tasks.py").read_text(encoding="utf-8")
    assert '"pytest-pgbouncer"' in verify_text
    assert '"--pgbouncer"' in verify_text
    assert '"--pg=19"' in verify_text
    assert '"--dist=worksteal"' in verify_text

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "\nintegration-pgbouncer:\n" in ci_text
    job_body = ci_text.split("\nintegration-pgbouncer:\n", 1)[1].split("\n\n", 1)[0]
    assert "--pgbouncer" in job_body
    assert "--dist=worksteal" in job_body


def test_ci_publish_pypi_signs_pep740_attestations() -> None:
    """`publish-pypi` must sign PEP 740 attestations and pass `dist/*` to `uv publish`."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    job_body = ci_text.split("\npublish-pypi:\n", 1)[1].split("\ngitlab-release:\n", 1)[0]
    assert "SIGSTORE_ID_TOKEN:" in job_body
    assert "pypi-attestations sign dist/*.whl dist/*.tar.gz" in job_body
    assert "--no-build" in job_body
    assert "uv publish --trusted-publishing always dist/*" in job_body
    assert job_body.index("pypi-attestations sign") < job_body.index("uv publish")


def test_cargo_members_inherit_workspace_metadata_and_deps() -> None:
    """Every workspace crate inherits metadata, lints, and deps from root `Cargo.toml`."""
    root_cargo = tomllib.loads((REPO_ROOT / "Cargo.toml").read_text(encoding="utf-8"))
    members: list[str] = root_cargo["workspace"]["members"]
    required_pkg_fields = (
        "version",
        "edition",
        "rust-version",
        "license",
        "repository",
        "homepage",
    )

    for member in members:
        manifest = tomllib.loads((REPO_ROOT / member / "Cargo.toml").read_text(encoding="utf-8"))
        pkg = manifest["package"]
        for field in required_pkg_fields:
            assert pkg.get(field) == {"workspace": True}, (
                f"{member}/Cargo.toml [package].{field} must inherit from workspace"
            )
        assert manifest.get("lints") == {"workspace": True}, (
            f"{member}/Cargo.toml must set `[lints] workspace = true`"
        )
        for dep_section in ("dependencies", "dev-dependencies", "build-dependencies"):
            for dep_name, spec in manifest.get(dep_section, {}).items():
                msg = f"{member}/Cargo.toml [{dep_section}].{dep_name} must use `workspace = true`"
                assert isinstance(spec, dict), msg
                assert spec.get("workspace") is True, msg


def test_no_manual_changelog_and_gitlab_releases_url() -> None:
    """Release notes are commit-generated in CI; no hand-maintained `CHANGELOG.md`."""
    assert not (REPO_ROOT / "CHANGELOG.md").exists(), (
        "CHANGELOG.md must not be committed; release notes are generated from Conventional Commits"
    )
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    changelog_url: str = pyproject["project"]["urls"]["Changelog"]
    assert changelog_url.endswith("/-/releases"), (
        f"pyproject.toml Changelog URL must point to GitLab Releases, got {changelog_url!r}"
    )


def test_ci_uses_locked_uv_sync_and_cargo() -> None:
    """CI must pass `--locked` (and `--no-build` for `uv sync`) to lockfile commands."""
    ci_lines = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8").splitlines()
    for lineno, raw in enumerate(ci_lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "uv sync " in line:
            assert "--locked" in line, f".gitlab-ci.yml:{lineno} `uv sync` missing `--locked`"
            assert "--no-build" in line, f".gitlab-ci.yml:{lineno} `uv sync` missing `--no-build`"
        if "cargo clippy " in line or "cargo llvm-cov " in line:
            assert "--locked" in line, f".gitlab-ci.yml:{lineno} cargo command missing `--locked`"
        if "maturin build " in line:
            assert "--locked" in line, f".gitlab-ci.yml:{lineno} `maturin build` missing `--locked`"


def _is_ci_linux_wheel(url: str, cp_tag: str) -> bool:
    filename = url.rsplit("/", 1)[-1]
    if "none-any" in filename:
        return True
    is_linux = "manylinux" in filename or "linux_x86_64" in filename
    is_compat_py = f"{cp_tag}-" in filename or "abi3" in filename or "py3-" in filename
    return is_linux and "x86_64" in filename and is_compat_py


def test_uv_lock_has_prebuilt_wheels_for_ci_linux() -> None:
    """Every active locked package (except workspace packages and `pywin32`) ships CI wheels."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    excluded = {
        ov["name"]
        for ov in lock.get("manifest", {}).get("overrides", [])
        if ov.get("marker") == "sys_platform == 'never'"
    }
    lock_req = str(lock.get("requires-python", ""))
    required_tags = ["cp315"]
    if lock_req and SpecifierSet(lock_req).contains("3.14"):
        required_tags.insert(0, "cp314")

    missing: list[str] = []
    for pkg in lock.get("package", []):
        name: str = pkg["name"]
        if name in {"pgdorm", "pywin32"} or name in excluded:
            continue
        wheels = [w["url"] for w in pkg.get("wheels", [])]
        for cp_tag in required_tags:
            if not any(_is_ci_linux_wheel(url, cp_tag) for url in wheels):
                missing.append(f"{name}=={pkg.get('version', '?')} ({cp_tag})")
    assert not missing, (
        "uv.lock packages missing prebuilt x86_64 Linux wheels for "
        f"{', '.join(required_tags)}:\n  " + "\n  ".join(missing)
    )


def _extract_ci_job_scripts(ci_lines: list[str], job_name: str) -> list[str]:
    in_job = False
    scripts: list[str] = []
    for line in ci_lines:
        if line and not line[0].isspace() and not line.startswith("#"):
            in_job = line.startswith(f"{job_name}:")
        elif in_job and line.lstrip().startswith("- "):
            scripts.append(line.lstrip().removeprefix("- ").strip())
    return scripts


def test_ci_and_pre_commit_tool_tests_cover_all_tool_suites() -> None:
    """Every `tools/test_*.py` runs in pre-commit `release-tool-tests` and CI `python-lint`."""
    tool_tests = sorted(
        str(p.relative_to(REPO_ROOT)) for p in (REPO_ROOT / "tools").glob("test_*.py")
    )
    assert tool_tests, "No tools/test_*.py files found"

    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    pc_entry = _find_hook_entry(pc_lines, "release-tool-tests")

    ci_lines = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8").splitlines()
    ci_lint_body = "\n".join(_extract_ci_job_scripts(ci_lines, "python-lint"))

    missing_pc = [t for t in tool_tests if t not in pc_entry]
    missing_ci = [t for t in tool_tests if t not in ci_lint_body]
    assert not missing_pc, f".pre-commit-config.yaml release-tool-tests missing: {missing_pc}"
    assert not missing_ci, f".gitlab-ci.yml python-lint missing: {missing_ci}"


def test_ci_docs_check_watches_synced_python_and_test_sources() -> None:
    """`docs-check` watches `python/pgdorm/**/*` and `tests/**/*` for synced doc regions."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    job_body = ci_text.split("\ndocs-check:\n", 1)[1].split("\n\n", 1)[0]
    assert "- python/pgdorm/**/*" in job_body
    assert "- tests/**/*" in job_body


def test_ci_mr_gate_is_non_blocking_and_separated_from_lint() -> None:
    """MR `rust-checks` runs in `lint` and `approve-and-run-integration` stays non-blocking."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    gate_body = ci_text.split("\napprove-and-run-integration:\n", 1)[1].split("\n\n", 1)[0]
    assert "allow_failure: true" in gate_body
    rust_body = ci_text.split("\nrust-checks:\n", 1)[1].split("\n\n", 1)[0]
    assert "stage: lint" in rust_body


def test_no_docker_cli_subprocess_in_tests_or_tools() -> None:
    """Forbid unapproved or banned (`docker`/`psql`) subprocess calls across the repo."""
    hits = lint_repo_cached().errors_for("subprocess-binary")
    assert not hits, (
        "Use `docker.from_env()` (`docker-py`) / `load_sql_schema(...)` instead of "
        "unapproved/banned subprocess CLIs:\n  " + "\n  ".join(hits)
    )


def test_pre_push_includes_coverage_combine_and_wheel_smoke(tmp_path: Path) -> None:
    """`pre-push` enforces docs-anchored `coverage combine == 100%`, `wheel-smoke`, `repo-lint`."""
    tasks = {t.name: t for t in build_tasks(stage="pre-push", cpus=8, cov_dir=tmp_path)}
    expected = {
        "origin-main-ancestry",
        "pytest-unit",
        "pytest-docs",
        "pytest-integration",
        "coverage-combine",
        "wheel-smoke",
        "repo-lint",
    }
    assert expected <= set(tasks)
    combine = tasks["coverage-combine"]
    assert set(combine.deps) == {"pytest-unit", "pytest-docs", "pytest-integration"}
    assert "--fail-under=100" in " ".join(combine.cmd)
    assert tasks["archmap-fresh"].lock_group == "cargo"


def test_coverage_paths_remap_ci_wheel_site_packages() -> None:
    """`coverage combine` must remap installed wheel paths back to `python/pgdorm`."""
    from coverage.files import PathAliases

    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    paths_cfg = pyproject["tool"]["coverage"]["paths"]["source"]
    assert paths_cfg[0] == "python/pgdorm"
    assert "*/site-packages/pgdorm" in paths_cfg

    aliases = PathAliases()
    for pattern in paths_cfg[1:]:
        aliases.add(pattern, paths_cfg[0])
    mapped = aliases.map(
        "/builds/wergstatt/pgdorm/.venv/lib/python3.15/site-packages/pgdorm/__init__.py"
    )
    assert mapped.endswith("python/pgdorm/__init__.py")


def test_ci_and_pre_push_dist_smoke_parity() -> None:
    """Local `pre-push` and CI wheel/release smoke share `tools/dist_smoke_check.py`."""
    verify_text = (REPO_ROOT / "tools/verify_tasks.py").read_text(encoding="utf-8")
    assert "tools/dist_smoke_check.py" in verify_text
    assert "maturin sdist" in verify_text
    assert "docsgen-check" in verify_text

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "python3 tools/dist_smoke_check.py --dist-dir dist --mode dev" in ci_text
    assert "python3 tools/dist_smoke_check.py --dist-dir dist --mode release" in ci_text


def test_ci_and_pre_push_rust_cov_parity() -> None:
    """Pre-commit, `pre-push`, and CI all share `tools/rust_cov_check.py`."""
    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    pc_entry = _find_hook_entry(pc_lines, "rust-cov-check")
    assert "tools/rust_cov_check.py" in pc_entry

    verify_text = (REPO_ROOT / "tools/verify_tasks.py").read_text(encoding="utf-8")
    assert '"cargo-llvm-cov"' in verify_text
    assert '"tools/rust_cov_check.py"' in verify_text

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "python3 tools/rust_cov_check.py --cobertura rust-coverage.xml" in ci_text
    assert '"rust-coverage-combine"' in verify_text
    assert '"tools/rust_cov_ffi.py"' in verify_text
    assert "python3 tools/rust_cov_ffi.py combine-ci" in ci_text


def test_ci_and_pre_push_sql_cov_and_zero_dep_testing_parity(tmp_path: Path) -> None:
    """`pre-push` and CI enforce zero-pytest `pgdorm.testing` smoke and `sql-coverage-combine`."""
    tasks = {t.name: t for t in build_tasks(stage="pre-push", cpus=8, cov_dir=tmp_path)}
    wheel_cmd = " ".join(tasks["wheel-smoke"].cmd)
    assert "pgdorm.testing" in wheel_cmd
    assert "'pytest' not in sys.modules" in wheel_cmd

    sql_combine = tasks["sql-coverage-combine"]
    assert set(sql_combine.deps) == {"pytest-docs", "pytest-integration", "pytest-pgbouncer"}
    sql_combine_cmd = " ".join(sql_combine.cmd)
    assert "tools/sql_cov_combine.py" in sql_combine_cmd
    assert "--fail-on-unprobeable" in sql_combine_cmd
    for task_name in ("pytest-docs", "pytest-integration", "pytest-pgbouncer"):
        cmd_str = " ".join(tasks[task_name].cmd)
        assert "--pgdorm-sql-cov" in cmd_str
        assert "--pgdorm-sql-cov-source=pgdorm" in cmd_str

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "\nsql-coverage-combine:\n" in ci_text
    sql_combine_job = ci_text.split("\nsql-coverage-combine:\n", 1)[1].split("\n\n", 1)[0]
    assert "python tools/sql_cov_combine.py" in sql_combine_job
    assert "--fail-on-unprobeable" in sql_combine_job
    assert "assert 'pytest' not in sys.modules" in ci_text
    for job_name in ("integration-pg19", "docs-examples", "integration-pgbouncer"):
        job_body = ci_text.split(f"\n{job_name}:\n", 1)[1].split("\n\n", 1)[0]
        assert "--pgdorm-sql-cov" in job_body
        assert "--pgdorm-sql-cov-source=pgdorm" in job_body


def test_ci_rls_bootstrap_grants_parity() -> None:
    """CI PG service jobs grant the same RLS role data + default sequence privileges as conftest."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    for job_name, role in (
        ("docs-examples", "pgdorm_rls_user"),
        ("bench-regression", "bench_rls_user"),
    ):
        job_body = ci_text.split(f"\n{job_name}:\n", 1)[1].split("\n\n", 1)[0]
        assert f"GRANT pg_read_all_data, pg_write_all_data TO {role};" in job_body
        assert f"GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO {role};" in job_body


def test_ci_macos_and_windows_wheels_are_mandatory_release_gates() -> None:
    """macOS arm64 and Windows x86_64 wheel builds block `release-smoke-test` and `publish-pypi`."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    smoke_body = ci_text.split("\nrelease-smoke-test:\n", 1)[1].split("\n\n", 1)[0]
    publish_body = ci_text.split("\npublish-pypi:\n", 1)[1].split("\ngitlab-release:\n", 1)[0]

    for job_name in ("build-wheel-macos-arm64", "build-wheel-windows-x86_64"):
        body = ci_text.split(f"\n{job_name}:\n", 1)[1].split("\n\n", 1)[0]
        assert "- *is-default-or-release-branch" in body
        assert f"- job: {job_name}\n      artifacts: true" in smoke_body
        need = publish_body.split(f"- job: {job_name}", 1)[1].split("- job:", 1)[0]
        assert "artifacts: true" in need
        assert "optional: true" not in need


def test_ci_freethreaded_315t_and_pyright_jobs_wired(tmp_path: Path) -> None:
    """CI runs live 3.15t concurrency tests (on MR + release suite) and pyright surface checks."""
    from ci_dedup import VERIFY_JOBS, WHEEL_CONSUMERS

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert "\nfreethreaded-315t:\n" in ci_text
    ft_body = ci_text.split("\nfreethreaded-315t:\n", 1)[1].split("\n\n", 1)[0]
    assert "PGDORM_REQUIRE_FREETHREADED=1" in ft_body
    assert "test_freethreaded_concurrency.py" in ft_body
    assert "freethreaded-315t" in VERIFY_JOBS
    assert "freethreaded-315t" in WHEEL_CONSUMERS

    typecheck_scripts = _extract_ci_job_scripts(ci_text.splitlines(), "python-typecheck")
    assert any(
        "pyright" in s and "examples" in s and "tests/typing/test_pyright_surface.py" in s
        for s in typecheck_scripts
    ), "pyright check missing from .gitlab-ci.yml python-typecheck"
    assert any(
        "mypy" in s
        and "--strict" in s
        and "examples" in s
        and "tests/typing/test_pyright_surface.py" in s
        for s in typecheck_scripts
    ), "mypy --strict check missing from .gitlab-ci.yml python-typecheck"

    verify_tasks = {t.name: t for t in build_tasks(stage="pre-commit", cpus=4, cov_dir=tmp_path)}
    assert "pyright-check" in verify_tasks
    assert "examples" in verify_tasks["pyright-check"].cmd
    assert "tests/typing/test_pyright_surface.py" in verify_tasks["pyright-check"].cmd
    assert "mypy-check" in verify_tasks
    assert "--strict" in verify_tasks["mypy-check"].cmd
    assert "examples" in verify_tasks["mypy-check"].cmd
    assert "tests/typing/test_pyright_surface.py" in verify_tasks["mypy-check"].cmd


def _extract_apt_packages(ci_text: str, section_name: str) -> frozenset[str]:
    body = ci_text.split(f"\n{section_name}:\n", 1)[1].split("\n\n", 1)[0]
    pkgs: set[str] = set()
    for line in body.splitlines():
        if "apt-get install" not in line:
            continue
        after = line.split("apt-get install", 1)[1]
        for tok in shlex.split(after):
            if not tok.startswith("-"):
                pkgs.add(tok)
    return frozenset(pkgs)


def test_ci_container_binaries_match_scoped_subprocess_allowlists() -> None:
    """CI `apt-get install` packages match `repo_lint_subproc` container allowlists."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    assert _extract_apt_packages(ci_text, "unit-and-architecture") == UNIT_TEST_ALLOWED_BINARIES
    assert _extract_apt_packages(ci_text, ".integration-base") == INTEGRATION_TEST_ALLOWED_BINARIES


def test_ci_and_pre_push_codegraph_wheel_smoke_parity(tmp_path: Path) -> None:
    """`wheel-smoke`, `wheel-smoke-test`, and `release-smoke-test` smoke `[codegraph]`."""
    tasks = {t.name: t for t in build_tasks(stage="pre-push", cpus=8, cov_dir=tmp_path)}
    wheel_cmd = " ".join(tasks["wheel-smoke"].cmd)
    assert '"${whl}[codegraph]"' in wheel_cmd
    assert 'pgdorm-codegraph" --help >/dev/null' in wheel_cmd

    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    for job_name in ("wheel-smoke-test", "release-smoke-test"):
        job_body = ci_text.split(f"\n{job_name}:\n", 1)[1].split("\n\n", 1)[0]
        assert '"${whl}[codegraph]"' in job_body
        assert "pgdorm-codegraph --help >/dev/null" in job_body


def test_ci_and_pre_push_dual_abi_wheel_parity(tmp_path: Path) -> None:
    """CI and local `pre-push` build, clippy-check, and smoke-test both `abi3-py314` & `abi3t`."""
    ci_text = (REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8")
    dual_flag = "--no-default-features --features pyo3/extension-module,abi3t-py315"
    for job_name in (
        "build-dev-wheel",
        "build-wheel-linux-x86_64",
        "build-wheel-linux-aarch64",
        "build-wheel-musllinux-x86_64",
        "build-wheel-musllinux-aarch64",
        "build-wheel-macos-arm64",
        "build-wheel-windows-x86_64",
    ):
        job_body = ci_text.split(f"\n{job_name}:\n", 1)[1].split("\n\n", 1)[0]
        assert dual_flag in job_body, f"{job_name} missing abi3t-py315 build command"

    for smoke_job in ("wheel-smoke-test", "release-smoke-test"):
        job_body = ci_text.split(f"\n{smoke_job}:\n", 1)[1].split("\n\n", 1)[0]
        assert "--python 3.14" in job_body
        assert "--python 3.15" in job_body
        assert "--python 3.15t" in job_body
        assert "cp314-abi3" in job_body
        assert "cp315-abi3.abi3t" in job_body

    rust_base = ci_text.split("\n.rust-checks-base:\n", 1)[1].split("\n\n", 1)[0]
    assert "PYO3_CROSS_PYTHON_VERSION=3.14" in rust_base
    assert "PYO3_CROSS_PYTHON_VERSION=3.15" in rust_base
    assert "--no-default-features --features abi3t-py315" in rust_base

    pc_lines = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8").splitlines()
    assert "--no-default-features --features abi3t-py315" in _find_hook_entry(
        pc_lines, "cargo-clippy"
    )

    tasks = {t.name: t for t in build_tasks(stage="pre-push", cpus=8, cov_dir=tmp_path)}
    assert "--no-default-features --features abi3t-py315" in " ".join(tasks["cargo-clippy"].cmd)
    wheel_cmd = " ".join(tasks["wheel-smoke"].cmd)
    assert dual_flag in wheel_cmd
    assert "--python 3.14" in wheel_cmd
    assert "cp314-abi3" in wheel_cmd
    assert "cp315-abi3.abi3t" in wheel_cmd


def test_hermetic_subprocess_guard_blocks_host_binary() -> None:
    """Runtime audit hook blocks host binaries absent from minimal CI containers."""
    host_sh = str(Path("/") / "bin" / "sh")
    with pytest.raises(RuntimeError, match="CI container hermeticity violation"):
        subprocess.run([host_sh, "-c", "exit 0"], check=False)
    with pytest.raises(RuntimeError, match="CI container hermeticity violation"):
        check_subprocess_event(None, ["/usr/bin/git", "--version"], "tests/unit/test_sample.py")
