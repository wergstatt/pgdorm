"""Symbol-level impact analysis & fast inner-loop verifier powered by `pgdorm.codegraph`.

Uses the live PostgreSQL `cg` index when `PGDORM_CODEGRAPH_DSN` is configured, and falls back to
pure-Python `pgdorm.codegraph.extract_repository` (native Rust <-> PyO3 `.pyi` <-> Python <-> Docs)
when offline or inside hermetic CI containers.

Usage:
    uv run --no-sync python tools/impact.py
    uv run --no-sync python tools/impact.py --files python/pgdorm/query/_clauses/_select_cols.py
    uv run --no-sync python tools/impact.py --symbol ReturningRef
    uv run --no-sync python tools/impact.py --run
"""

import asyncio
import getpass
import json
import os
import re
import subprocess
import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from cg_offline import EdgeKind, ExtractedSymbol, NodeKind, extract_repository

REPO_ROOT = Path(__file__).resolve().parent.parent
RUSTUP_BIN = "/opt/homebrew/opt/rustup/bin"
PYI_PATH = "python/pgdorm/_pgdorm.pyi"
_CG_DSN_ENV = "PGDORM_CODEGRAPH_DSN"
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
_SPEC_SPAN_RE = re.compile(r"^(?P<path>.+?):(?P<spans>[~0-9,-]+)$")
MAX_TEST_HOPS = 4
MAX_DISPLAY_HOPS = 25

_TRAVERSE_EDGES: frozenset[int] = frozenset(
    int(e) for e in EdgeKind if e not in (EdgeKind.CONTAINS, EdgeKind.IMPORTS, EdgeKind.DOCUMENTS)
)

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


def _strip_diff_path(raw: str) -> str:
    cleaned = raw.strip().split("\t", maxsplit=1)[0]
    return cleaned[2:] if cleaned.startswith(("a/", "b/")) else cleaned


def _format_hunk_token(match: re.Match[str]) -> str:
    start = max(1, int(match.group("start")))
    count = int(match.group("count")) if match.group("count") is not None else 1
    if count == 0:
        return f"~{start}"
    return f"{start}" if count == 1 else f"{start}-{start + count - 1}"


def _handle_plus_line(raw: str, old_path: str | None, deleted: set[str]) -> str | None:
    if raw == "/dev/null":
        if old_path:
            deleted.add(old_path)
        return None
    return _strip_diff_path(raw)


def _parse_diff_specs(diff_text: str) -> list[str]:
    parts_by_file: dict[str, list[str]] = {}
    deleted: set[str] = set()
    old_path: str | None = None
    cur_path: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("--- "):
            raw = line[4:].strip()
            old_path = None if raw == "/dev/null" else _strip_diff_path(raw)
            cur_path = None
        elif line.startswith("+++ "):
            cur_path = _handle_plus_line(line[4:].strip(), old_path, deleted)
        elif cur_path is not None and (m := _HUNK_RE.match(line)) is not None:
            parts_by_file.setdefault(cur_path, []).append(_format_hunk_token(m))
    return [
        p if p in deleted else f"{p}:{','.join(dict.fromkeys(parts_by_file[p]))}"
        for p in sorted(deleted | set(parts_by_file))
    ]


def detect_changed_specs(root: Path) -> list[str]:
    """Return `file:span` diff specs via `jj` (fallback: `git`), or plain paths."""
    for cmd in (
        ["jj", "--no-pager", "diff", "--git", "--context=0"],
        ["git", "diff", "-U0", "HEAD"],
    ):
        try:
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
        except OSError:
            continue
        if proc.returncode == 0:
            specs = _parse_diff_specs(proc.stdout)
            return specs or detect_changed_files(root)
    return detect_changed_files(root)


def detect_changed_files(root: Path) -> list[str]:
    """Return workspace-relative changed file paths via `jj` (fallback: `git`)."""
    for cmd in (
        ["jj", "--no-pager", "diff", "--name-only"],
        ["git", "diff", "--name-only", "HEAD"],
    ):
        try:
            proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
        except OSError:
            continue
        if proc.returncode == 0:
            return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})
    return []


def _parse_span_token(token: str) -> tuple[int, int, bool] | None:
    if token.startswith("~") and token[1:].isdigit():
        ln = int(token[1:])
        return (ln, ln, True)
    if "-" in token:
        lo_s, hi_s = token.split("-", maxsplit=1)
        if lo_s.isdigit() and hi_s.isdigit():
            return (int(lo_s), int(hi_s), False)
    elif token.isdigit():
        ln = int(token)
        return (ln, ln, False)
    return None


