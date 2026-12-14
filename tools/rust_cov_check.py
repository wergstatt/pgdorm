"""Enforce per-crate Rust coverage ratchets and diff coverage via `cargo llvm-cov`.

Stdlib-only and Python 3.11+ compatible so the exact same script runs in local
Python 3.15 (`pre-commit` / `tools/verify.py`) and GitLab CI (`rust:1-slim-bookworm`).
"""

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUDGET = REPO_ROOT / "tools" / "archmap" / "budget.toml"
RUSTUP_BIN = "/opt/homebrew/opt/rustup/bin"
_HUNK_RE = re.compile(r"\+(\d+)(?:,(\d+))?")
_CRATE_SRC_RE = re.compile(r"^crates/([^/]+)/src/.+\.rs$")


@dataclass(frozen=True, kw_only=True, slots=True)
class MetricTotals:
    covered: int
    count: int

    @property
    def percent(self) -> float:
        return (100.0 * self.covered / self.count) if self.count else 100.0


@dataclass(frozen=True, kw_only=True, slots=True)
class CrateCoverage:
    crate: str
    lines: MetricTotals
    regions: MetricTotals


@dataclass(frozen=True, kw_only=True, slots=True)
class CoverageReport:
    crates: dict[str, CrateCoverage]
    file_line_hits: dict[str, dict[int, int]]


@dataclass(frozen=True, kw_only=True, slots=True)
class RustCovBudget:
    diff_floor: float
    lines: dict[str, float]
    regions: dict[str, float]


@dataclass(frozen=True, kw_only=True, slots=True)
class DiffChanges:
    added_lines: dict[str, set[int]]
    new_files: frozenset[str]


@dataclass(frozen=True, kw_only=True, slots=True)
class DiffSummary:
    covered: int
    executable: int
    misses: dict[str, tuple[int, ...]]

    @property
    def percent(self) -> float:
        return (100.0 * self.covered / self.executable) if self.executable else 100.0


def load_rust_cov_budget(
    budget_path: Path = DEFAULT_BUDGET,
    *,
    section: str = "rust_coverage",
) -> RustCovBudget:
    data = tomllib.loads(budget_path.read_text(encoding="utf-8"))
    limits = data.get("limits", {})
    cov_sec = data.get(section, {})
    return RustCovBudget(
        diff_floor=float(limits.get("rust_diff_cov", 90.0)),
        lines={str(k): float(v) for k, v in cov_sec.get("lines", {}).items()},
        regions={str(k): float(v) for k, v in cov_sec.get("regions", {}).items()},
    )


def _extract_rel_crate_path(filename: str) -> tuple[str, str] | None:
    normalized = filename.replace("\\", "/")
    marker = "/crates/"
    idx = normalized.rfind(marker)
    if idx != -1:
        rel = "crates/" + normalized[idx + len(marker) :]
    elif normalized.startswith("crates/"):
        rel = normalized
    else:
        return None
    match = _CRATE_SRC_RE.match(rel)
    if not match:
        return None
    return match.group(1), rel


def _build_line_hits(segments: Sequence[Sequence[object]]) -> dict[int, int]:
    hits: dict[int, int] = {}
    for idx, seg in enumerate(segments):
        if len(seg) < 6:
            continue
        has_count = bool(seg[3])
        is_gap = bool(seg[5])
        if not has_count or is_gap:
            continue
        lno = int(str(seg[0]))
        count = int(str(seg[2]))
        next_lno = int(str(segments[idx + 1][0])) if idx + 1 < len(segments) else lno
        for ln in range(lno, max(lno, next_lno) + 1):
            prev = hits.get(ln)
            if prev is None or count > prev:
                hits[ln] = count
    return hits


