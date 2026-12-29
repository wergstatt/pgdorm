"""Single-pass AST repo linter (~0.9s): subprocess allowlist & Python 3.14+ invariants.

Usage:
    uv run --no-sync python tools/repo_lint.py
"""

import ast
import sys
import time
from collections.abc import Sequence
from functools import cache
from pathlib import Path
from typing import Annotated

import typer

from repo_lint_rules import (
    ALLOWED_BINARIES,
    BANNED_BINARIES,
    CORE_BENCH_FILES,
    PSQL_SUBPROCESS_ALLOWLIST,
    REPO_ROOT,
    TY_IGNORE_BOUNDARY_THRESHOLD,
    LintIssue,
    LintLimits,
    LintReport,
    check_cli_no_getattr,
    check_coverage_pragmas,
    check_dataclass_rules,
    check_getattr_hygiene,
    check_getattr_never_return,
    check_imports,
    check_indented_sql,
    check_no_compile_value_error,
    check_no_duplicate_protocols,
    check_no_internal_typed_dict,
    check_no_json_table_columns,
    check_no_path_str_union,
    check_non_narrowing_assert,
    check_raw_sql_ast,
    check_redundant_asyncio_mark,
    check_str_subscript,
    check_subprocess,
    check_ty_ignore_comments,
    check_type_checking_guard,
    check_type_ignore_comments,
    check_typing_boundaries,
    count_ast_object_params,
    count_public_objects,
    load_lint_limits,
)

__all__ = [
    "ALLOWED_BINARIES",
    "BANNED_BINARIES",
    "CORE_BENCH_FILES",
    "PSQL_SUBPROCESS_ALLOWLIST",
    "REPO_ROOT",
    "SCAN_DIRS",
    "LintIssue",
    "LintLimits",
    "LintReport",
    "lint_file",
    "lint_file_issues",
    "lint_repo",
    "lint_repo_cached",
    "lint_repo_report",
    "load_lint_limits",
    "main",
]

SCAN_DIRS: tuple[str, ...] = (
    "python",
    "tests",
    "examples",
    "tools",
    "bench",
)


def _walk_node_rules(tree: ast.AST, rel: str, out: list[LintIssue]) -> None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            check_imports(node, rel, out)
        elif isinstance(node, ast.Call):
            check_subprocess(node, rel, out)
        elif isinstance(node, ast.Subscript):
            check_str_subscript(node, rel, out)
        elif isinstance(node, ast.If):
            check_type_checking_guard(node, rel, out)
        elif isinstance(node, ast.Assert):
            check_non_narrowing_assert(node, rel, out)


def _lint_file_full(
    path: Path,
    *,
    root: Path = REPO_ROOT,
    require_ty_ignore_boundary: bool = False,
) -> tuple[list[LintIssue], int, int, int, int]:
    rel = path.relative_to(root).as_posix()
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text, filename=rel)
    issues: list[LintIssue] = []

    if path.suffix == ".pyi":
        check_no_internal_typed_dict(tree, rel, issues)
        return issues, 0, 0, 0, 0

    lines = text.splitlines()
    skip_bench = rel.startswith("bench/") and rel not in CORE_BENCH_FILES
    check_type_ignore_comments(text, rel, issues)
    ty_ignores = check_ty_ignore_comments(
        text,
        lines,
        rel,
        issues,
        require_pkg_boundary=require_ty_ignore_boundary,
        skip_bench=skip_bench,
    )
    coverage_pragmas = check_coverage_pragmas(text, lines, rel, issues)
    check_indented_sql(tree, rel, issues)
    _walk_node_rules(tree, rel, issues)
    check_dataclass_rules(tree, rel, issues)
    check_raw_sql_ast(tree, rel, issues)
    check_cli_no_getattr(tree, rel, issues)
    check_redundant_asyncio_mark(tree, rel, issues)
    check_no_internal_typed_dict(tree, rel, issues)
    check_no_json_table_columns(tree, rel, issues)
    check_no_path_str_union(tree, rel, issues)
    check_no_compile_value_error(tree, rel, issues)
    check_getattr_never_return(tree, rel, issues)
    casts = check_typing_boundaries(tree, lines, rel, issues)
    getattrs = check_getattr_hygiene(tree, lines, rel, issues)
    return issues, casts, ty_ignores, coverage_pragmas, getattrs


def lint_file_issues(
    path: Path,
    *,
    root: Path = REPO_ROOT,
    require_ty_ignore_boundary: bool = False,
) -> tuple[list[LintIssue], int]:
    issues, casts, _, _, _ = _lint_file_full(
        path, root=root, require_ty_ignore_boundary=require_ty_ignore_boundary
    )
    return issues, casts


def lint_file(path: Path, *, root: Path = REPO_ROOT) -> list[str]:
    issues, _ = lint_file_issues(path, root=root)
    return [i.format() for i in issues]


def _collect_scan_files(root: Path, dirs: Sequence[str]) -> list[Path]:
    files: list[Path] = []
    for dirname in dirs:
        base = root / dirname
        if base.is_dir():
            files.extend(sorted(base.rglob("*.py")))
    return files


