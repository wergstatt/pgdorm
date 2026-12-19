"""Unit tests for `tools/repo_lint_rules.py` allowlist matching."""

import ast

from repo_lint_rules import (
    STR_SUBSCRIPT_ALLOWLIST,
    LintIssue,
    check_str_subscript,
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