def parse_llvm_cov_json(payload: Mapping[str, object]) -> CoverageReport:
    data_list = payload.get("data")
    if not isinstance(data_list, list) or not data_list:
        msg = "Invalid llvm-cov JSON: missing non-empty 'data' array"
        raise ValueError(msg)
    files = data_list[0].get("files", [])
    if not isinstance(files, list):
        msg = "Invalid llvm-cov JSON: missing 'files' list"
        raise TypeError(msg)

    totals: dict[str, list[int]] = {}
    file_hits: dict[str, dict[int, int]] = {}
    for entry in files:
        if not isinstance(entry, dict):
            continue
        parsed = _extract_rel_crate_path(str(entry.get("filename", "")))
        if parsed is None:
            continue
        crate, rel = parsed
        summary = entry.get("summary", {})
        lines_s = summary.get("lines", {})
        regions_s = summary.get("regions", {})
        acc = totals.setdefault(crate, [0, 0, 0, 0])
        acc[0] += int(lines_s.get("covered", 0))
        acc[1] += int(lines_s.get("count", 0))
        acc[2] += int(regions_s.get("covered", 0))
        acc[3] += int(regions_s.get("count", 0))
        segments = entry.get("segments", [])
        if isinstance(segments, list):
            file_hits[rel] = _build_line_hits(segments)

    crates = {
        crate: CrateCoverage(
            crate=crate,
            lines=MetricTotals(covered=acc[0], count=acc[1]),
            regions=MetricTotals(covered=acc[2], count=acc[3]),
        )
        for crate, acc in sorted(totals.items())
    }
    return CoverageReport(crates=crates, file_line_hits=file_hits)


def check_crate_floors(report: CoverageReport, budget: RustCovBudget) -> list[str]:
    errors: list[str] = []
    all_crates = sorted(set(budget.lines) | set(budget.regions))
    for crate in all_crates:
        cov = report.crates.get(crate)
        if cov is None:
            errors.append(f"crate `{crate}` missing from llvm-cov report")
            continue
        line_floor = budget.lines.get(crate)
        if line_floor is not None and cov.lines.percent + 1e-9 < line_floor:
            errors.append(
                f"{crate}: line coverage {cov.lines.percent:.2f}% "
                f"({cov.lines.covered}/{cov.lines.count}) < floor {line_floor:.1f}%"
            )
        reg_floor = budget.regions.get(crate)
        if reg_floor is not None and cov.regions.percent + 1e-9 < reg_floor:
            errors.append(
                f"{crate}: region coverage {cov.regions.percent:.2f}% "
                f"({cov.regions.covered}/{cov.regions.count}) < floor {reg_floor:.1f}%"
            )
    return errors


def _parse_hunk_lines(header: str) -> range:
    match = _HUNK_RE.search(header)
    if not match:
        return range(0)
    start = int(match.group(1))
    count = int(match.group(2)) if match.group(2) is not None else 1
    return range(start, start + count)


def parse_unified_diff(diff_text: str) -> DiffChanges:
    added: dict[str, set[int]] = {}
    new_files: set[str] = set()
    cur_file: str | None = None
    prev_was_dev_null = False

    for line in diff_text.splitlines():
        if line.startswith("--- "):
            prev_was_dev_null = line.strip() == "--- /dev/null"
            cur_file = None
        elif line.startswith("+++ b/"):
            rel = line[6:].strip()
            if _CRATE_SRC_RE.match(rel):
                cur_file = rel
                added.setdefault(rel, set())
                if prev_was_dev_null:
                    new_files.add(rel)
            else:
                cur_file = None
            prev_was_dev_null = False
        elif line.startswith("@@ ") and cur_file is not None:
            added[cur_file].update(_parse_hunk_lines(line))

    return DiffChanges(added_lines=added, new_files=frozenset(new_files))