def _split_file_specs(
    specs: Sequence[str],
) -> tuple[tuple[str, ...], dict[str, list[tuple[int, int, bool]] | None]]:
    """Split `file[:spans]` into normalized paths and optional `(start, end, is_del)` ranges."""
    by_file: dict[str, list[tuple[int, int, bool]] | None] = {}
    for raw in specs:
        cleaned = raw.strip().lstrip("./")
        if not cleaned:
            continue
        m = _SPEC_SPAN_RE.match(cleaned)
        if m is None:
            by_file[cleaned] = None
            continue
        path = m.group("path").lstrip("./")
        if path in by_file and by_file[path] is None:
            continue
        ranges = by_file.setdefault(path, [])
        assert ranges is not None
        parsed = [_parse_span_token(tok) for tok in m.group("spans").split(",") if tok]
        ranges.extend(r for r in parsed if r is not None)
    return tuple(sorted(by_file)), by_file


def _symbol_hits_spans(
    sym: ExtractedSymbol,
    ranges: list[tuple[int, int, bool]] | None,
) -> bool:
    if ranges is None:
        return True
    for start, end, is_del in ranges:
        if is_del:
            if sym.start_line <= start < sym.end_line:
                return True
        elif sym.start_line <= end and sym.end_line >= start:
            return True
    return False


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


def _collect_rust_tests_on_disk(root: Path, crates: set[str]) -> set[tuple[str, str]]:
    targets: set[tuple[str, str]] = set()
    for crate in crates:
        tests_dir = root / "crates" / crate / "tests"
        if not tests_dir.is_dir():
            continue
        for path in sorted(tests_dir.glob("*.rs")):
            rel = path.relative_to(root).as_posix()
            if (target := _rust_test_target(rel)) is not None:
                targets.add(target)
    return targets


