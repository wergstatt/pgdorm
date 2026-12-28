"""Offline diff & static import-graph impact analyzer and selective test runner.

Uses pure Python stdlib AST parsing and VCS unified diffs (`jj` / `git`) with zero database
or `pgdorm` runtime dependency.

Usage:
    uv run --no-sync python tools/impact.py
    uv run --no-sync python tools/impact.py --files python/pgdorm/query/_clauses/_select_cols.py
    uv run --no-sync python tools/impact.py --symbol ReturningRef
    uv run --no-sync python tools/impact.py --stack --run
"""

import ast
import json
import os
import re
import shlex
import subprocess
import sys
from collections import defaultdict, deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from subproc import run_git, run_jj

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_TEST_HOPS = 4

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".jj",
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".cache",
        ".research",
        "site",
        "dist",
    }
)
_FILE_HEADER_OLD_RE = re.compile(r"^--- (?:a/)?(.+)$")
_FILE_HEADER_NEW_RE = re.compile(r"^\+\+\+ (?:b/)?(.+)$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")
_SPAN_ITEM_RE = re.compile(r"^(~?)(\d+)(?:-(\d+))?$")
_MULTI_OPT_FLAGS: frozenset[str] = frozenset({"--files", "--symbol"})

app = typer.Typer(
    name="impact.py",
    help="Offline AST import-graph impact analysis and fast inner-loop test runner.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ImpactReport:
    changed_files: tuple[str, ...]
    seed_symbols: tuple[str, ...]
    py_unit_tests: tuple[str, ...]
    py_integration_tests: tuple[str, ...]
    py_docs_tests: tuple[str, ...]
    py_changed_code: tuple[str, ...]
    test_node_ids: tuple[str, ...] = ()
    diff_range: str = ""
    source: str = "offline"

    def to_dict(self) -> dict[str, object]:
        return {
            "changed_files": list(self.changed_files),
            "seed_symbols": list(self.seed_symbols),
            "py_unit_tests": list(self.py_unit_tests),
            "py_integration_tests": list(self.py_integration_tests),
            "py_docs_tests": list(self.py_docs_tests),
            "test_node_ids": list(self.test_node_ids),
            "diff_range": self.diff_range,
            "source": self.source,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class _DefSpan:
    name: str
    start: int
    end: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _FileIndex:
    rel: str
    module: str
    defs: tuple[_DefSpan, ...]
    imports: frozenset[str]
    refs: frozenset[str]
    test_funcs: tuple[_DefSpan, ...]


def _format_hunk_ranges(
    _old_start: int, old_count: int, new_start: int, new_count: int
) -> list[str]:
    if new_count > 0:
        new_end = new_start + new_count - 1
        return [f"{new_start}-{new_end}" if new_end > new_start else str(new_start)]
    if old_count > 0:
        return [f"~{max(1, new_start)}"]
    return []


def _record_hunk(
    line: str, cur_old: str | None, cur_file: str, spans: dict[str, list[str]]
) -> None:
    m_hunk = _HUNK_RE.match(line)
    if not m_hunk or cur_old is None:
        return
    old_s = int(m_hunk.group(1))
    old_c = int(m_hunk.group(2)) if m_hunk.group(2) is not None else 1
    new_s = int(m_hunk.group(3))
    new_c = int(m_hunk.group(4)) if m_hunk.group(4) is not None else 1
    spans[cur_file].extend(_format_hunk_ranges(old_s, old_c, new_s, new_c))


def _parse_diff_line_range(
    line: str,
    cur_old: str | None,
    cur_file: str | None,
    spans_by_file: dict[str, list[str]],
) -> tuple[str | None, str | None]:
    m_old = _FILE_HEADER_OLD_RE.match(line)
    if m_old:
        raw = m_old.group(1).strip()
        return (None if raw == "/dev/null" else raw), None
    m_new = _FILE_HEADER_NEW_RE.match(line)
    if m_new:
        raw = m_new.group(1).strip()
        path = cur_old if raw == "/dev/null" else raw
        if path is not None:
            spans_by_file.setdefault(path, [])
        return cur_old, path
    if cur_file is not None and cur_file in spans_by_file:
        _record_hunk(line, cur_old, cur_file, spans_by_file)
    return cur_old, cur_file


def _parse_diff_specs(diff_text: str) -> list[str]:
    spans_by_file: dict[str, list[str]] = {}
    cur_old: str | None = None
    cur_file: str | None = None
    deleted_files: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith("+++ /dev/null") and cur_old is not None:
            deleted_files.add(cur_old)
        cur_old, cur_file = _parse_diff_line_range(line, cur_old, cur_file, spans_by_file)
    out: list[str] = []
    for path, parts in spans_by_file.items():
        if path in deleted_files or not parts:
            out.append(path)
        else:
            out.append(f"{path}:{','.join(parts)}")
    return out


def _collect_jj_diff(root: Path, *, from_rev: str | None, stack: bool) -> tuple[str, str]:
    if stack:
        base = from_rev or "main@origin"
        proc = run_jj(["--no-pager", "diff", "--git", "--from", base, "--to", "@"], cwd=root)
        return (proc.stdout if proc.returncode == 0 else ""), f"{base}..@"
    if from_rev:
        proc = run_jj(["--no-pager", "diff", "--git", "--from", from_rev], cwd=root)
        return (proc.stdout if proc.returncode == 0 else ""), f"{from_rev}..@"
    proc = run_jj(["--no-pager", "diff", "--git"], cwd=root)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout, "@"
    parent = run_jj(["--no-pager", "diff", "--git", "-r", "@-"], cwd=root)
    return (parent.stdout if parent.returncode == 0 else ""), "@-"


def _collect_vcs_diff(root: Path, *, from_rev: str | None, stack: bool) -> tuple[str, str]:
    if (root / ".jj").exists():
        return _collect_jj_diff(root, from_rev=from_rev, stack=stack)
    if (root / ".git").exists():
        base = from_rev or ("origin/main" if stack else "HEAD")
        proc = run_git(["diff", "--unified=0", base], cwd=root)
        return (proc.stdout if proc.returncode == 0 else ""), f"{base}..WORKTREE"
    return "", ""


def detect_changed_specs(
    root: Path,
    *,
    from_rev: str | None = None,
    to_rev: str | None = None,
    stack: bool = False,
) -> tuple[list[str], str]:
    _ = to_rev
    diff_text, diff_range = _collect_vcs_diff(root, from_rev=from_rev, stack=stack)
    if not diff_text.strip():
        return [], diff_range
    return _parse_diff_specs(diff_text), diff_range


def _parse_file_spec(spec: str) -> tuple[str, tuple[tuple[int, int], ...]]:
    cleaned = spec.strip().lstrip("./")
    if ":" not in cleaned:
        return cleaned, ()
    rel, raw_ranges = cleaned.split(":", 1)
    ranges: list[tuple[int, int]] = []
    for part in raw_ranges.split(","):
        m = _SPAN_ITEM_RE.match(part.strip())
        if not m:
            continue
        start = int(m.group(2))
        end = int(m.group(3)) if m.group(3) else start
        ranges.append((start, end))
    return rel, tuple(ranges)


def _module_from_rel(rel: str) -> str:
    stripped = rel
    if stripped.startswith("python/"):
        stripped = stripped.removeprefix("python/")
    if stripped.endswith("/__init__.py"):
        stripped = stripped.removesuffix("/__init__.py")
    elif stripped.endswith(".py"):
        stripped = stripped.removesuffix(".py")
    elif stripped.endswith(".pyi"):
        stripped = stripped.removesuffix(".pyi")
    return stripped.replace("/", ".")


def _record_import_from(node: ast.ImportFrom, imports: set[str], refs: set[str]) -> None:
    mod = node.module or ""
    if mod:
        imports.add(mod)
    for alias in node.names:
        if mod:
            imports.add(f"{mod}.{alias.name}")
        refs.add(alias.name)


def _extract_imports_and_refs(tree: ast.AST) -> tuple[frozenset[str], frozenset[str]]:
    imports: set[str] = set()
    refs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
                refs.add(alias.asname or alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom):
            _record_import_from(node, imports, refs)
        elif isinstance(node, ast.Name):
            refs.add(node.id)
        elif isinstance(node, ast.Attribute):
            refs.add(node.attr)
    return frozenset(imports), frozenset(refs)


def _index_python_file(root: Path, path: Path) -> _FileIndex | None:
    rel = path.relative_to(root).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=rel)
    except SyntaxError:
        return None
    defs: list[_DefSpan] = []
    tests: list[_DefSpan] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            span = _DefSpan(name=stmt.name, start=stmt.lineno, end=stmt.end_lineno or stmt.lineno)
            defs.append(span)
            if stmt.name.startswith("test_") and isinstance(
                stmt, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                tests.append(span)
    imports, refs = _extract_imports_and_refs(tree)
    return _FileIndex(
        rel=rel,
        module=_module_from_rel(rel),
        defs=tuple(defs),
        imports=imports,
        refs=refs,
        test_funcs=tuple(tests),
    )


def _iter_repo_py_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for top in ("python", "tests", "examples", "tools", "bench"):
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if any(part in _SKIP_DIRS for part in p.relative_to(root).parts):
                continue
            out.append(p)
    return out


def _py_changed(files: Sequence[str], *, root: Path) -> tuple[str, ...]:
    return tuple(
        f
        for f in files
        if f.endswith((".py", ".pyi")) and not f.startswith("docs/") and (root / f).is_file()
    )


def _build_reverse_edges(
    by_rel: dict[str, _FileIndex],
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    mod_to_rel = {info.module: rel for rel, info in by_rel.items()}
    rev_deps: dict[str, set[str]] = defaultdict(set)
    sym_users: dict[str, set[str]] = defaultdict(set)
    for rel, info in by_rel.items():
        for imp in info.imports:
            target = mod_to_rel.get(imp)
            if target is None and "." in imp:
                target = mod_to_rel.get(imp.rsplit(".", 1)[0])
            if target is not None and target != rel:
                rev_deps[target].add(rel)
        for ref in info.refs:
            sym_users[ref].add(rel)
    return rev_deps, sym_users


def _matching_defs(info: _FileIndex, ranges: tuple[tuple[int, int], ...]) -> set[str]:
    if not ranges:
        return {d.name for d in info.defs}
    hit = {
        d.name for d in info.defs if any(d.start <= end and d.end >= start for start, end in ranges)
    }
    return hit or {d.name for d in info.defs}


def _collect_seeds(
    by_rel: dict[str, _FileIndex],
    sym_users: dict[str, set[str]],
    files: Sequence[str],
    symbols: Sequence[str],
) -> tuple[list[str], set[str], set[str]]:
    changed_files: list[str] = []
    seed_syms: set[str] = {s.strip() for s in symbols if s.strip()}
    frontier: set[str] = set()
    for spec in files:
        rel, ranges = _parse_file_spec(spec)
        if not rel:
            continue
        changed_files.append(rel)
        info = by_rel.get(rel)
        if info is not None:
            frontier.add(rel)
            seed_syms.update(_matching_defs(info, ranges))
    for sym in seed_syms:
        for rel, info in by_rel.items():
            if any(d.name == sym for d in info.defs):
                frontier.add(rel)
        frontier.update(sym_users.get(sym, ()))
    return sorted(set(changed_files)), seed_syms, frontier


def _bfs_impacted(
    rev_deps: dict[str, set[str]],
    seed_files: set[str],
    *,
    max_depth: int,
) -> set[str]:
    visited = set(seed_files)
    queue: deque[tuple[str, int]] = deque((f, 0) for f in seed_files)
    while queue:
        cur, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for nxt in rev_deps.get(cur, ()):
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, depth + 1))
    return visited


def _classify_test_file(
    rel: str,
    info: _FileIndex | None,
    changed_files: set[str],
    seed_syms: set[str],
    unit_t: set[str],
    int_t: set[str],
    docs_t: set[str],
    node_ids: set[str],
) -> None:
    if rel.startswith("tests/integration/"):
        int_t.add(rel)
    elif rel.startswith(("tests/unit/", "tests/architecture/", "tests/typing/")):
        unit_t.add(rel)
    elif rel.startswith("tests/docs/"):
        docs_t.add(rel)
    if info is not None and (info.refs & seed_syms or rel in changed_files):
        for fn in info.test_funcs:
            node_ids.add(f"{rel}::{fn.name}")


def _classify_impacted(
    root: Path,
    by_rel: dict[str, _FileIndex],
    changed_files: Sequence[str],
    visited: set[str],
    seed_syms: set[str],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    unit_t: set[str] = set()
    int_t: set[str] = set()
    docs_t: set[str] = set()
    node_ids: set[str] = set()
    changed_set = set(changed_files)
    if any(f.startswith("docs/") for f in changed_files):
        docs_t.add("tests/docs/test_docsgen.py")
    for rel in visited:
        if not (root / rel).is_file():
            continue
        p = Path(rel)
        if rel.startswith("examples/") and p.suffix == ".py" and not p.name.startswith("_"):
            docs_t.add(f"tests/docs/test_examples.py -k {p.stem}")
        if rel.startswith("tests/") and p.name.startswith("test_"):
            _classify_test_file(
                rel, by_rel.get(rel), changed_set, seed_syms, unit_t, int_t, docs_t, node_ids
            )
    return (
        tuple(sorted(unit_t)),
        tuple(sorted(int_t)),
        tuple(sorted(docs_t)),
        tuple(sorted(node_ids)),
    )


def _match_docs_by_symbol(root: Path, seed_syms: set[str]) -> bool:
    docs_dir = root / "docs"
    if not docs_dir.is_dir() or not seed_syms:
        return False
    for md in docs_dir.rglob("*.md"):
        words = set(_IDENT_RE.findall(md.read_text(encoding="utf-8", errors="replace")))
        if words & seed_syms:
            return True
    return False


def compute_impact(
    root: Path = REPO_ROOT,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = MAX_TEST_HOPS,
    diff_range: str = "",
) -> ImpactReport:
    """Compute impacted tests and changed code purely offline via Python AST."""
    resolved = root.resolve()
    by_rel: dict[str, _FileIndex] = {}
    for path in _iter_repo_py_files(resolved):
        parsed = _index_python_file(resolved, path)
        if parsed is not None:
            by_rel[parsed.rel] = parsed
    rev_deps, sym_users = _build_reverse_edges(by_rel)
    changed_files, seed_syms, frontier = _collect_seeds(by_rel, sym_users, files, symbols)
    visited = _bfs_impacted(rev_deps, frontier, max_depth=max_depth)
    unit_t, int_t, docs_t, node_ids = _classify_impacted(
        resolved, by_rel, changed_files, visited, seed_syms
    )
    if not docs_t and _match_docs_by_symbol(resolved, seed_syms):
        docs_t = ("tests/docs/test_docsgen.py",)
    return ImpactReport(
        changed_files=tuple(changed_files),
        seed_symbols=tuple(sorted(seed_syms)),
        py_unit_tests=unit_t,
        py_integration_tests=int_t,
        py_docs_tests=docs_t,
        py_changed_code=_py_changed(changed_files, root=resolved),
        test_node_ids=node_ids,
        diff_range=diff_range,
        source="offline",
    )


def _build_commands(
    report: ImpactReport, *, include_integration: bool, include_docs: bool = False
) -> list[tuple[str, list[str]]]:
    py = [sys.executable, "-m"]
    cmds: list[tuple[str, list[str]]] = []
    if report.py_unit_tests:
        cmds.append(
            (
                f"pytest unit ({len(report.py_unit_tests)} files)",
                [*py, "pytest", "-q", *report.py_unit_tests],
            )
        )
    if include_integration and report.py_integration_tests:
        cmds.append(
            (
                f"pytest integration ({len(report.py_integration_tests)} files)",
                [*py, "pytest", "-q", *report.py_integration_tests],
            )
        )
    if include_docs:
        for target in report.py_docs_tests:
            cmds.append((f"pytest docs ({target})", [*py, "pytest", "-q", *shlex.split(target)]))
    if report.py_changed_code:
        cmds.append(("ruff check (changed)", [*py, "ruff", "check", *report.py_changed_code]))
        cmds.append(("repo_lint", [sys.executable, "tools/repo_lint.py"]))
    return cmds


def _print_list_section(title: str, items: Sequence[str]) -> None:
    if not items:
        return
    print(f"\n{title} ({len(items)}):")
    for item in items:
        print(f"  {item}")


def _print_report(
    report: ImpactReport, *, include_integration: bool, include_docs: bool = False
) -> None:
    if report.diff_range:
        print(f"[diff: {report.diff_range}]")
    changed = ", ".join(report.changed_files) or "(none)"
    print(f"Changed files ({len(report.changed_files)}, source={report.source}): {changed}")
    _print_list_section("Impacted Python unit/arch/typing tests", report.py_unit_tests)
    _print_list_section("Impacted Python integration tests", report.py_integration_tests)
    _print_list_section("Impacted docs tests", report.py_docs_tests)
    cmds = _build_commands(
        report, include_integration=include_integration, include_docs=include_docs
    )
    _print_list_section("Suggested fast inner-loop commands", [" ".join(argv) for _, argv in cmds])


def _run_commands(root: Path, cmds: Sequence[tuple[str, list[str]]]) -> int:
    for label, argv in cmds:
        env = os.environ.copy()
        if root != REPO_ROOT:
            py_dir = str(root / "python")
            existing = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{py_dir}:{existing}" if existing else py_dir
        print(f"==> {label}")
        proc = subprocess.run(argv, cwd=root, env=env, check=False)
        if proc.returncode != 0:
            print(f"FAILED: {label} (exit {proc.returncode})", file=sys.stderr)
            return proc.returncode
    return 0


def _expand_multi_opts(args: Sequence[str]) -> list[str]:
    """Allow both `--files a b` and `--files a --files b`."""
    out: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        out.append(tok)
        if tok in _MULTI_OPT_FLAGS:
            i += 1
            if i < len(args) and not args[i].startswith("-"):
                out.append(args[i])
                i += 1
                while i < len(args) and not args[i].startswith("-"):
                    out.extend((tok, args[i]))
                    i += 1
            continue
        i += 1
    return out


@app.command()
def _run_cli(
    *,
    files: Annotated[
        list[str] | None, typer.Option("--files", help="Workspace-relative file paths.")
    ] = None,
    symbol: Annotated[
        list[str] | None, typer.Option("--symbol", help="Symbol names to analyze.")
    ] = None,
    from_rev: Annotated[str | None, typer.Option("--from", help="Diff base revision.")] = None,
    stack: Annotated[
        bool, typer.Option("--stack", help="Diff full current commit stack against main.")
    ] = False,
    root: Annotated[Path, typer.Option("--root", help="Repository root directory.")] = REPO_ROOT,
    run: Annotated[
        bool, typer.Option("--run", help="Run suggested fast inner-loop checks.")
    ] = False,
    integration: Annotated[
        bool, typer.Option("--integration", help="Include impacted live-PG integration tests.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")] = False,
) -> None:
    resolved_root = root.resolve()
    diff_range = ""
    if files:
        target_files = list(files)
    elif symbol:
        target_files = []
    else:
        target_files, diff_range = detect_changed_specs(
            resolved_root, from_rev=from_rev, stack=stack
        )
    report = compute_impact(
        resolved_root,
        files=target_files,
        symbols=symbol or (),
        diff_range=diff_range,
    )
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _print_report(report, include_integration=integration)
    if run:
        rc = _run_commands(
            resolved_root,
            _build_commands(report, include_integration=integration),
        )
        if rc != 0:
            raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    raw = list(argv) if argv is not None else sys.argv[1:]
    cmd = typer.main.get_command(app)
    try:
        cmd.main(
            args=_expand_multi_opts(raw),
            prog_name=app.info.name,
            standalone_mode=True,
        )
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
