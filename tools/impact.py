"""Symbol-level impact analysis & fast inner-loop verifier powered by CodeGraph.

Bridges the PyO3 FFI boundary bidirectionally (`python/pgdorm/_pgdorm.pyi` <->
`crates/pgdorm-py/src/`) and avoids Python `__init__.py` barrel-import fan-out by
traversing symbol edges (`calls`, `references`, `instantiates`, `extends`, `implements`)
in `.codegraph/codegraph.db`.

Usage:
    uv run --no-sync python tools/impact.py
    uv run --no-sync python tools/impact.py --files python/pgdorm/query/_select_cols.py
    uv run --no-sync python tools/impact.py --symbol ReturningRef
    uv run --no-sync python tools/impact.py --run
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from impact_ffi import (
    PYI_PATH,
    DbSchema,
    FfiBridgeCtx,
    FfiHop,
    NodeRec,
    bridge_python_to_rust,
    bridge_rust_to_python,
    inspect_db_schema,
    iter_pyi_fallback_callers,
    parse_pyi_symbols,
    parse_pyo3_exports,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
RUSTUP_BIN = "/opt/homebrew/opt/rustup/bin"
SYMBOL_NODE_KINDS_JSON = json.dumps(
    ["class", "enum", "function", "method", "struct", "trait", "type_alias", "variable"]
)
SYMBOL_EDGE_KINDS_JSON = json.dumps(
    ["calls", "extends", "implements", "instantiates", "references"]
)
MAX_TEST_HOPS = 4
MAX_DISPLAY_HOPS = 25

_SQL_SEED_FILES = (
    "SELECT id, name, qualified_name, file_path FROM nodes "
    "WHERE file_path IN (SELECT value FROM json_each(?)) "
    "AND kind IN (SELECT value FROM json_each(?))",
    "SELECT id, name, name, file_path FROM nodes "
    "WHERE file_path IN (SELECT value FROM json_each(?)) "
    "AND kind IN (SELECT value FROM json_each(?))",
)
_SQL_SEED_SYMS = (
    "SELECT id, name, qualified_name, file_path FROM nodes "
    "WHERE (name IN (SELECT value FROM json_each(?)) "
    "OR qualified_name IN (SELECT value FROM json_each(?))) "
    "AND kind IN (SELECT value FROM json_each(?))",
    "SELECT id, name, name, file_path FROM nodes "
    "WHERE name IN (SELECT value FROM json_each(?)) AND kind IN (SELECT value FROM json_each(?))",
)
_SQL_STEP_REV = (
    "SELECT DISTINCT n.id, n.name, n.qualified_name, n.file_path "
    "FROM edges e JOIN nodes n ON n.id = e.source "
    "WHERE e.target = ? AND e.kind IN (SELECT value FROM json_each(?)) "
    "AND n.kind NOT IN ('file', 'import')",
    "SELECT DISTINCT n.id, n.name, n.name, n.file_path "
    "FROM edges e JOIN nodes n ON n.id = e.source "
    "WHERE e.target = ? AND e.kind IN (SELECT value FROM json_each(?)) "
    "AND n.kind NOT IN ('file', 'import')",
)
_SQL_STEP_FWD_CRATES = (
    "SELECT DISTINCT n.id, n.name, n.qualified_name, n.file_path "
    "FROM edges e JOIN nodes n ON n.id = e.target "
    "WHERE e.source = ? AND e.kind IN (SELECT value FROM json_each(?)) "
    "AND n.kind NOT IN ('file', 'import') AND n.file_path LIKE 'crates/%'",
    "SELECT DISTINCT n.id, n.name, n.name, n.file_path "
    "FROM edges e JOIN nodes n ON n.id = e.target "
    "WHERE e.source = ? AND e.kind IN (SELECT value FROM json_each(?)) "
    "AND n.kind NOT IN ('file', 'import') AND n.file_path LIKE 'crates/%'",
)

app = App(help="CodeGraph-backed symbol impact analysis and fast inner-loop test runner.")


@dataclass(frozen=True, kw_only=True, slots=True)
class ImpactReport:
    changed_files: tuple[str, ...]
    seed_symbols: tuple[str, ...]
    ffi_hops: tuple[FfiHop, ...]
    rust_crates: tuple[str, ...]
    rust_test_targets: tuple[tuple[str, str], ...]
    py_unit_tests: tuple[str, ...]
    py_integration_tests: tuple[str, ...]
    py_docs_tests: tuple[str, ...]
    py_changed_code: tuple[str, ...]
    needs_maturin: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "changed_files": list(self.changed_files),
            "seed_symbols": list(self.seed_symbols),
            "ffi_hops": [
                {"symbol": h.symbol, "from": h.from_path, "to": h.to_path} for h in self.ffi_hops
            ],
            "rust_crates": list(self.rust_crates),
            "rust_test_targets": [{"crate": c, "target": t} for c, t in self.rust_test_targets],
            "py_unit_tests": list(self.py_unit_tests),
            "py_integration_tests": list(self.py_integration_tests),
            "py_docs_tests": list(self.py_docs_tests),
            "needs_maturin": self.needs_maturin,
        }


def _find_codegraph_bin() -> str | None:
    if found := shutil.which("codegraph"):
        return found
    local_bin = Path.home() / ".local" / "bin" / "codegraph"
    return str(local_bin) if local_bin.is_file() else None


def detect_changed_files(root: Path) -> list[str]:
    """Return workspace-relative changed file paths via `jj` (fallback: `git`)."""
    for cmd in (
        ["jj", "--no-pager", "diff", "--name-only"],
        ["git", "diff", "--name-only", "HEAD"],
    ):
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})
    return []


def _crate_from_path(rel_path: str) -> str | None:
    parts = Path(rel_path).parts
    return parts[1] if len(parts) >= 2 and parts[0] == "crates" else None


def _rust_test_target(rel_path: str) -> tuple[str, str] | None:
    parts = Path(rel_path).parts
    if len(parts) >= 4 and parts[0] == "crates" and parts[2] == "tests":
        stem = Path(parts[3]).stem
        if stem != "common":
            return (parts[1], stem)
    return None


def _is_py_test(rel_path: str, prefixes: tuple[str, ...]) -> bool:
    return (
        rel_path.startswith(prefixes)
        and Path(rel_path).name.startswith("test_")
        and rel_path.endswith(".py")
    )


def _fetch_seed_nodes(
    con: sqlite3.Connection, schema: DbSchema, files: Sequence[str], symbols: Sequence[str]
) -> list[NodeRec]:
    seeds: dict[str, NodeRec] = {}
    q_idx = 0 if schema.has_qualified_name else 1
    if files:
        for nid, name, qname, fpath in con.execute(
            _SQL_SEED_FILES[q_idx], (json.dumps(list(files)), SYMBOL_NODE_KINDS_JSON)
        ):
            seeds[nid] = NodeRec(node_id=nid, name=name, qname=qname, file_path=fpath)
    if symbols:
        sym_json = json.dumps(list(symbols))
        params = (
            (sym_json, sym_json, SYMBOL_NODE_KINDS_JSON)
            if schema.has_qualified_name
            else (sym_json, SYMBOL_NODE_KINDS_JSON)
        )
        for nid, name, qname, fpath in con.execute(_SQL_SEED_SYMS[q_idx], params):
            seeds[nid] = NodeRec(node_id=nid, name=name, qname=qname, file_path=fpath)
    return list(seeds.values())


def _bfs_into(
    con: sqlite3.Connection,
    schema: DbSchema,
    seeds: Sequence[NodeRec],
    visited: dict[str, NodeRec],
    *,
    max_depth: int,
    reverse: bool,
) -> None:
    """Walk symbol edges (`reverse=True` callers, `reverse=False` `crates/` callees)."""
    if not seeds:
        return
    q_idx = 0 if schema.has_qualified_name else 1
    queue: deque[tuple[str, int]] = deque()
    for node in seeds:
        visited.setdefault(node.node_id, node)
        queue.append((node.node_id, 0))

    step_sql = (_SQL_STEP_REV if reverse else _SQL_STEP_FWD_CRATES)[q_idx]
    while queue:
        cur_id, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for nid, name, qname, fpath in con.execute(step_sql, (cur_id, SYMBOL_EDGE_KINDS_JSON)):
            if nid not in visited:
                visited[nid] = NodeRec(node_id=nid, name=name, qname=qname, file_path=fpath)
                queue.append((nid, depth + 1))


def _collect_rust_import_tests(con: sqlite3.Connection, crates: set[str]) -> set[tuple[str, str]]:
    targets: set[tuple[str, str]] = set()
    for crate in crates:
        for (fpath,) in con.execute(
            "SELECT path FROM files WHERE path LIKE ?", (f"crates/{crate}/tests/%",)
        ):
            if (target := _rust_test_target(fpath)) is not None:
                targets.add(target)
    return targets


def _classify_paths(
    impacted_paths: set[str], con: sqlite3.Connection
) -> tuple[set[str], set[tuple[str, str]], set[str], set[str], set[str]]:
    rust_crates, rust_targets = set[str](), set[tuple[str, str]]()
    py_unit, py_integ, py_docs = set[str](), set[str](), set[str]()
    for path in impacted_paths:
        if (crate := _crate_from_path(path)) is not None:
            rust_crates.add(crate)
        if (target := _rust_test_target(path)) is not None:
            rust_targets.add(target)
        if _is_py_test(path, ("tests/unit/", "tests/typing/", "tests/architecture/", "tools/")):
            py_unit.add(path)
        elif _is_py_test(path, ("tests/integration/",)):
            py_integ.add(path)
        elif _is_py_test(path, ("tests/docs/",)):
            py_docs.add(path)
    if rust_crates and not rust_targets:
        rust_targets.update(_collect_rust_import_tests(con, rust_crates))
    return rust_crates, rust_targets, py_unit, py_integ, py_docs


def compute_impact(
    db_path: Path,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = MAX_TEST_HOPS,
    root: Path | None = None,
) -> ImpactReport:
    """Compute impacted Rust crates/tests, Python tests, and bidirectional PyO3 FFI hops."""
    norm_files = tuple(sorted({f.lstrip("./") for f in files if f.strip()}))
    norm_symbols = tuple(sorted({s.strip() for s in symbols if s.strip()}))
    ws_root = root or (
        db_path.parent.parent if db_path.parent.name == ".codegraph" else db_path.parent
    )

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        schema = inspect_db_schema(con)
        ctx = FfiBridgeCtx(
            con=con,
            schema=schema,
            ffi=parse_pyo3_exports(ws_root),
            pyi_symbols=parse_pyi_symbols(ws_root),
        )
        seeds = _fetch_seed_nodes(con, schema, norm_files, norm_symbols)
        visited: dict[str, NodeRec] = {}
        _bfs_into(con, schema, seeds, visited, max_depth=max_depth, reverse=True)
        if PYI_PATH in norm_files and not schema.has_pyi_nodes:
            fb = iter_pyi_fallback_callers(ctx, visited)
            _bfs_into(con, schema, fb, visited, max_depth=max_depth, reverse=True)
        py_nodes, hops_rs_py = bridge_rust_to_python(ctx, norm_files, visited)
        _bfs_into(con, schema, py_nodes, visited, max_depth=max_depth, reverse=True)
        rs_nodes, hops_py_rs = bridge_python_to_rust(ctx, seeds, norm_files, visited)
        _bfs_into(con, schema, rs_nodes, visited, max_depth=max_depth, reverse=False)
        impacted_paths = set(norm_files) | {n.file_path for n in visited.values()}
        rust_crates, rust_targets, py_unit, py_integ, py_docs = _classify_paths(impacted_paths, con)
        if PYI_PATH in norm_files:
            py_unit.add("tests/architecture/test_typing_invariants.py")
    finally:
        con.close()

    dedup_hops = tuple(
        sorted(set(hops_rs_py + hops_py_rs), key=lambda h: (h.symbol, h.from_path, h.to_path))
    )
    py_changed = tuple(
        f for f in norm_files if f.endswith((".py", ".pyi")) and not f.startswith("docs/")
    )
    rust_touched = any(f.startswith("crates/") for f in norm_files)
    return ImpactReport(
        changed_files=norm_files,
        seed_symbols=tuple(sorted({s.name for s in seeds})),
        ffi_hops=dedup_hops,
        rust_crates=tuple(sorted(rust_crates)),
        rust_test_targets=tuple(sorted(rust_targets)),
        py_unit_tests=tuple(sorted(py_unit)),
        py_integration_tests=tuple(sorted(py_integ)),
        py_docs_tests=tuple(sorted(py_docs)),
        py_changed_code=py_changed,
        needs_maturin=rust_touched and bool(py_unit or py_integ or dedup_hops),
    )


def _sync_codegraph(root: Path, db_path: Path) -> None:
    if (cg_bin := _find_codegraph_bin()) is None:
        return
    cmd = [cg_bin, "sync", str(root)] if db_path.is_file() else [cg_bin, "init", str(root)]
    subprocess.run(cmd, cwd=root, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _build_commands(
    report: ImpactReport, *, include_integration: bool, allow_maturin: bool = True
) -> list[tuple[str, list[str], bool]]:
    py = [sys.executable, "-m"]
    cmds: list[tuple[str, list[str], bool]] = [
        (f"cargo test -p {c}", ["cargo", "test", "-p", c], True)
        for c in report.rust_crates
        if c != "pgdorm-py"
    ]
    if report.needs_maturin and allow_maturin:
        cmds.append(("maturin develop", ["uv", "run", "--no-sync", "maturin", "develop"], True))
    if report.py_unit_tests:
        cmds.append(
            (
                f"pytest unit ({len(report.py_unit_tests)} files)",
                [*py, "pytest", "-q", *report.py_unit_tests],
                False,
            )
        )
    if include_integration and report.py_integration_tests:
        cmds.append(
            (
                f"pytest integration ({len(report.py_integration_tests)} files)",
                [*py, "pytest", "-q", *report.py_integration_tests],
                False,
            )
        )
    if report.py_changed_code:
        cmds.append(
            ("ruff check (changed)", [*py, "ruff", "check", *report.py_changed_code], False)
        )
        cmds.append(("repo_lint", [sys.executable, "tools/repo_lint.py"], False))
    return cmds


def _print_list_section(title: str, items: Sequence[str], *, limit: int | None = None) -> None:
    if not items:
        return
    print(f"\n{title} ({len(items)}):")
    for item in items[:limit] if limit is not None else items:
        print(f"  {item}")
    if limit is not None and len(items) > limit:
        print(f"  ... and {len(items) - limit} more (use --json for full list)")


def _print_report(
    report: ImpactReport, *, include_integration: bool, allow_maturin: bool = True
) -> None:
    changed = ", ".join(report.changed_files) or "(none)"
    print(f"Changed files ({len(report.changed_files)}): {changed}")
    _print_list_section(
        "PyO3 FFI boundary hops",
        [f"{h.symbol}: {h.from_path} -> {h.to_path}" for h in report.ffi_hops],
        limit=MAX_DISPLAY_HOPS,
    )
    if report.rust_crates:
        print(
            f"\nImpacted Rust crates ({len(report.rust_crates)}): {', '.join(report.rust_crates)}"
        )
    _print_list_section("Impacted Python unit/arch/typing tests", report.py_unit_tests)
    _print_list_section("Impacted Python integration tests", report.py_integration_tests)
    _print_list_section("Impacted docs tests", report.py_docs_tests)
    cmds = _build_commands(
        report, include_integration=include_integration, allow_maturin=allow_maturin
    )
    formatted = [
        f"{f'PATH="{RUSTUP_BIN}:$PATH" ' if needs_rust else ''}{' '.join(argv)}"
        for _label, argv, needs_rust in cmds
    ]
    _print_list_section("Suggested fast inner-loop commands", formatted)


def _run_commands(root: Path, cmds: Sequence[tuple[str, list[str], bool]]) -> int:
    for label, argv, needs_rust in cmds:
        env = os.environ.copy()
        if needs_rust and Path(RUSTUP_BIN).is_dir():
            env["PATH"] = f"{RUSTUP_BIN}:{env.get('PATH', '')}"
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


_FILES_OPT = Parameter(consume_multiple=True, help="Workspace-relative file paths.")
_SYMBOL_OPT = Parameter(consume_multiple=True, help="Symbol names to analyze.")
_JSON_OPT = Parameter(name="--json", help="Emit machine-readable JSON.")


@app.default
def main(
    *,
    files: Annotated[list[str] | None, _FILES_OPT] = None,
    symbol: Annotated[list[str] | None, _SYMBOL_OPT] = None,
    root: Path = REPO_ROOT,
    sync: bool = True,
    run: bool = False,
    integration: bool = False,
    maturin: bool = True,
    as_json: Annotated[bool, _JSON_OPT] = False,
) -> int:
    resolved_root = root.resolve()
    db_path = resolved_root / ".codegraph" / "codegraph.db"
    if sync:
        _sync_codegraph(resolved_root, db_path)
    if not db_path.is_file():
        print(f"CodeGraph DB not found at {db_path}. Run `codegraph init` first.", file=sys.stderr)
        return 2
    target_files = list(files) if files else ([] if symbol else detect_changed_files(resolved_root))
    report = compute_impact(db_path, files=target_files, symbols=symbol or (), root=resolved_root)
    allow_maturin = maturin and resolved_root == REPO_ROOT
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _print_report(report, include_integration=integration, allow_maturin=allow_maturin)
    if run:
        return _run_commands(
            resolved_root,
            _build_commands(report, include_integration=integration, allow_maturin=allow_maturin),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(app())