def check_diff_coverage(
    report: CoverageReport,
    diff: DiffChanges,
    *,
    min_diff_cov: float,
    measured_crates: frozenset[str],
) -> tuple[DiffSummary, list[str]]:
    covered = 0
    executable = 0
    misses: dict[str, tuple[int, ...]] = {}
    errors: list[str] = []

    for rel, lines in sorted(diff.added_lines.items()):
        match = _CRATE_SRC_RE.match(rel)
        if not match or match.group(1) not in measured_crates:
            continue
        file_hits = report.file_line_hits.get(rel, {})
        exec_lines = [ln for ln in sorted(lines) if ln in file_hits]
        hit_lines = [ln for ln in exec_lines if file_hits[ln] > 0]
        missed_lines = tuple(ln for ln in exec_lines if file_hits[ln] == 0)
        covered += len(hit_lines)
        executable += len(exec_lines)
        if missed_lines:
            misses[rel] = missed_lines
        if rel in diff.new_files and exec_lines and not hit_lines:
            errors.append(
                f"new Rust source file `{rel}` has 0.0% coverage (0/{len(exec_lines)} lines)"
            )

    summary = DiffSummary(covered=covered, executable=executable, misses=misses)
    if executable > 0 and summary.percent + 1e-9 < min_diff_cov:
        errors.append(
            f"Rust diff coverage {summary.percent:.1f}% ({covered}/{executable} executable lines) "
            f"< floor {min_diff_cov:.1f}%"
        )
    return summary, errors


def _workspace_crate_names(cargo_toml: Path = REPO_ROOT / "Cargo.toml") -> frozenset[str]:
    data = tomllib.loads(cargo_toml.read_text(encoding="utf-8"))
    members = data.get("workspace", {}).get("members", [])
    root = cargo_toml.parent
    names: set[str] = set()
    for member in members:
        manifest = root / str(member) / "Cargo.toml"
        if not manifest.is_file():
            continue
        pkg = tomllib.loads(manifest.read_text(encoding="utf-8")).get("package", {})
        name = pkg.get("name")
        if isinstance(name, str) and name:
            names.add(name)
    return frozenset(names)


def check_budget_not_lowered(
    current_toml: str,
    base_toml: str,
    *,
    section: str = "rust_coverage",
    workspace_crates: Collection[str] | None = None,
) -> list[str]:
    cur_sec = tomllib.loads(current_toml).get(section, {})
    base_sec = tomllib.loads(base_toml).get(section, {})
    errors: list[str] = []
    for metric in ("lines", "regions"):
        cur_map = {str(k): float(v) for k, v in cur_sec.get(metric, {}).items()}
        base_map = {str(k): float(v) for k, v in base_sec.get(metric, {}).items()}
        for crate, base_val in sorted(base_map.items()):
            cur_val = cur_map.get(crate)
            if cur_val is None and (workspace_crates is None or crate in workspace_crates):
                errors.append(f"[{section}.{metric}] removed crate `{crate}` (was {base_val:.1f}%)")
            elif cur_val is not None and cur_val + 1e-9 < base_val:
                errors.append(
                    f"[{section}.{metric}].{crate} lowered from {base_val:.1f}% to {cur_val:.1f}%"
                )
    return errors


def floor_half_percent(pct: float) -> float:
    return math.floor(pct * 2.0) / 2.0


def _replace_toml_section(text: str, header: str, body_lines: Sequence[str]) -> str:
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        return text
    end = start + 1
    while end < len(lines) and not lines[end].strip().startswith("["):
        if lines[end].strip() == "" and end + 1 < len(lines) and lines[end + 1].startswith("#"):
            break
        end += 1
    rebuilt = [*lines[: start + 1], *body_lines, "", *lines[end:]]
    return "\n".join(rebuilt).rstrip() + "\n"


def ratchet_budget_text(
    budget_text: str,
    report: CoverageReport,
    *,
    section: str = "rust_coverage",
) -> str:
    data = tomllib.loads(budget_text)
    cov_sec = data.get(section, {})
    updated = budget_text
    for metric, getter in (
        ("lines", lambda c: c.lines.percent),
        ("regions", lambda c: c.regions.percent),
    ):
        cur_map = {str(k): float(v) for k, v in cov_sec.get(metric, {}).items()}
        for crate, cov in sorted(report.crates.items()):
            if crate in cur_map:
                cur_map[crate] = max(cur_map[crate], floor_half_percent(getter(cov)))
        body = [f'"{crate}" = {val:.1f}' for crate, val in sorted(cur_map.items())]
        updated = _replace_toml_section(updated, f"[{section}.{metric}]", body)
    return updated


