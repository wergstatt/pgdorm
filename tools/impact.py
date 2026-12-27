"""Thin inner-loop impact & selective test runner wrapper over `pgdorm.codegraph`.

Uses the live PostgreSQL `_pgdc` index when `PGDORM_CODEGRAPH_DSN` is configured (or reachable
locally), and falls back transparently to `<80 ms` cached `pgdorm.codegraph.select_tests_offline`
when offline or inside hermetic CI containers.

Usage:
    uv run --no-sync python tools/impact.py
    uv run --no-sync python tools/impact.py --files python/pgdorm/query/_clauses/_select_cols.py
    uv run --no-sync python tools/impact.py --symbol ReturningRef
    uv run --no-sync python tools/impact.py --stack --run
"""

import asyncio
import getpass
import json
import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from pgdorm.codegraph import (
    ENV_DSN_VAR,
    WorkspaceScope,
    collect_diff_result,
    detect_workspace_context,
    ensure_fresh_sync,
    parse_unified_diff_spans,
    select_tests_offline,
)
from pgdorm.codegraph import compute_impact as cg_compute_impact
from pgdorm.codegraph import find_affected as cg_find_affected
from pgdorm.runtime import Pool, PoolConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_TEST_HOPS = 4

app = typer.Typer(
    name="impact.py",
    help="CodeGraph-backed symbol impact analysis and fast inner-loop test runner.",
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


def _parse_diff_specs(diff_text: str) -> list[str]:
    return list(parse_unified_diff_spans(diff_text))


def detect_changed_specs(
    root: Path,
    *,
    from_rev: str | None = None,
    to_rev: str | None = None,
    stack: bool = False,
) -> tuple[list[str], str]:
    try:
        res = collect_diff_result(root, from_rev=from_rev, to_rev=to_rev, stack=stack)
    except ValueError:
        return [], ""
    return list(res.spans), res.diff_range


def _default_live_dsn(dsn: str | None) -> str:
    if dsn is not None:
        return dsn.strip()
    env_dsn = os.environ.get(ENV_DSN_VAR, "").strip()
    if env_dsn:
        return env_dsn
    if os.environ.get("CI"):
        return ""
    return f"postgresql://{getpass.getuser()}@localhost:5432/pgd"


def _py_changed(files: Sequence[str], *, root: Path) -> tuple[str, ...]:
    return tuple(
        f
        for f in files
        if f.endswith((".py", ".pyi")) and not f.startswith("docs/") and (root / f).is_file()
    )


async def _compute_impact_live(
    dsn: str,
    root: Path,
    *,
    file_specs: tuple[str, ...],
    symbols: tuple[str, ...],
    max_depth: int,
    sync: bool,
    diff_range: str,
) -> ImpactReport | None:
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
            changed_files: set[str] = set()
            seed_names: set[str] = set(symbols)
            unit_t: set[str] = set()
            int_t: set[str] = set()
            docs_t: set[str] = set()
            node_ids: set[str] = set()
            if file_specs:
                aff = await cg_find_affected(
                    pool,
                    file_specs,
                    repo_key=repo_key,
                    workspace=workspace,
                    max_depth=max_depth,
                    diff_range=diff_range,
                )
                changed_files.update(aff.changed_files)
                seed_names.update(s.name for s in aff.changed_symbols)
                unit_t.update(aff.unit_tests)
                int_t.update(aff.integration_tests)
                docs_t.update(aff.docs_tests)
                node_ids.update(aff.test_node_ids)
            for sym in symbols:
                res = await cg_compute_impact(
                    pool,
                    sym,
                    repo_key=repo_key,
                    workspace=workspace,
                    max_depth=max_depth,
                )
                seed_names.update(f.name for f in res.focal_symbols)
                unit_t.update(res.unit_tests)
                int_t.update(res.integration_tests)
                docs_t.update(res.docs_tests)
                node_ids.update(res.test_node_ids)
    except Exception:  # noqa: BLE001
        return None
    norm_files = tuple(sorted(changed_files))
    return ImpactReport(
        changed_files=norm_files,
        seed_symbols=tuple(sorted(seed_names)),
        py_unit_tests=tuple(sorted(unit_t)),
        py_integration_tests=tuple(sorted(int_t)),
        py_docs_tests=tuple(sorted(docs_t)),
        py_changed_code=_py_changed(norm_files, root=root),
        test_node_ids=tuple(sorted(node_ids)),
        diff_range=diff_range,
        source="live",
    )


def compute_impact(
    root: Path = REPO_ROOT,
    *,
    files: Sequence[str] = (),
    symbols: Sequence[str] = (),
    max_depth: int = MAX_TEST_HOPS,
    dsn: str | None = None,
    sync: bool = False,
    diff_range: str = "",
) -> ImpactReport:
    """Compute impact via live `pgdorm.codegraph` (`_pgdc`) with cached offline fallback."""
    resolved = root.resolve()
    raw_specs = tuple(sorted({f.strip().lstrip("./") for f in files if f.strip()}))
    norm_symbols = tuple(sorted({s.strip() for s in symbols if s.strip()}))
    resolved_dsn = _default_live_dsn(dsn)
    if resolved_dsn:
        live = asyncio.run(
            _compute_impact_live(
                resolved_dsn,
                resolved,
                file_specs=raw_specs,
                symbols=norm_symbols,
                max_depth=max_depth,
                sync=sync,
                diff_range=diff_range,
            )
        )
        if live is not None:
            return live
    sel = select_tests_offline(
        resolved,
        files=raw_specs,
        symbols=norm_symbols,
        max_depth=max_depth,
        diff_range=diff_range,
    )
    return ImpactReport(
        changed_files=sel.changed_files,
        seed_symbols=sel.seed_symbols,
        py_unit_tests=sel.unit_tests,
        py_integration_tests=sel.integration_tests,
        py_docs_tests=sel.docs_tests,
        py_changed_code=_py_changed(sel.changed_files, root=resolved),
        test_node_ids=sel.test_node_ids,
        diff_range=sel.diff_range,
        source=sel.source,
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


_MULTI_OPT_FLAGS: frozenset[str] = frozenset({"--files", "--symbol"})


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
        sync=True,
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
