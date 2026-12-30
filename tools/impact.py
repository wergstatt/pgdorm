"""Fast inner-loop selective test runner backed by local `pytest-testmon`.

Uses local `.testmondata` execution traces for Python tests (never `--tmnet` / cloud
telemetry) and explicit path rules for docs, examples, and `tools/`.

Usage:
    uv run --no-sync python tools/impact.py --run
    uv run --no-sync python tools/impact.py --run --integration
    uv run --no-sync python tools/impact.py --record [--integration]
    uv run --no-sync python tools/impact.py --record-bg
"""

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

from cli_runner import run_typer_app
from subproc import run_git, run_jj

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTMON_DATA_FILE = ".testmondata"
BLIND_SPOTS: tuple[str, ...] = (
    "subprocess-spawning tests (~38 tests, e.g. nested pytest/crash) are not judged by testmon",
    "source-reading architecture tests (tests/architecture/) do not execute the code they inspect",
    "session-scoped fixtures and module caches are credited only to the first test that runs them",
)
_UNIT_EXPR = "unit or architecture or typing"

app = typer.Typer(
    name="impact.py",
    help="Local pytest-testmon selective inner-loop runner and non-Python impact router.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ImpactReport:
    changed_files: tuple[str, ...]
    py_changed_code: tuple[str, ...]
    tool_tests: tuple[str, ...]
    py_docs_tests: tuple[str, ...]
    non_py_files: tuple[str, ...]
    has_testmon_db: bool
    diff_range: str = ""
    source: str = "testmon"

    def to_dict(self) -> dict[str, object]:
        return {
            "changed_files": list(self.changed_files),
            "py_changed_code": list(self.py_changed_code),
            "tool_tests": list(self.tool_tests),
            "py_docs_tests": list(self.py_docs_tests),
            "non_py_files": list(self.non_py_files),
            "has_testmon_db": self.has_testmon_db,
            "diff_range": self.diff_range,
            "source": self.source,
            "blind_spots": list(BLIND_SPOTS),
        }


def _parse_jj_summary(stdout: str) -> list[str]:
    files: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2:
            path = parts[1].strip()
            if " => " in path:
                path = path.split(" => ", 1)[1].strip("{} ")
            files.append(path)
    return sorted(set(files))


def _detect_jj_changed(root: Path, *, from_rev: str | None, stack: bool) -> tuple[list[str], str]:
    if stack:
        base = from_rev or "main@origin"
        proc = run_jj(["--no-pager", "diff", "--summary", "--from", base, "--to", "@"], cwd=root)
        return (_parse_jj_summary(proc.stdout) if proc.returncode == 0 else []), f"{base}..@"
    if from_rev:
        proc = run_jj(["--no-pager", "diff", "--summary", "--from", from_rev], cwd=root)
        return (_parse_jj_summary(proc.stdout) if proc.returncode == 0 else []), f"{from_rev}..@"
    proc = run_jj(["--no-pager", "diff", "--summary"], cwd=root)
    if proc.returncode == 0 and proc.stdout.strip():
        return _parse_jj_summary(proc.stdout), "@"
    parent = run_jj(["--no-pager", "diff", "--summary", "-r", "@-"], cwd=root)
    return (_parse_jj_summary(parent.stdout) if parent.returncode == 0 else []), "@-"


def detect_changed_files(
    root: Path,
    *,
    from_rev: str | None = None,
    stack: bool = False,
) -> tuple[list[str], str]:
    """Detect changed workspace-relative file paths via `jj` or `git`."""
    if (root / ".jj").exists():
        return _detect_jj_changed(root, from_rev=from_rev, stack=stack)
    if (root / ".git").exists():
        base = from_rev or ("origin/main" if stack else "HEAD")
        proc = run_git(["diff", "--name-only", base], cwd=root)
        files = sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()})
        return (files if proc.returncode == 0 else []), f"{base}..WORKTREE"
    return [], ""