def _cargo_env() -> dict[str, str]:
    env = os.environ.copy()
    if Path(RUSTUP_BIN).is_dir():
        env["PATH"] = f"{RUSTUP_BIN}:{env.get('PATH', '')}"
    return env


LLVM_COV_CLEAN_CMD: tuple[str, ...] = ("cargo", "llvm-cov", "clean", "--locked", "--workspace")
LLVM_COV_RUN_CMD: tuple[str, ...] = (
    "cargo",
    "llvm-cov",
    "--locked",
    "--workspace",
    "--exclude",
    "pgdorm-py",
    "--no-report",
)


def _run_checked(
    cmd: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path = REPO_ROOT,
) -> str:
    proc = subprocess.run(
        list(cmd),
        cwd=cwd,
        env=dict(env) if env is not None else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stdout + "\n" + proc.stderr).strip()
        msg = f"Command failed ({proc.returncode}): {' '.join(cmd)}\n{detail}"
        raise RuntimeError(msg)
    return proc.stdout


def _try_git(args: Sequence[str], *, cwd: Path = REPO_ROOT) -> str | None:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else None


def collect_llvm_cov_report(*, cobertura_path: Path | None = None) -> CoverageReport:
    env = _cargo_env()
    # Wipe stale workspace binaries (e.g. cached CI `target/` across commits) while preserving
    # compiled third-party deps so `llvm-cov report` only inspects current workspace binaries.
    _run_checked(LLVM_COV_CLEAN_CMD, env=env)
    _run_checked(LLVM_COV_RUN_CMD, env=env)
    with tempfile.TemporaryDirectory(prefix="pgdorm-rust-cov-") as tmp:
        json_path = Path(tmp) / "cov.json"
        _run_checked(
            ["cargo", "llvm-cov", "report", "--json", "--output-path", str(json_path)],
            env=env,
        )
        if cobertura_path is not None:
            _run_checked(
                [
                    "cargo",
                    "llvm-cov",
                    "report",
                    "--cobertura",
                    "--output-path",
                    str(cobertura_path),
                ],
                env=env,
            )
        payload = json.loads(json_path.read_text(encoding="utf-8"))
    return parse_llvm_cov_json(payload)


def resolve_diff_base(diff_base: str, *, repo_root: Path = REPO_ROOT) -> str:
    if diff_base != "auto":
        return _try_git(("merge-base", diff_base, "HEAD"), cwd=repo_root) or diff_base
    wt_diff = _run_checked(["git", "diff", "-U0", "HEAD", "--", "crates/"], cwd=repo_root)
    untracked = _run_checked(
        ["git", "ls-files", "--others", "--exclude-standard", "crates/"],
        cwd=repo_root,
    ).strip()
    if wt_diff.strip() or untracked:
        return "HEAD"
    merge_base = _try_git(("merge-base", "origin/main", "HEAD"), cwd=repo_root)
    head = _try_git(("rev-parse", "HEAD"), cwd=repo_root)
    if merge_base and head and merge_base != head:
        return merge_base
    return "HEAD~1"


def _collect_git_diff(diff_base: str) -> DiffChanges:
    resolved = resolve_diff_base(diff_base)
    diff_text = _run_checked(["git", "diff", "-U0", resolved, "--", "crates/"])
    parsed = parse_unified_diff(diff_text)
    untracked_out = _run_checked(["git", "ls-files", "--others", "--exclude-standard", "crates/"])
    added = {k: set(v) for k, v in parsed.added_lines.items()}
    new_files = set(parsed.new_files)
    for raw in untracked_out.splitlines():
        rel = raw.strip()
        if not _CRATE_SRC_RE.match(rel):
            continue
        full = REPO_ROOT / rel
        if full.is_file():
            line_count = len(full.read_text(encoding="utf-8").splitlines())
            added[rel] = set(range(1, line_count + 1))
            new_files.add(rel)
    return DiffChanges(added_lines=added, new_files=frozenset(new_files))


