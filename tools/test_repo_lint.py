"""Unit tests for `tools/repo_lint_rules.py` allowlist matching."""

import ast
from pathlib import Path

import pytest

from repo_lint import lint_repo_report
from repo_lint_rules import (
    STR_SUBSCRIPT_ALLOWLIST,
    LintIssue,
    check_coverage_pragmas,
    check_getattr_hygiene,
    check_getattr_never_return,
    check_str_subscript,
    check_subprocess,
    check_ty_ignore_comments,
    collect_public_object_hits,
    count_public_objects,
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


def test_ty_ignore_rules_enforce_bare_tools_and_pkg_boundary() -> None:
    # 1. Bare ty-ignore comments are rejected repo-wide (comments only, never string literals).
    src_bare = 'msg = "# ty: ignore inside string literal is fine"\nx = 1  # ty: ignore\n'
    bare_issues: list[LintIssue] = []
    assert check_ty_ignore_comments(src_bare, src_bare.splitlines(), "tests/t.py", bare_issues) == 0
    assert [(i.rule, i.line) for i in bare_issues] == [("ty-ignore-bare", 2)]

    # 2. Bracketed ty-ignore directives are forbidden in tools/.
    src_tools = "x: int = 'bad'  # ty: ignore[invalid-assignment]\n"
    tools_issues: list[LintIssue] = []
    assert (
        check_ty_ignore_comments(src_tools, src_tools.splitlines(), "tools/mod.py", tools_issues)
        == 0
    )
    assert [(i.rule, i.line) for i in tools_issues] == [("tools-no-ty-ignore", 1)]

    # 3. In python/pgdorm/, `# typing-boundary:` is enforced when `require_pkg_boundary=True`.
    src_pkg = (
        "# typing-boundary: documented external boundary\n"
        "a = 1  # ty: ignore[invalid-assignment]\n"
        "b = 2  # ty: ignore[invalid-assignment]\n"
    )
    no_req_issues: list[LintIssue] = []
    assert (
        check_ty_ignore_comments(
            src_pkg,
            src_pkg.splitlines(),
            "python/pgdorm/m.py",
            no_req_issues,
            require_pkg_boundary=False,
        )
        == 2
    )
    assert no_req_issues == []

    req_issues: list[LintIssue] = []
    assert (
        check_ty_ignore_comments(
            src_pkg,
            src_pkg.splitlines(),
            "python/pgdorm/m.py",
            req_issues,
            require_pkg_boundary=True,
        )
        == 2
    )
    assert [(i.rule, i.line) for i in req_issues] == [("typing-boundary-ty-ignore", 3)]


def test_getattr_never_return_catches_raising_only_and_allows_proxies() -> None:
    src = """
from typing import Never

class GoodRaising:
    def __getattr__(self, name: Never) -> Never:
        raise AttributeError(name)

class BadRaisingReturn:
    def __getattr__(self, name: str) -> object:
        raise AttributeError(name)

class BadRaisingParam:
    def __getattr__(self, name: str) -> Never:
        raise AttributeError(name)

class GoodProxy:
    def __getattr__(self, name: str) -> object:
        if name.startswith("_"):
            raise AttributeError(name)
        return name
"""
    issues: list[LintIssue] = []
    check_getattr_never_return(ast.parse(src), "python/pgdorm/mod.py", issues)
    assert [(i.rule, i.line) for i in issues] == [
        ("getattr-never-return", 9),
        ("getattr-never-return", 13),
    ]


def test_public_object_collector_and_repo_caps(tmp_path: Path) -> None:
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text(
        "from pgdorm._impl import PublicBox, public_fn, overloaded_fn\n"
        '__all__ = ["PublicBox", "overloaded_fn", "public_fn"]\n',
        encoding="utf-8",
    )
    (pkg / "_impl.py").write_text(
        "from typing import overload\n"
        "class _Base:\n"
        "    def inherited_leak(self, x: object) -> None:\n"
        "        pass\n"
        "class PublicBox(_Base):\n"
        "    def __eq__(self, other: object) -> bool:\n"
        "        return False\n"
        "    def _private_ok(self, raw: object) -> object:\n"
        "        return raw\n"
        "    def run(self, stmt: Executable[object]) -> None:\n"
        "        pass\n"
        "    def leak(self, val: object) -> list[object]:\n"
        "        return [val]\n"
        "@overload\n"
        "def overloaded_fn(x: int) -> int: ...\n"
        "@overload\n"
        "def overloaded_fn(x: str) -> str: ...\n"
        "def overloaded_fn(x: object) -> object:\n"
        "    return x\n"
        "def public_fn(x: object) -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )
    # Expected hits: _Base.inherited_leak (1), PublicBox.leak param+ret (2), public_fn (1) = 4.
    # Exempted: __eq__, _private_ok, Executable[object], overloaded_fn runtime impl.
    hits = collect_public_object_hits(pkg)
    assert len(hits) == 4
    assert count_public_objects(pkg) == 4

    budget_dir = tmp_path / "tools" / "archmap"
    budget_dir.mkdir(parents=True)
    (budget_dir / "budget.toml").write_text(
        "[limits]\n"
        "function_args = 8\n"
        "function_cognitive = 15\n"
        "typing_casts = 12\n"
        "ty_ignores = 0\n"
        "typing_public_objects = 2\n"
        "typing_ast_objects = 1\n",
        encoding="utf-8",
    )
    (pkg / "_ign.py").write_text(
        "from pathlib import Path\n"
        "def bad(stmt: object, query: object, path: Path | str | None = None) -> None:\n"
        "    x: int = 1  # ty: ignore[invalid-assignment]\n"
        "    _ = (stmt, query, path, x)\n",
        encoding="utf-8",
    )
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    assert report.ty_ignore_count == 1
    assert report.public_object_count == 4
    assert report.ast_object_param_count == 2
    assert report.errors_for("ty-ignores-cap")
    assert report.errors_for("typing-boundary-ty-ignore")
    assert report.errors_for("typing-public-objects-cap")
    assert report.errors_for("typing-ast-objects-cap")
    assert report.errors_for("no-path-str-union")


def _run_getattr_check(
    source: str, rel: str = "python/pgdorm/query/_x.py"
) -> tuple[int, list[str]]:
    tree = ast.parse(source, filename=rel)
    issues: list[LintIssue] = []
    count = check_getattr_hygiene(tree, source.splitlines(), rel, issues)
    return count, [i.rule for i in issues]


def test_check_getattr_hygiene_flags_dunder_or_chain_and_private_probes() -> None:
    count, rules = _run_getattr_check(
        "def f(tbl: object, spec: object, pool: object) -> object:\n"
        "    a = getattr(tbl, '__pg_columns__', {})\n"
        "    b = getattr(spec, 'pk_order', ()) or getattr(spec, 'pk_columns', ())\n"
        "    c = getattr(pool, '_engine', None)\n"
        "    return (a, b, c)\n"
    )
    assert count == 4
    assert sorted(rules) == [
        "getattr-or-chain",
        "getattr-pg-dunder",
        "getattr-private-attr",
    ]


def test_check_getattr_hygiene_allows_dynamic_stdlib_and_documented_boundaries() -> None:
    count, rules = _run_getattr_check(
        "def f(obj: object, name: str) -> object:\n"
        "    a = getattr(obj, name, None)\n"
        "    b = getattr(obj, '__annotations__', {})\n"
        "    c = getattr(obj, '_fields', ())\n"
        "    d = getattr(obj, '_pgdorm_test_failed', False)\n"
        "    m = getattr(obj, '__pg_meta__', None)  # getattr-boundary: TableInfo probe\n"
        "    return (a, b, c, d, m)\n"
    )
    assert count == 5
    assert rules == []
    # Outside python/pgdorm/ the rule does not run.
    non_pkg_count, non_pkg_rules = _run_getattr_check(
        "x = getattr(t, '__pg_table__', '')\n", rel="tests/unit/test_x.py"
    )
    assert non_pkg_count == 0
    assert non_pkg_rules == []


def test_lint_repo_report_enforces_getattr_calls_cap(tmp_path: Path) -> None:
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "_sample.py").write_text(
        "def f(o: object, k: str) -> object:\n    return getattr(o, k, None)\n",
        encoding="utf-8",
    )
    budget_dir = tmp_path / "tools" / "archmap"
    budget_dir.mkdir(parents=True)
    (budget_dir / "budget.toml").write_text(
        "[limits]\nfunction_args = 8\nfunction_cognitive = 15\n"
        "typing_casts = 5\ngetattr_calls = 0\n",
        encoding="utf-8",
    )
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    assert report.getattr_call_count == 1
    assert report.errors_for("getattr-calls-cap")


def test_check_coverage_pragmas_requires_reason_inside_pkg_only() -> None:
    src = (
        'msg = "# pragma: no cover inside string literal is fine"\n'
        "def f(x: int) -> int:\n"
        "    if x == 1:  # pragma: no cover\n"
        "        return 1\n"
        "    if x == 2:  # pragma: no cover  # impossible sentinel\n"
        "        return 2\n"
        "    # coverage-boundary: unreachable fallback\n"
        "    if x == 3:  # pragma: no cover\n"
        "        return 3\n"
        "    s = '#'  # pragma: no cover  #   \n"
        "    return len(s) + x\n"
    )
    pkg_issues: list[LintIssue] = []
    assert check_coverage_pragmas(src, src.splitlines(), "python/pgdorm/m.py", pkg_issues) == 4
    assert [(i.rule, i.line) for i in pkg_issues] == [
        ("coverage-pragma-no-reason", 3),
        ("coverage-pragma-no-reason", 10),
    ]

    # Outside python/pgdorm/, pragmas are not restricted or counted.
    other_issues: list[LintIssue] = []
    assert check_coverage_pragmas(src, src.splitlines(), "tests/unit/test_m.py", other_issues) == 0
    assert other_issues == []


def test_lint_repo_report_enforces_coverage_pragmas_cap(tmp_path: Path) -> None:
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "_cov.py").write_text(
        "def f() -> None:\n    pass  # pragma: no cover  # dead stub\n",
        encoding="utf-8",
    )
    budget_dir = tmp_path / "tools" / "archmap"
    budget_dir.mkdir(parents=True)
    (budget_dir / "budget.toml").write_text(
        "[limits]\nfunction_args = 8\nfunction_cognitive = 15\n"
        "typing_casts = 5\ncoverage_pragmas = 0\n",
        encoding="utf-8",
    )
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    assert report.coverage_pragma_count == 1
    assert report.errors_for("coverage-pragmas-cap")


