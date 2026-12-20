"""Unit tests for `tools/repo_lint_rules.py` allowlist matching."""

import ast

import pytest

from repo_lint_rules import (
    STR_SUBSCRIPT_ALLOWLIST,
    LintIssue,
    check_str_subscript,
    check_subprocess,
    is_str_subscript_allowlisted,
)


def _first_subscript(source: str) -> ast.Subscript:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript):
            return node
    raise AssertionError("Expected a subscript AST node")


def test_str_subscript_allowlist_matches_bare_name_and_path_suffix() -> None:
    allowlist = frozenset({"_meta.py", "subpkg/_models.py", r"pkg\nested\_trace.py"})

    assert is_str_subscript_allowlisted("python/pgdorm/any/_meta.py", allowlist) is True
    assert is_str_subscript_allowlisted("python/pgdorm/subpkg/_models.py", allowlist) is True
    assert is_str_subscript_allowlisted("subpkg/_models.py", allowlist) is True
    assert is_str_subscript_allowlisted("python/pgdorm/pkg/nested/_trace.py", allowlist) is True

    # Sibling file with same basename or partial directory prefix must not match.
    assert is_str_subscript_allowlisted("python/pgdorm/other/_models.py", allowlist) is False
    assert is_str_subscript_allowlisted("python/pgdorm/my_subpkg/_models.py", allowlist) is False
    assert is_str_subscript_allowlisted("python/pgdorm/other/my_meta.py", allowlist) is False

    # Existing default allowlist entries stay backward-compatible.
    assert is_str_subscript_allowlisted("python/pgdorm/model/_models.py", STR_SUBSCRIPT_ALLOWLIST)


def test_check_str_subscript_respects_path_suffix_allowlist() -> None:
    node = _first_subscript("val = mapping['key']\n")
    allowlist = frozenset({"subpkg/_models.py"})

    allowed_issues: list[LintIssue] = []
    check_str_subscript(
        node, "python/pgdorm/subpkg/_models.py", allowed_issues, allowlist=allowlist
    )
    assert allowed_issues == []

    sibling_issues: list[LintIssue] = []
    check_str_subscript(node, "python/pgdorm/other/_models.py", sibling_issues, allowlist=allowlist)
    assert len(sibling_issues) == 1
    assert sibling_issues[0].rule == "str-subscript"
    assert sibling_issues[0].path == "python/pgdorm/other/_models.py"


def _first_call(source: str) -> ast.Call:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            return node
    raise AssertionError("Expected a call AST node")


@pytest.mark.parametrize(
    ("rel", "source", "expected_scope"),
    [
        ("tests/unit/test_a.py", "subprocess.run(['git', 'status'])", "unit-test"),
        ("tests/unit/test_a.py", "subprocess.run(['openssl', 'version'])", "unit-test"),
        ("tests/typing/test_a.py", "subprocess.run(['git', 'status'])", "unit-test"),
        ("tests/architecture/test_a.py", "subprocess.run(['git', 'status'])", "unit-test"),
        ("tests/integration/test_a.py", "subprocess.run(['git', 'status'])", "integration-test"),
        ("tests/docs/test_a.py", "subprocess.run(['git', 'status'])", "integration-test"),
        ("tests/test_support/helper.py", "subprocess.run(['git', 'status'])", "integration-test"),
        ("python/pgdorm/mod.py", "subprocess.run(['git', 'status'])", "library"),
        ("python/pgdorm/mod.py", "subprocess.run(['openssl', 'version'])", "library"),
        ("examples/demo.py", "subprocess.run(['git', 'status'])", "examples"),
        ("bench/run.py", "subprocess.run(['git', 'status'])", "bench"),
        ("tools/helper.py", "subprocess.run(['curl', 'https://example.invalid'])", "tools"),
    ],
)
def test_check_subprocess_rejects_unapproved_binary_per_scope(
    rel: str, source: str, expected_scope: str
) -> None:
    issues: list[LintIssue] = []
    check_subprocess(_first_call(source), rel, issues)
    assert len(issues) == 1
    assert issues[0].rule == "subprocess-binary"
    assert f"{expected_scope} scope" in issues[0].message


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        ("tests/unit/test_a.py", "subprocess.run([sys.executable, '-c', 'pass'])"),
        ("tests/integration/test_tls.py", "subprocess.run(['openssl', 'genrsa'])"),
        ("tests/docs/test_doc.py", "subprocess.run(['openssl', 'version'])"),
        ("tests/test_support/onboarding.py", "subprocess.run(['psql', 'dsn'])"),
        ("bench/server_counters.py", "subprocess.check_output(['ps', '-p', '1'])"),
        ("bench/run.py", "subprocess.check_output(['sysctl', '-n', 'hw.memsize'])"),
        ("tools/release.py", "subprocess.run(['git', 'status'])"),
    ],
)
def test_check_subprocess_allows_scoped_binaries(rel: str, source: str) -> None:
    issues: list[LintIssue] = []
    check_subprocess(_first_call(source), rel, issues)
    assert issues == []


def test_check_subprocess_rejects_banned_docker() -> None:
    issues: list[LintIssue] = []
    check_subprocess(_first_call("subprocess.run(['docker', 'ps'])"), "tools/helper.py", issues)
    assert len(issues) == 1
    assert issues[0].rule == "subprocess-binary"
    assert "banned subprocess binary 'docker'" in issues[0].message