def _print_summary(report: CoverageReport, budget: RustCovBudget) -> None:
    print("Rust coverage (cargo llvm-cov):")
    for crate, cov in sorted(report.crates.items()):
        lf = budget.lines.get(crate)
        rf = budget.regions.get(crate)
        lf_s = f"{lf:.1f}%" if lf is not None else "-"
        rf_s = f"{rf:.1f}%" if rf is not None else "-"
        print(
            f"  {crate:18s} lines={cov.lines.percent:5.2f}% (floor {lf_s:>5s})  "
            f"regions={cov.regions.percent:5.2f}% (floor {rf_s:>5s})"
        )


def _print_diff_misses(summary: DiffSummary) -> None:
    for rel, missed in sorted(summary.misses.items()):
        preview = ", ".join(str(n) for n in missed[:20])
        suffix = f", ... (+{len(missed) - 20} more)" if len(missed) > 20 else ""
        print(f"  missed {rel}: lines {preview}{suffix}", file=sys.stderr)


@dataclass(frozen=True, kw_only=True, slots=True)
class _CovCheckOptions:
    budget: Path = DEFAULT_BUDGET
    section: str = "rust_coverage"
    json_path: Path | None = None
    cobertura: Path | None = None
    diff_base: str | None = None
    check_base_ratchet: str | None = None
    min_diff_cov: float | None = None
    update_budget: Annotated[bool, Parameter(negative="")] = False


_APP = App(
    name="rust_cov_check.py",
    help="Check Rust per-crate coverage ratchets and diff coverage.",
)


def _run_diff_and_ratchet_checks(
    opts: _CovCheckOptions,
    report: CoverageReport,
    budget: RustCovBudget,
    errors: list[str],
) -> None:
    if opts.diff_base:
        diff = _collect_git_diff(opts.diff_base)
        min_cov = opts.min_diff_cov if opts.min_diff_cov is not None else budget.diff_floor
        summary, diff_errors = check_diff_coverage(
            report, diff, min_diff_cov=min_cov, measured_crates=frozenset(report.crates)
        )
        if summary.executable:
            print(
                f"Rust diff coverage vs {opts.diff_base}: "
                f"{summary.percent:.1f}% ({summary.covered}/{summary.executable} executable lines, "
                f"floor {min_cov:.1f}%)"
            )
        else:
            print(f"Rust diff coverage vs {opts.diff_base}: no changed executable lines.")
        if diff_errors:
            _print_diff_misses(summary)
        errors.extend(diff_errors)

    if opts.check_base_ratchet:
        rel_budget = opts.budget.resolve().relative_to(REPO_ROOT).as_posix()
        base_ref = resolve_diff_base(opts.check_base_ratchet)
        base_toml = _run_checked(["git", "show", f"{base_ref}:{rel_budget}"])
        cur_toml = opts.budget.read_text(encoding="utf-8")
        workspace_crates = _workspace_crate_names()
        for sec in (opts.section, "rust_coverage_combined"):
            errors.extend(
                check_budget_not_lowered(
                    cur_toml, base_toml, section=sec, workspace_crates=workspace_crates
                )
            )


@_APP.default
def _run_cli(
    *,
    opts: Annotated[_CovCheckOptions, Parameter(name="*")] = _CovCheckOptions(),
) -> int:
    budget = load_rust_cov_budget(opts.budget, section=opts.section)
    if opts.json_path is not None:
        payload = json.loads(opts.json_path.read_text(encoding="utf-8"))
        report = parse_llvm_cov_json(payload)
    else:
        report = collect_llvm_cov_report(cobertura_path=opts.cobertura)

    _print_summary(report, budget)
    if opts.update_budget:
        updated = ratchet_budget_text(
            opts.budget.read_text(encoding="utf-8"), report, section=opts.section
        )
        opts.budget.write_text(updated, encoding="utf-8")
        print(f"Ratcheted [{opts.section}] floors in {opts.budget}.")
        return 0

    errors = check_crate_floors(report, budget)
    _run_diff_and_ratchet_checks(opts, report, budget, errors)
    if errors:
        print("\nRust coverage check FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