def test_lint_repo_report_rejects_duplicate_protocol_names(tmp_path: Path) -> None:
    pkg = tmp_path / "python" / "pgdorm"
    pkg.mkdir(parents=True)
    (pkg / "_a.py").write_text(
        "from typing import Protocol\nclass _Shared(Protocol):\n    x: int\n",
        encoding="utf-8",
    )
    (pkg / "_b.py").write_text(
        "from typing import Protocol\nclass _Shared(Protocol):\n    x: int\n"
        "class _Unique(Protocol):\n    y: str\n",
        encoding="utf-8",
    )
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    dups = report.errors_for("duplicate-protocol")
    assert len(dups) == 1
    assert "_Shared" in dups[0]
    assert "python/pgdorm/_a.py:2" in dups[0]
    assert "python/pgdorm/_b.py:2" in dups[0]


def test_lint_repo_report_rejects_private_dunder_all(tmp_path: Path) -> None:
    pkg = tmp_path / "python" / "pgdorm"
    (pkg / "model" / "_expr").mkdir(parents=True)
    (pkg / "__init__.py").write_text('X = 1\n__all__ = ["X"]\n', encoding="utf-8")
    (pkg / "model" / "__init__.py").write_text('Y = 2\n__all__ = ["Y"]\n', encoding="utf-8")
    (pkg / "model" / "_expr" / "__init__.py").write_text(
        'Z = 3\n__all__ = ["Z"]\n', encoding="utf-8"
    )
    (pkg / "model" / "_expr" / "_priv.py").write_text('W = 4\n__all__ = ["W"]\n', encoding="utf-8")
    report = lint_repo_report(root=tmp_path, dirs=("python",))
    errs = report.errors_for("no-private-dunder-all")
    assert len(errs) == 2
    assert any("python/pgdorm/model/_expr/__init__.py:2" in e for e in errs)
    assert any("python/pgdorm/model/_expr/_priv.py:2" in e for e in errs)