def _check_repo_caps(
    *,
    limits: LintLimits,
    total_casts: int,
    total_ty_ignores: int,
    total_coverage_pragmas: int,
    public_objects: int,
    ast_objects: int,
    total_getattrs: int,
    issues: list[LintIssue],
) -> None:
    if total_casts > limits.typing_casts:
        issues.append(
            LintIssue(
                rule="typing-casts-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"typing.cast(...) count regressed to {total_casts} "
                    f"(budget: <= {limits.typing_casts})"
                ),
            )
        )
    if total_ty_ignores > limits.ty_ignores:
        issues.append(
            LintIssue(
                rule="ty-ignores-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"`# ty: ignore[...]` count regressed to {total_ty_ignores} "
                    f"(budget: <= {limits.ty_ignores})"
                ),
            )
        )
    if limits.coverage_pragmas is not None and total_coverage_pragmas > limits.coverage_pragmas:
        issues.append(
            LintIssue(
                rule="coverage-pragmas-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"`# pragma: no cover` count regressed to {total_coverage_pragmas} "
                    f"(budget: <= {limits.coverage_pragmas})"
                ),
            )
        )
    if public_objects > limits.typing_public_objects:
        issues.append(
            LintIssue(
                rule="typing-public-objects-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"public-API `object` annotation count regressed to {public_objects} "
                    f"(budget: <= {limits.typing_public_objects})"
                ),
            )
        )
    if limits.typing_ast_objects is not None and ast_objects > limits.typing_ast_objects:
        issues.append(
            LintIssue(
                rule="typing-ast-objects-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"stmt/query/source/target `object` parameter count regressed to {ast_objects} "
                    f"(budget: <= {limits.typing_ast_objects})"
                ),
            )
        )
    if limits.getattr_calls is not None and total_getattrs > limits.getattr_calls:
        issues.append(
            LintIssue(
                rule="getattr-calls-cap",
                path="python/pgdorm",
                line=1,
                message=(
                    f"getattr(...) count regressed to {total_getattrs} "
                    f"(budget: <= {limits.getattr_calls})"
                ),
            )
        )


def lint_repo_report(*, root: Path = REPO_ROOT, dirs: Sequence[str] = SCAN_DIRS) -> LintReport:
    limits = load_lint_limits(root)
    require_boundary = limits.ty_ignores <= TY_IGNORE_BOUNDARY_THRESHOLD
    files = _collect_scan_files(root, dirs)
    issues: list[LintIssue] = []
    total_casts = 0
    total_ty_ignores = 0
    total_coverage_pragmas = 0
    total_getattrs = 0
    for path in files:
        file_issues, casts, ty_ignores, coverage_pragmas, getattrs = _lint_file_full(
            path, root=root, require_ty_ignore_boundary=require_boundary
        )
        issues.extend(file_issues)
        total_casts += casts
        total_ty_ignores += ty_ignores
        total_coverage_pragmas += coverage_pragmas
        total_getattrs += getattrs
    pkg_root = root / "python" / "pgdorm"
    scan_pkg = "python" in dirs and pkg_root.is_dir()
    if scan_pkg:
        check_no_duplicate_protocols(pkg_root, root=root, out=issues)
    public_objects = count_public_objects(pkg_root) if scan_pkg else 0
    ast_objects = count_ast_object_params(pkg_root) if scan_pkg else 0
    _check_repo_caps(
        limits=limits,
        total_casts=total_casts,
        total_ty_ignores=total_ty_ignores,
        total_coverage_pragmas=total_coverage_pragmas,
        public_objects=public_objects,
        ast_objects=ast_objects,
        total_getattrs=total_getattrs,
        issues=issues,
    )
    return LintReport(
        file_count=len(files),
        issues=tuple(issues),
        typing_cast_count=total_casts,
        ty_ignore_count=total_ty_ignores,
        coverage_pragma_count=total_coverage_pragmas,
        public_object_count=public_objects,
        ast_object_param_count=ast_objects,
        getattr_call_count=total_getattrs,
    )


@cache
def lint_repo_cached(root: Path = REPO_ROOT) -> LintReport:
    return lint_repo_report(root=root)


def lint_repo(*, root: Path = REPO_ROOT, dirs: Sequence[str] = SCAN_DIRS) -> tuple[int, list[str]]:
    report = lint_repo_report(root=root, dirs=dirs)
    return report.file_count, [i.format() for i in report.issues]


_APP = typer.Typer(
    name="repo_lint.py",
    help="Single-pass AST linter for subprocess allowlist and Python 3.14+ invariants.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    dirs: Annotated[
        list[str] | None, typer.Argument(help="Optional subdirectories to scan.")
    ] = None,
) -> None:
    t0 = time.monotonic()
    count, errors = lint_repo(dirs=dirs or SCAN_DIRS)
    elapsed = time.monotonic() - t0
    if errors:
        print(f"Repo lint failed ({len(errors)} issue(s) across {count} files):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        raise typer.Exit(1)
    print(f"OK: {count} Python file(s) passed repo_lint in {elapsed:.2f}s.")


def main(argv: Sequence[str] | None = None) -> int:
    cmd = typer.main.get_command(_APP)
    try:
        cmd.main(
            args=list(argv) if argv is not None else None,
            prog_name=_APP.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