def _classify_paths(
    impacted_paths: set[str], root: Path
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
        rust_targets.update(_collect_rust_tests_on_disk(root, rust_crates))
    return rust_crates, rust_targets, py_unit, py_integ, py_docs


def _build_report(
    *,
    root: Path,
    norm_files: tuple[str, ...],
    seed_symbols: tuple[str, ...],
    impacted_paths: set[str],
    ffi_hops: list[FfiHop],
) -> ImpactReport:
    rust_crates, rust_targets, py_unit, py_integ, py_docs = _classify_paths(impacted_paths, root)
    if PYI_PATH in norm_files:
        py_unit.add("tests/architecture/test_typing_invariants.py")
    dedup_hops = tuple(sorted(set(ffi_hops), key=lambda h: (h.symbol, h.from_path, h.to_path)))
    py_changed = tuple(
        f for f in norm_files if f.endswith((".py", ".pyi")) and not f.startswith("docs/")
    )
    rust_touched = any(f.startswith("crates/") for f in norm_files)
    return ImpactReport(
        changed_files=norm_files,
        seed_symbols=seed_symbols,
        ffi_hops=dedup_hops,
        rust_crates=tuple(sorted(rust_crates)),
        rust_test_targets=tuple(sorted(rust_targets)),
        py_unit_tests=tuple(sorted(py_unit)),
        py_integration_tests=tuple(sorted(py_integ)),
        py_docs_tests=tuple(sorted(py_docs)),
        py_changed_code=py_changed,
        needs_maturin=rust_touched and bool(py_unit or py_integ or dedup_hops),
    )


def _offline_neighbors(
    cur_key: str,
    sym_by_key: dict[str, ExtractedSymbol],
    rev_adj: dict[str, list[tuple[str, int]]],
    fwd_adj: dict[str, list[tuple[str, int]]],
) -> list[tuple[str, int]]:
    neighbors: list[tuple[str, int]] = list(rev_adj.get(cur_key, ()))
    ffi_id = int(EdgeKind.FFI_BINDS)
    for tgt_key, kind_id in fwd_adj.get(cur_key, ()):
        tgt_sym = sym_by_key.get(tgt_key)
        if kind_id == ffi_id or (tgt_sym is not None and tgt_sym.file_path.startswith("crates/")):
            neighbors.append((tgt_key, kind_id))
    return neighbors


def _maybe_ffi_hop(
    cur_sym: ExtractedSymbol | None,
    nxt_sym: ExtractedSymbol,
    kind_id: int,
) -> FfiHop | None:
    if kind_id != int(EdgeKind.FFI_BINDS) or cur_sym is None:
        return None
    return FfiHop(symbol=nxt_sym.name, from_path=cur_sym.file_path, to_path=nxt_sym.file_path)


def _expand_offline_node(
    cur_sym: ExtractedSymbol | None,
    neighbors: list[tuple[str, int]],
    sym_by_key: dict[str, ExtractedSymbol],
    visited: dict[str, ExtractedSymbol],
    ffi_hops: list[FfiHop],
) -> list[str]:
    file_kind = int(NodeKind.FILE)
    added: list[str] = []
    for nxt_key, kind_id in neighbors:
        nxt_sym = sym_by_key.get(nxt_key)
        if nxt_sym is None or nxt_sym.kind_id == file_kind:
            continue
        if (hop := _maybe_ffi_hop(cur_sym, nxt_sym, kind_id)) is not None:
            ffi_hops.append(hop)
        if nxt_key not in visited:
            visited[nxt_key] = nxt_sym
            added.append(nxt_key)
    return added


def _walk_offline_graph(
    seeds: list[ExtractedSymbol],
    sym_by_key: dict[str, ExtractedSymbol],
    rev_adj: dict[str, list[tuple[str, int]]],
    fwd_adj: dict[str, list[tuple[str, int]]],
    *,
    max_depth: int,
) -> tuple[set[str], list[FfiHop]]:
    visited: dict[str, ExtractedSymbol] = {s.symbol_key: s for s in seeds}
    ffi_hops: list[FfiHop] = []
    queue: deque[tuple[str, int]] = deque((s.symbol_key, 0) for s in seeds)
    while queue:
        cur_key, depth = queue.popleft()
        if depth >= max_depth:
            continue
        neighbors = _offline_neighbors(cur_key, sym_by_key, rev_adj, fwd_adj)
        for nxt_key in _expand_offline_node(
            sym_by_key.get(cur_key), neighbors, sym_by_key, visited, ffi_hops
        ):
            queue.append((nxt_key, depth + 1))
    return {s.file_path for s in visited.values()}, ffi_hops


def compute_impact_offline(
    root: Path,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = MAX_TEST_HOPS,
) -> ImpactReport:
    """Compute impacted Rust crates, FFI hops, and tests via pure-Python `pgdorm.codegraph`."""
    resolved = root.resolve()
    norm_files, spans_by_file = _split_file_specs(files)
    norm_symbols = tuple(sorted({s.strip() for s in symbols if s.strip()}))
    extracted = extract_repository(resolved)
    sym_by_key = {s.symbol_key: s for s in extracted.symbols}
    rev_adj: dict[str, list[tuple[str, int]]] = {}
    fwd_adj: dict[str, list[tuple[str, int]]] = {}
    for edge in extracted.edges:
        if edge.kind_id not in _TRAVERSE_EDGES:
            continue
        rev_adj.setdefault(edge.target_key, []).append((edge.source_key, edge.kind_id))
        fwd_adj.setdefault(edge.source_key, []).append((edge.target_key, edge.kind_id))

    sym_set = set(norm_symbols)
    seeds = [
        s
        for s in extracted.symbols
        if s.kind_id != int(NodeKind.FILE)
        and (
            (s.file_path in spans_by_file and _symbol_hits_spans(s, spans_by_file[s.file_path]))
            or s.name in sym_set
            or s.qualified_name in sym_set
            or s.symbol_key in sym_set
        )
    ]
    visited_paths, ffi_hops = _walk_offline_graph(
        seeds, sym_by_key, rev_adj, fwd_adj, max_depth=max_depth
    )
    return _build_report(
        root=resolved,
        norm_files=norm_files,
        seed_symbols=tuple(sorted({s.name for s in seeds})),
        impacted_paths=set(norm_files) | visited_paths,
        ffi_hops=ffi_hops,
    )


async def _collect_live_file_impact(
    pool: object,
    files: tuple[str, ...],
    *,
    repo_key: str,
    workspace: str,
    max_depth: int,
) -> tuple[set[str], list[FfiHop]]:
    if not files:
        return set(), []
    from pgdorm.codegraph import find_affected as cg_find_affected  # noqa: PLC0415

    aff = await cg_find_affected(
        pool,  # ty: ignore[invalid-argument-type]
        files,
        repo_key=repo_key,
        workspace=workspace,
        max_depth=max_depth,
    )
    paths = set(aff.python_files) | set(aff.unit_tests) | set(aff.integration_tests)
    paths.update(f"crates/{crate}/src/lib.rs" for crate in aff.rust_crates)
    hops = [FfiHop(symbol=h.name, from_path=PYI_PATH, to_path=h.file_path) for h in aff.ffi_hops]
    return paths, hops


async def _collect_live_symbol_impact(
    pool: object,
    symbols: tuple[str, ...],
    *,
    repo_key: str,
    workspace: str,
    max_depth: int,
) -> tuple[set[str], set[str], list[FfiHop]]:
    seed_names: set[str] = set(symbols)
    paths: set[str] = set()
    hops: list[FfiHop] = []
    if not symbols:
        return seed_names, paths, hops
    from pgdorm.codegraph import compute_impact as cg_compute_impact  # noqa: PLC0415

    for sym in symbols:
        res = await cg_compute_impact(
            pool,  # ty: ignore[invalid-argument-type]
            sym,
            repo_key=repo_key,
            workspace=workspace,
            max_depth=max_depth,
        )
        seed_names.update(f.name for f in res.focal_symbols)
        paths.update(res.rust_files, res.python_files, res.unit_tests, res.integration_tests)
        hops.extend(
            FfiHop(symbol=h.name, from_path=PYI_PATH, to_path=h.file_path) for h in res.ffi_hops
        )
    return seed_names, paths, hops


def _default_live_dsn(dsn: str | None) -> str:
    if dsn is not None:
        return dsn.strip()
    env_dsn = os.environ.get(_CG_DSN_ENV, "").strip()
    if env_dsn:
        return env_dsn
    if os.environ.get("CI"):
        return ""
    return f"postgresql://{getpass.getuser()}@localhost:5432/pgd"


async def _compute_impact_live(
    dsn: str,
    root: Path,
    *,
    file_specs: tuple[str, ...],
    norm_files: tuple[str, ...],
    symbols: tuple[str, ...],
    max_depth: int,
    sync: bool,
) -> ImpactReport | None:
    from pgdorm.codegraph import (  # noqa: PLC0415
        WorkspaceScope,
        detect_workspace_context,
        ensure_fresh_sync,
    )
    from pgdorm.runtime import Pool, PoolConfig  # noqa: PLC0415

    repo_key, workspace = detect_workspace_context(root)
    try:
        pool = await asyncio.wait_for(
            Pool.connect(dsn, max_size=2, config=PoolConfig(acquire_timeout=0.5)),
            timeout=1.0,
        )
    except Exception:  # noqa: BLE001
        return None
    try:
        async with pool:
            if sync:
                await ensure_fresh_sync(
                    pool, root, scope=WorkspaceScope(repo_key=repo_key, workspace=workspace)
                )
            file_paths, file_hops = await _collect_live_file_impact(
                pool, file_specs, repo_key=repo_key, workspace=workspace, max_depth=max_depth
            )
            seed_names, sym_paths, sym_hops = await _collect_live_symbol_impact(
                pool, symbols, repo_key=repo_key, workspace=workspace, max_depth=max_depth
            )
    except Exception:  # noqa: BLE001
        return None
    return _build_report(
        root=root,
        norm_files=norm_files,
        seed_symbols=tuple(sorted(seed_names)),
        impacted_paths=set(norm_files) | file_paths | sym_paths,
        ffi_hops=[*file_hops, *sym_hops],
    )


def compute_impact(
    root: Path = REPO_ROOT,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = MAX_TEST_HOPS,
    dsn: str | None = None,
    sync: bool = False,
) -> ImpactReport:
    """Compute impact via live `pgdorm.codegraph` (`cg`) with offline extractor fallback."""
    resolved = root.resolve()
    raw_specs = tuple(sorted({f.strip().lstrip("./") for f in files if f.strip()}))
    norm_files, _ = _split_file_specs(raw_specs)
    norm_symbols = tuple(sorted({s.strip() for s in symbols if s.strip()}))
    resolved_dsn = _default_live_dsn(dsn)
    if resolved_dsn:
        live = asyncio.run(
            _compute_impact_live(
                resolved_dsn,
                resolved,
                file_specs=raw_specs,
                norm_files=norm_files,
                symbols=norm_symbols,
                max_depth=max_depth,
                sync=sync,
            )
        )
        if live is not None:
            return live
    return compute_impact_offline(
        resolved, files=raw_specs, symbols=norm_symbols, max_depth=max_depth
    )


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
    target_files = list(files) if files else ([] if symbol else detect_changed_specs(resolved_root))
    report = compute_impact(
        resolved_root,
        files=target_files,
        symbols=symbol or (),
        sync=sync,
    )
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