def _classify_non_core_targets(
    resolved: Path, cleaned: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    docs_tests: set[str] = set()
    tool_tests: set[str] = set()
    for rel in cleaned:
        p = Path(rel)
        if rel.startswith("docs/") or rel == "mkdocs.yml":
            docs_tests.add("tests/docs/test_docsgen.py")
        elif rel.startswith("examples/") and p.suffix == ".py" and not p.name.startswith("_"):
            docs_tests.add(f"tests/docs/test_examples.py -k {p.stem}")
        elif rel.startswith("tools/") and p.suffix == ".py":
            cand = f"tools/test_{p.stem}.py" if not p.name.startswith("test_") else rel
            if (resolved / cand).is_file():
                tool_tests.add(cand)
    return tuple(sorted(tool_tests)), tuple(sorted(docs_tests))


def compute_impact(
    root: Path = REPO_ROOT,
    *,
    files: Sequence[str] = (),
    diff_range: str = "",
) -> ImpactReport:
    """Classify changed files into static checks, tool/docs rules, and testmon selection."""
    resolved = root.resolve()
    cleaned = tuple(sorted({f.strip().lstrip("./").split(":", 1)[0] for f in files if f.strip()}))
    py_code = tuple(
        f
        for f in cleaned
        if f.endswith((".py", ".pyi")) and not f.startswith("docs/") and (resolved / f).is_file()
    )
    non_py = tuple(f for f in cleaned if not f.endswith((".py", ".pyi")))
    tool_tests, docs_tests = _classify_non_core_targets(resolved, cleaned)
    has_db = (resolved / TESTMON_DATA_FILE).is_file()
    return ImpactReport(
        changed_files=cleaned,
        py_changed_code=py_code,
        tool_tests=tool_tests,
        py_docs_tests=docs_tests,
        non_py_files=non_py,
        has_testmon_db=has_db,
        diff_range=diff_range,
        source="testmon" if has_db else "full-fallback",
    )


def build_commands(
    report: ImpactReport,
    *,
    include_integration: bool = False,
    include_docs: bool = False,
) -> list[tuple[str, list[str], bool]]:
    """Build ordered `(label, argv, allow_empty_selection)` steps stopping on first failure."""
    py = [sys.executable, "-m"]
    cmds: list[tuple[str, list[str], bool]] = []
    if report.py_changed_code:
        cmds.append(
            ("ruff check (changed)", [*py, "ruff", "check", *report.py_changed_code], False)
        )
        if any(f.startswith(("python/", "tools/")) for f in report.py_changed_code):
            cmds.append(("repo_lint", [sys.executable, "tools/repo_lint.py"], False))
    if report.tool_tests:
        cmds.append(
            (
                f"tool tests ({len(report.tool_tests)})",
                [*py, "pytest", "-q", *report.tool_tests],
                False,
            )
        )

    tm_flags = ["--testmon-forceselect", "--testmon-nocollect"] if report.has_testmon_db else []
    mode_lbl = "testmon" if report.has_testmon_db else "full fallback"
    if report.py_changed_code or not report.changed_files:
        cmds.append(
            (
                f"unit/arch/typing ({mode_lbl})",
                [*py, "pytest", *tm_flags, "-m", _UNIT_EXPR, "-q"],
                report.has_testmon_db,
            )
        )
        if include_integration:
            cmds.append(
                (
                    f"integration ({mode_lbl})",
                    [*py, "pytest", *tm_flags, "-m", "integration", "-q"],
                    report.has_testmon_db,
                )
            )
    if include_docs or report.py_docs_tests:
        for target in report.py_docs_tests:
            cmds.append((f"docs ({target})", [*py, "pytest", "-q", *shlex.split(target)], False))
    return cmds


def _print_blind_spots(has_db: bool) -> None:
    if not has_db:
        print(
            "\nNote: No .testmondata recording found — running full test selection. "
            "Build a local recording with `python tools/impact.py --record`."
        )
    print("\nNot judged by testmon:")
    for item in BLIND_SPOTS:
        print(f"  - {item}")


def _print_report(
    report: ImpactReport, *, include_integration: bool, include_docs: bool = False
) -> None:
    if report.diff_range:
        print(f"[diff: {report.diff_range}]")
    changed = ", ".join(report.changed_files) or "(none)"
    print(f"Changed files ({len(report.changed_files)}, source={report.source}): {changed}")
    cmds = build_commands(
        report, include_integration=include_integration, include_docs=include_docs
    )
    print(f"\nPlanned inner-loop steps ({len(cmds)}):")
    for label, argv, _ in cmds:
        print(f"  [{label}] {' '.join(argv)}")
    _print_blind_spots(report.has_testmon_db)


def _run_env(root: Path) -> dict[str, str]:
    env = os.environ.copy()
    if root != REPO_ROOT:
        py_dir = str(root / "python")
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{py_dir}:{existing}" if existing else py_dir
    return env


def _run_commands(root: Path, cmds: Sequence[tuple[str, list[str], bool]]) -> int:
    env = _run_env(root)
    if not cmds:
        print("0 checks selected (no changed Python/docs/tool files detected).")
        return 0
    for label, argv, allow_empty in cmds:
        print(f"==> {label}", flush=True)
        proc = subprocess.run(argv, cwd=root, env=env, check=False)
        if proc.returncode == 5 and allow_empty:
            print(
                f"0 tests matched in local .testmondata for [{label}] "
                "(no recorded test executed the changed lines; check blind spots above)."
            )
            continue
        if proc.returncode != 0:
            print(f"FAILED: {label} (exit {proc.returncode})", file=sys.stderr)
            return proc.returncode
    return 0


def _record_testmon(root: Path, *, include_integration: bool, background: bool) -> int:
    if background:
        log_dir = root / ".pytest_cache"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "testmon-record.log"
        cmd = [sys.executable, str(Path(__file__).resolve()), "--record"]
        if include_integration:
            cmd.append("--integration")
        with log_path.open("w", encoding="utf-8") as fh:
            subprocess.Popen(
                cmd,
                cwd=root,
                env=_run_env(root),
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        print(f"Started background .testmondata recording (log: {log_path}).")
        return 0

    env = _run_env(root)
    workers = str(max(2, min(4, (os.cpu_count() or 4) // 2)))
    suites = [(_UNIT_EXPR, "unit/arch/typing")]
    if include_integration:
        suites.append(("integration", "integration"))
    for marker, label in suites:
        argv = [sys.executable, "-m", "pytest", "--testmon", "-n", workers, "-m", marker, "-q"]
        print(f"==> recording .testmondata ({label})", flush=True)
        proc = subprocess.run(argv, cwd=root, env=env, check=False)
        if proc.returncode != 0:
            return proc.returncode
    return 0


@app.command()
def _run_cli(
    *,
    files: Annotated[
        list[str] | None, typer.Option("--files", help="Workspace-relative file paths.")
    ] = None,
    from_rev: Annotated[str | None, typer.Option("--from", help="Diff base revision.")] = None,
    stack: Annotated[
        bool, typer.Option("--stack", help="Diff full current commit stack against main.")
    ] = False,
    run: Annotated[bool, typer.Option("--run", help="Run fast inner-loop checks.")] = False,
    integration: Annotated[
        bool, typer.Option("--integration", help="Include live-PG integration tests.")
    ] = False,
    record: Annotated[
        bool, typer.Option("--record", help="Record local .testmondata (never --tmnet).")
    ] = False,
    record_bg: Annotated[
        bool, typer.Option("--record-bg", help="Refresh .testmondata in the background.")
    ] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON.")] = False,
) -> None:
    resolved_root = REPO_ROOT.resolve()
    if record or record_bg:
        rc = _record_testmon(resolved_root, include_integration=integration, background=record_bg)
        if rc != 0:
            raise typer.Exit(rc)
        return
    diff_range = ""
    if files:
        target_files = list(files)
    else:
        target_files, diff_range = detect_changed_files(
            resolved_root, from_rev=from_rev, stack=stack
        )
    report = compute_impact(resolved_root, files=target_files, diff_range=diff_range)
    if as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        _print_report(report, include_integration=integration)
    if run:
        rc = _run_commands(resolved_root, build_commands(report, include_integration=integration))
        if rc != 0:
            raise typer.Exit(rc)


def main(argv: Sequence[str] | None = None) -> int:
    return run_typer_app(app, list(argv) if argv is not None else sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
