"""Symbol-level impact analysis & fast inner-loop verifier powered by CodeGraph.

Bridges the PyO3 FFI boundary (`python/pgdorm/_pgdorm.pyi` <-> `crates/pgdorm-py/src/`)
and avoids Python `__init__.py` barrel-import fan-out by traversing symbol edges
(`calls`, `references`, `instantiates`, `extends`, `implements`) in `.codegraph/codegraph.db`.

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

REPO_ROOT = Path(__file__).resolve().parent.parent
RUSTUP_BIN = "/opt/homebrew/opt/rustup/bin"
PYI_PATH = "python/pgdorm/_pgdorm.pyi"
PYO3_PREFIX = "crates/pgdorm-py/src/"

SYMBOL_NODE_KINDS_JSON = json.dumps(
    ["class", "enum", "function", "method", "struct", "trait", "type_alias", "variable"]
)
SYMBOL_EDGE_KINDS_JSON = json.dumps(
    ["calls", "extends", "implements", "instantiates", "references"]
)
MAX_TEST_HOPS = 4
MIN_FFI_NAME_LEN = 3

app = App(help="CodeGraph-backed symbol impact analysis and fast inner-loop test runner.")


@dataclass(frozen=True, kw_only=True, slots=True)
class FfiHop:
    symbol: str
    from_path: str
    to_path: str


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
    found = shutil.which("codegraph")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "codegraph"
    return str(local_bin) if local_bin.is_file() else None


def detect_changed_files(root: Path) -> list[str]:
    """Return workspace-relative changed file paths via `jj` (fallback: `git`)."""
    for cmd in (
        ["jj", "--no-pager", "diff", "--name-only"],
        ["git", "diff", "--name-only", "HEAD"],
    ):
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})
    return []


def _crate_from_path(rel_path: str) -> str | None:
    parts = Path(rel_path).parts
    if len(parts) >= 2 and parts[0] == "crates":
        return parts[1]
    return None


def _rust_test_target(rel_path: str) -> tuple[str, str] | None:
    parts = Path(rel_path).parts
    if len(parts) >= 4 and parts[0] == "crates" and parts[2] == "tests":
        stem = Path(parts[3]).stem
        if stem != "common":
            return (parts[1], stem)
    return None


def _is_py_unit_test(rel_path: str) -> bool:
    if rel_path.startswith(("tests/unit/", "tests/typing/", "tests/architecture/")):
        return Path(rel_path).name.startswith("test_") and rel_path.endswith(".py")
    return rel_path.startswith("tools/test_") and rel_path.endswith(".py")


def _is_py_integration_test(rel_path: str) -> bool:
    return (
        rel_path.startswith("tests/integration/")
        and Path(rel_path).name.startswith("test_")
        and rel_path.endswith(".py")
    )


def _is_py_docs_test(rel_path: str) -> bool:
    return (
        rel_path.startswith("tests/docs/")
        and Path(rel_path).name.startswith("test_")
        and rel_path.endswith(".py")
    )


def _fetch_seed_nodes(
    con: sqlite3.Connection,
    files: Sequence[str],
    symbols: Sequence[str],
) -> list[tuple[str, str, str]]:
    seeds: dict[str, tuple[str, str, str]] = {}

    if files:
        sql = (
            "SELECT id, name, file_path FROM nodes "
            "WHERE file_path IN (SELECT value FROM json_each(?)) "
            "AND kind IN (SELECT value FROM json_each(?))"
        )
        for nid, name, fpath in con.execute(sql, (json.dumps(list(files)), SYMBOL_NODE_KINDS_JSON)):
            seeds[nid] = (nid, name, fpath)

    if symbols:
        sql = (
            "SELECT id, name, file_path FROM nodes "
            "WHERE name IN (SELECT value FROM json_each(?)) "
            "AND kind IN (SELECT value FROM json_each(?))"
        )
        for nid, name, fpath in con.execute(
            sql, (json.dumps(list(symbols)), SYMBOL_NODE_KINDS_JSON)
        ):
            seeds[nid] = (nid, name, fpath)

    return list(seeds.values())


def _bridge_direction(
    con: sqlite3.Connection,
    sql: str,
    path_arg: str,
    names: dict[str, str],
    visited: dict[str, tuple[str, str]],
    *,
    from_fixed: str | None,
) -> tuple[list[tuple[str, str, str]], list[FfiHop]]:
    if not names:
        return [], []
    new_nodes: list[tuple[str, str, str]] = []
    hops: list[FfiHop] = []
    for nid, name, fpath in con.execute(sql, (path_arg, json.dumps(list(names)))):
        if nid in visited:
            continue
        new_nodes.append((nid, name, fpath))
        origin = from_fixed if from_fixed is not None else names[name]
        hops.append(FfiHop(symbol=name, from_path=origin, to_path=fpath))
    return new_nodes, hops


def _expand_ffi_bridge(
    con: sqlite3.Connection,
    visited: dict[str, tuple[str, str]],
) -> tuple[list[tuple[str, str, str]], list[FfiHop]]:
    """Cross between `python/pgdorm/_pgdorm.pyi` and `crates/pgdorm-py/src/` by symbol name."""
    pyi_names = {
        name: fpath
        for name, fpath in visited.values()
        if fpath == PYI_PATH and len(name) >= MIN_FFI_NAME_LEN and not name.startswith("__")
    }
    pyo3_names = {
        name: fpath
        for name, fpath in visited.values()
        if fpath.startswith(PYO3_PREFIX)
        and len(name) >= MIN_FFI_NAME_LEN
        and not name.startswith("__")
    }
    pyi_to_rs = (
        "SELECT id, name, file_path FROM nodes "
        "WHERE file_path LIKE ? AND name IN (SELECT value FROM json_each(?)) AND kind != 'import'"
    )
    rs_to_pyi = (
        "SELECT id, name, file_path FROM nodes "
        "WHERE file_path = ? AND name IN (SELECT value FROM json_each(?)) AND kind != 'import'"
    )
    nodes_a, hops_a = _bridge_direction(
        con, pyi_to_rs, f"{PYO3_PREFIX}%", pyi_names, visited, from_fixed=PYI_PATH
    )
    nodes_b, hops_b = _bridge_direction(
        con, rs_to_pyi, PYI_PATH, pyo3_names, visited, from_fixed=None
    )
    return nodes_a + nodes_b, hops_a + hops_b


def _reverse_bfs(
    con: sqlite3.Connection,
    seed_ids: Sequence[str],
    *,
    max_depth: int,
) -> dict[str, tuple[str, str]]:
    """Walk reverse symbol edges (excluding `imports` to prevent `__init__.py` fan-out)."""
    visited: dict[str, tuple[str, str]] = {}
    queue: deque[tuple[str, int]] = deque()

    if not seed_ids:
        return visited

    init_sql = "SELECT id, name, file_path FROM nodes WHERE id IN (SELECT value FROM json_each(?))"
    for nid, name, fpath in con.execute(init_sql, (json.dumps(list(seed_ids)),)):
        visited[nid] = (name, fpath)
        queue.append((nid, 0))

    step_sql = (
        "SELECT DISTINCT n.id, n.name, n.file_path "
        "FROM edges e JOIN nodes n ON n.id = e.source "
        "WHERE e.target = ? "
        "AND e.kind IN (SELECT value FROM json_each(?)) "
        "AND n.kind NOT IN ('file', 'import')"
    )
    while queue:
        cur_id, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for nid, name, fpath in con.execute(step_sql, (cur_id, SYMBOL_EDGE_KINDS_JSON)):
            if nid not in visited:
                visited[nid] = (name, fpath)
                queue.append((nid, depth + 1))

    return visited


def _collect_rust_import_tests(
    con: sqlite3.Connection,
    crates: set[str],
) -> set[tuple[str, str]]:
    """Include Rust `crates/<crate>/tests/*.rs` targets referencing impacted crates."""
    targets: set[tuple[str, str]] = set()
    for crate in crates:
        prefix = f"crates/{crate}/tests/%"
        for (fpath,) in con.execute("SELECT path FROM files WHERE path LIKE ?", (prefix,)):
            target = _rust_test_target(fpath)
            if target is not None:
                targets.add(target)
    return targets


def _classify_paths(
    impacted_paths: set[str],
    con: sqlite3.Connection,
) -> tuple[set[str], set[tuple[str, str]], set[str], set[str], set[str]]:
    rust_crates: set[str] = set()
    rust_targets: set[tuple[str, str]] = set()
    py_unit: set[str] = set()
    py_integ: set[str] = set()
    py_docs: set[str] = set()

    for path in impacted_paths:
        crate = _crate_from_path(path)
        if crate is not None:
            rust_crates.add(crate)
        target = _rust_test_target(path)
        if target is not None:
            rust_targets.add(target)
        if _is_py_unit_test(path):
            py_unit.add(path)
        elif _is_py_integration_test(path):
            py_integ.add(path)
        elif _is_py_docs_test(path):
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
) -> ImpactReport:
    """Compute impacted Rust crates/tests, Python tests, and PyO3 FFI hops."""
    norm_files = tuple(sorted({f.lstrip("./") for f in files if f.strip()}))
    norm_symbols = tuple(sorted({s.strip() for s in symbols if s.strip()}))

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        seeds = _fetch_seed_nodes(con, norm_files, norm_symbols)
        visited = _reverse_bfs(con, [s[0] for s in seeds], max_depth=max_depth)

        # Bridge once across PyO3 FFI boundary and continue reverse BFS on the other side.
        ffi_nodes, ffi_hops = _expand_ffi_bridge(con, visited)
        if ffi_nodes:
            extra = _reverse_bfs(con, [n[0] for n in ffi_nodes], max_depth=max_depth)
            visited.update(extra)

        impacted_paths: set[str] = set(norm_files)
        impacted_paths.update(fpath for _name, fpath in visited.values())
        rust_crates, rust_targets, py_unit, py_integ, py_docs = _classify_paths(impacted_paths, con)
        if PYI_PATH in norm_files:
            py_unit.add("tests/architecture/test_typing_invariants.py")
    finally:
        con.close()

    py_changed_code = tuple(
        f for f in norm_files if f.endswith((".py", ".pyi")) and not f.startswith("docs/")
    )
    rust_touched = any(f.startswith("crates/") for f in norm_files)
    needs_maturin = rust_touched and bool(py_unit or py_integ or ffi_hops)
    seed_names = tuple(sorted({s[1] for s in seeds}))

    return ImpactReport(
        changed_files=norm_files,
        seed_symbols=seed_names,
        ffi_hops=tuple(sorted(ffi_hops, key=lambda h: (h.symbol, h.from_path, h.to_path))),
        rust_crates=tuple(sorted(rust_crates)),
        rust_test_targets=tuple(sorted(rust_targets)),
        py_unit_tests=tuple(sorted(py_unit)),
        py_integration_tests=tuple(sorted(py_integ)),
        py_docs_tests=tuple(sorted(py_docs)),
        py_changed_code=py_changed_code,
        needs_maturin=needs_maturin,
    )


def _sync_codegraph(root: Path, db_path: Path) -> None:
    cg_bin = _find_codegraph_bin()
    if cg_bin is None:
        return
    cmd = [cg_bin, "sync", str(root)] if db_path.is_file() else [cg_bin, "init", str(root)]
    subprocess.run(cmd, cwd=root, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _py_cmd(*args: str) -> list[str]:
    return [sys.executable, "-m", *args]


def _build_commands(
    report: ImpactReport,
    *,
    include_integration: bool,
    allow_maturin: bool = True,
) -> list[tuple[str, list[str], bool]]:
    """Return `(label, argv, needs_rust_path)` commands for the fast inner loop."""
    cmds: list[tuple[str, list[str], bool]] = [
        (f"cargo test -p {crate}", ["cargo", "test", "-p", crate], True)
        for crate in report.rust_crates
        if crate != "pgdorm-py"
    ]
    if report.needs_maturin and allow_maturin:
        cmds.append(("maturin develop", ["uv", "run", "--no-sync", "maturin", "develop"], True))
    if report.py_unit_tests:
        cmds.append(
            (
                f"pytest unit ({len(report.py_unit_tests)} files)",
                [*_py_cmd("pytest"), "-q", *report.py_unit_tests],
                False,
            )
        )
    if include_integration and report.py_integration_tests:
        cmds.append(
            (
                f"pytest integration ({len(report.py_integration_tests)} files)",
                [*_py_cmd("pytest"), "-q", *report.py_integration_tests],
                False,
            )
        )
    if report.py_changed_code:
        cmds.append(
            (
                "ruff check (changed)",
                [*_py_cmd("ruff"), "check", *report.py_changed_code],
                False,
            )
        )
        cmds.append(
            (
                "repo_lint",
                [sys.executable, "tools/repo_lint.py"],
                False,
            )
        )
    return cmds


def _print_list_section(title: str, items: Sequence[str]) -> None:
    if not items:
        return
    print(f"\n{title} ({len(items)}):")
    for item in items:
        print(f"  {item}")


def _print_report(
    report: ImpactReport,
    *,
    include_integration: bool,
    allow_maturin: bool = True,
) -> None:
    changed_str = ", ".join(report.changed_files) or "(none)"
    print(f"Changed files ({len(report.changed_files)}): {changed_str}")
    _print_list_section(
        "PyO3 FFI boundary hops",
        [f"{h.symbol}: {h.from_path} -> {h.to_path}" for h in report.ffi_hops],
    )
    if report.rust_crates:
        print(
            f"\nImpacted Rust crates ({len(report.rust_crates)}): {', '.join(report.rust_crates)}"
        )
    _print_list_section("Impacted Python unit/arch/typing tests", report.py_unit_tests)
    _print_list_section("Impacted Python integration tests", report.py_integration_tests)
    _print_list_section("Impacted docs tests", report.py_docs_tests)
    cmds = _build_commands(
        report,
        include_integration=include_integration,
        allow_maturin=allow_maturin,
    )
    formatted_cmds = [
        f"{f'PATH="{RUSTUP_BIN}:$PATH" ' if needs_rust else ''}{' '.join(argv)}"
        for _label, argv, needs_rust in cmds
    ]
    _print_list_section("Suggested fast inner-loop commands", formatted_cmds)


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


@app.default
def main(
    *,
    files: Annotated[
        list[str] | None,
        Parameter(consume_multiple=True, help="Workspace-relative file paths."),
    ] = None,
    symbol: Annotated[
        list[str] | None,
        Parameter(consume_multiple=True, help="Symbol names to analyze."),
    ] = None,
    root: Annotated[Path, Parameter(help="Workspace root directory.")] = REPO_ROOT,
    sync: Annotated[bool, Parameter(help="Sync CodeGraph index before querying.")] = True,
    run: Annotated[bool, Parameter(help="Execute fast inner-loop test & lint commands.")] = False,
    integration: Annotated[
        bool, Parameter(help="Include live-PG integration tests when using --run.")
    ] = False,
    maturin: Annotated[
        bool, Parameter(help="Allow running maturin develop in the main workspace.")
    ] = True,
    as_json: Annotated[bool, Parameter(name="--json", help="Emit machine-readable JSON.")] = False,
) -> int:
    resolved_root = root.resolve()
    db_path = resolved_root / ".codegraph" / "codegraph.db"
    if sync:
        _sync_codegraph(resolved_root, db_path)
    if not db_path.is_file():
        print(f"CodeGraph DB not found at {db_path}. Run `codegraph init` first.", file=sys.stderr)
        return 2

    target_files = list(files) if files else ([] if symbol else detect_changed_files(resolved_root))
    report = compute_impact(db_path, files=target_files, symbols=symbol or ())
    allow_maturin = maturin and resolved_root == REPO_ROOT

    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _print_report(report, include_integration=integration, allow_maturin=allow_maturin)

    if run:
        return _run_commands(
            resolved_root,
            _build_commands(
                report,
                include_integration=integration,
                allow_maturin=allow_maturin,
            ),
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(app())
