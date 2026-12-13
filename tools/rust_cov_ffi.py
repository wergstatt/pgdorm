"""Cross-FFI 4-crate LLVM coverage: merges `cargo test` and `pytest` `.profraw` profiles.

Covers `pgdorm-ir`, `pgdorm-compiler`, `pgdorm-wire`, and `pgdorm-py` (PyO3 cdylib)
against real PostgreSQL 18 without mocks, using a dedicated `target/llvm-cov-ffi`
target directory so normal dev/release/benchmark builds remain uninstrumented.

Stdlib-only and Python 3.11+ compatible so local `tools/verify.py` and GitLab CI
(`rust:1-slim-bookworm`) execute the exact same code path.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from rust_cov_check import (
    DEFAULT_BUDGET,
    REPO_ROOT,
    RUSTUP_BIN,
    CoverageReport,
    RustCovBudget,
    check_crate_floors,
    load_rust_cov_budget,
    parse_llvm_cov_json,
    ratchet_budget_text,
)

COMBINED_SECTION = "rust_coverage_combined"
COV_TARGET_DIR = REPO_ROOT / "target" / "llvm-cov-ffi"
MANIFEST_NAME = "rust-cov-manifest.json"
_IGNORE_REGEX = r"(/\.cargo/|/rustc/|/tests/)"


@dataclass(frozen=True, kw_only=True, slots=True)
class LlvmTools:
    profdata: Path
    cov: Path


@dataclass(frozen=True, kw_only=True, slots=True)
class CovManifest:
    so_path: Path
    test_bins: tuple[Path, ...]
    extra_so_paths: tuple[Path, ...] = ()


def _rust_env(
    *,
    instrumented: bool = False,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    if Path(RUSTUP_BIN).is_dir():
        env["PATH"] = f"{RUSTUP_BIN}:{env.get('PATH', '')}"
    if instrumented:
        env["CARGO_TARGET_DIR"] = str(COV_TARGET_DIR)
        existing = env.get("RUSTFLAGS", "").strip()
        flag = "-C instrument-coverage"
        env["RUSTFLAGS"] = f"{existing} {flag}".strip() if flag not in existing else existing
    if extra:
        env.update(extra)
    return env


def _run_checked(cmd: Sequence[str], *, env: Mapping[str, str] | None = None) -> str:
    proc = subprocess.run(
        list(cmd),
        cwd=REPO_ROOT,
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


def locate_llvm_tools() -> LlvmTools:
    sysroot = Path(_run_checked(["rustc", "--print", "sysroot"], env=_rust_env()).strip())
    profdata = next(sysroot.rglob("llvm-profdata"), None)
    cov = next(sysroot.rglob("llvm-cov"), None)
    if profdata is None or cov is None:
        msg = (
            f"llvm-tools-preview binaries not found under {sysroot}; "
            "run `rustup component add llvm-tools-preview`"
        )
        raise FileNotFoundError(msg)
    return LlvmTools(profdata=profdata, cov=cov)


def parse_cargo_test_executables(json_lines: str) -> tuple[Path, ...]:
    bins: list[Path] = []
    seen: set[str] = set()
    for raw in json_lines.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        msg = json.loads(line)
        if msg.get("reason") != "compiler-artifact":
            continue
        profile = msg.get("profile")
        exe = msg.get("executable")
        if (
            isinstance(profile, dict)
            and profile.get("test")
            and isinstance(exe, str)
            and exe not in seen
        ):
            seen.add(exe)
            bins.append(Path(exe))
    return tuple(sorted(bins))


def extract_so_from_wheel(
    wheel_path: Path,
    dest_dir: Path,
    *,
    prefix: str = "pgdorm/_pgdorm",
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel_path) as zf:
        for name in zf.namelist():
            if name.startswith(prefix) and name.endswith(".so"):
                out = dest_dir / Path(name).name
                out.write_bytes(zf.read(name))
                return out
    msg = f"No {prefix}*.so found in wheel {wheel_path}"
    raise FileNotFoundError(msg)


def _find_wheel(wheel_dir: Path, *, pattern: str = "pgdorm-*.whl") -> Path:
    wheels = sorted(wheel_dir.glob(pattern))
    if not wheels:
        msg = f"No {pattern} found in {wheel_dir}"
        raise FileNotFoundError(msg)
    return wheels[-1]


def cargo_profraw_pattern(prof_dir: Path) -> str:
    """Return an absolute `LLVM_PROFILE_FILE` pattern (Cargo sets cwd per crate)."""
    return str(prof_dir.resolve() / "cargo-%p-%m.profraw")


def run_instrumented_cargo_tests(prof_dir: Path) -> tuple[Path, ...]:
    abs_prof_dir = prof_dir.resolve()
    abs_prof_dir.mkdir(parents=True, exist_ok=True)
    build_env = _rust_env(instrumented=True)
    out = _run_checked(
        [
            "cargo",
            "test",
            "--locked",
            "--workspace",
            "--exclude",
            "pgdorm-py",
            "--exclude",
            "pgdorm-wirecov-py",
            "--no-run",
            "--message-format=json",
        ],
        env=build_env,
    )
    bins = parse_cargo_test_executables(out)
    run_env = _rust_env(
        instrumented=True,
        extra={"LLVM_PROFILE_FILE": cargo_profraw_pattern(abs_prof_dir)},
    )
    _run_checked(
        [
            "cargo",
            "test",
            "--locked",
            "--workspace",
            "--exclude",
            "pgdorm-py",
            "--exclude",
            "pgdorm-wirecov-py",
        ],
        env=run_env,
    )
    if not any(abs_prof_dir.glob("cargo-*.profraw")):
        msg = f"No cargo-*.profraw files written to {abs_prof_dir}"
        raise RuntimeError(msg)
    return bins


def write_manifest(path: Path, manifest: CovManifest) -> None:
    payload = {
        "so_path": str(manifest.so_path),
        "test_bins": [str(p) for p in manifest.test_bins],
        "extra_so_paths": [str(p) for p in manifest.extra_so_paths],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def read_manifest(path: Path) -> CovManifest:
    data = json.loads(path.read_text(encoding="utf-8"))
    return CovManifest(
        so_path=Path(data["so_path"]),
        test_bins=tuple(Path(p) for p in data["test_bins"]),
        extra_so_paths=tuple(Path(p) for p in data.get("extra_so_paths", [])),
    )


def build_combined_report(
    *,
    prof_dir: Path,
    objects: Sequence[Path],
    tools: LlvmTools,
) -> CoverageReport:
    profraws = sorted(prof_dir.rglob("*.profraw"))
    if not profraws:
        msg = f"No .profraw files found under {prof_dir}"
        raise FileNotFoundError(msg)
    if not objects:
        msg = "No instrumented object binaries supplied to llvm-cov"
        raise ValueError(msg)

    with tempfile.TemporaryDirectory(prefix="pgdorm-llvm-merge-") as tmp:
        merged = Path(tmp) / "merged.profdata"
        merge_cmd = [
            str(tools.profdata),
            "merge",
            "-sparse",
            *(str(p) for p in profraws),
            "-o",
            str(merged),
        ]
        _run_checked(merge_cmd)
        cmd: list[str] = [
            str(tools.cov),
            "export",
            "--summary-only",
            f"--instr-profile={merged}",
            f"--ignore-filename-regex={_IGNORE_REGEX}",
            str(objects[0]),
        ]
        for extra_obj in objects[1:]:
            cmd.extend(["--object", str(extra_obj)])
        exported = _run_checked(cmd)
    return parse_llvm_cov_json(json.loads(exported))


def _print_combined_summary(report: CoverageReport, budget: RustCovBudget) -> None:
    print("Rust combined 4-crate coverage (cargo test + pytest cross-FFI):")
    for crate, cov in sorted(report.crates.items()):
        lf = budget.lines.get(crate)
        rf = budget.regions.get(crate)
        lf_s = f"{lf:.1f}%" if lf is not None else "-"
        rf_s = f"{rf:.1f}%" if rf is not None else "-"
        print(
            f"  {crate:18s} lines={cov.lines.percent:5.2f}% (floor {lf_s:>5s})  "
            f"regions={cov.regions.percent:5.2f}% (floor {rf_s:>5s})"
        )


def _cmd_prepare(work_dir: Path) -> int:
    work_dir = work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    dist_dir = work_dir / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    wirecov_dist_dir = work_dir / "dist-wirecov"
    wirecov_dist_dir.mkdir(parents=True, exist_ok=True)
    _run_checked(
        ["uv", "run", "--no-sync", "maturin", "build", "--locked", "--out", str(dist_dir)],
        env=_rust_env(instrumented=True),
    )
    _run_checked(
        [
            "uv",
            "run",
            "--no-sync",
            "maturin",
            "build",
            "--locked",
            "-m",
            "packages/pgdorm-wirecov/Cargo.toml",
            "--out",
            str(wirecov_dist_dir),
        ],
        env=_rust_env(instrumented=True),
    )
    overlay_pkg = work_dir / "site-packages" / "pgdorm"
    if overlay_pkg.exists():
        shutil.rmtree(overlay_pkg)
    shutil.copytree(REPO_ROOT / "python" / "pgdorm", overlay_pkg)
    so_path = extract_so_from_wheel(_find_wheel(dist_dir), overlay_pkg)
    overlay_wc = work_dir / "site-packages" / "pgdorm_wirecov"
    if overlay_wc.exists():
        shutil.rmtree(overlay_wc)
    shutil.copytree(
        REPO_ROOT / "packages" / "pgdorm-wirecov" / "python" / "pgdorm_wirecov",
        overlay_wc,
    )
    wc_so_path = extract_so_from_wheel(
        _find_wheel(wirecov_dist_dir, pattern="pgdorm_wirecov-*.whl"),
        overlay_wc,
        prefix="pgdorm_wirecov/_pgdorm_wirecov",
    )
    test_bins = run_instrumented_cargo_tests(work_dir / "rust-prof")
    write_manifest(
        work_dir / MANIFEST_NAME,
        CovManifest(so_path=so_path, test_bins=test_bins, extra_so_paths=(wc_so_path,)),
    )
    print(
        f"Prepared cross-FFI coverage overlay "
        f"({len(test_bins)} Rust test binaries + {so_path.name} + {wc_so_path.name})."
    )
    return 0


def _evaluate_combined(
    report: CoverageReport,
    *,
    budget_path: Path,
    update_budget: bool,
) -> int:
    budget = load_rust_cov_budget(budget_path, section=COMBINED_SECTION)
    _print_combined_summary(report, budget)
    if update_budget:
        updated = ratchet_budget_text(
            budget_path.read_text(encoding="utf-8"), report, section=COMBINED_SECTION
        )
        budget_path.write_text(updated, encoding="utf-8")
        print(f"Ratcheted [{COMBINED_SECTION}] floors in {budget_path}.")
        return 0
    errors = check_crate_floors(report, budget)
    if errors:
        print("\nRust combined coverage check FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    return 0


def _cmd_combine(work_dir: Path, *, budget_path: Path, update_budget: bool) -> int:
    work_dir = work_dir.resolve()
    manifest = read_manifest(work_dir / MANIFEST_NAME)
    tools = locate_llvm_tools()
    report = build_combined_report(
        prof_dir=work_dir / "rust-prof",
        objects=(manifest.so_path, *manifest.extra_so_paths, *manifest.test_bins),
        tools=tools,
    )
    return _evaluate_combined(report, budget_path=budget_path, update_budget=update_budget)


def _cmd_combine_ci(
    cov_wheel_dir: Path,
    profraw_dir: Path,
    *,
    wirecov_wheel_dir: Path | None = None,
    budget_path: Path,
    update_budget: bool,
) -> int:
    abs_wheel_dir = cov_wheel_dir.resolve()
    abs_profraw_dir = profraw_dir.resolve()
    tools = locate_llvm_tools()
    with tempfile.TemporaryDirectory(prefix="pgdorm-ci-ffi-") as tmp:
        tmp_path = Path(tmp)
        so_paths: list[Path] = [extract_so_from_wheel(_find_wheel(abs_wheel_dir), tmp_path)]
        if wirecov_wheel_dir is not None:
            so_paths.append(
                extract_so_from_wheel(
                    _find_wheel(wirecov_wheel_dir.resolve(), pattern="pgdorm_wirecov-*.whl"),
                    tmp_path,
                    prefix="pgdorm_wirecov/_pgdorm_wirecov",
                )
            )
        test_bins = run_instrumented_cargo_tests(abs_profraw_dir)
        report = build_combined_report(
            prof_dir=abs_profraw_dir,
            objects=(*so_paths, *test_bins),
            tools=tools,
        )
    return _evaluate_combined(report, budget_path=budget_path, update_budget=update_budget)


_APP = App(
    name="rust_cov_ffi.py",
    help="Cross-FFI 4-crate Rust LLVM coverage harness.",
)


@_APP.command(name="prepare", help="Build instrumented wheel overlay & run cargo tests.")
def _cli_prepare(
    *,
    work_dir: Annotated[Path, Parameter(help="Working directory for instrumented artifacts.")],
) -> int:
    return _cmd_prepare(work_dir)


@_APP.command(name="combine", help="Merge cargo + pytest profraws and check floors.")
def _cli_combine(
    *,
    work_dir: Annotated[Path, Parameter(help="Working directory containing rust-prof + manifest.")],
    budget: Annotated[Path, Parameter(help="Path to budget.toml.")] = DEFAULT_BUDGET,
    update_budget: Annotated[
        bool, Parameter(negative="", help="Ratchet budget floors to current coverage.")
    ] = False,
) -> int:
    ratchet = update_budget or os.environ.get("PGDORM_UPDATE_RUST_COV_BUDGET") == "1"
    return _cmd_combine(work_dir, budget_path=budget, update_budget=ratchet)


@_APP.command(name="combine-ci", help="Merge CI wheel + profraw artifacts with cargo tests.")
def _cli_combine_ci(
    *,
    cov_wheel_dir: Annotated[Path, Parameter(help="Directory containing instrumented wheel.")],
    profraw_dir: Annotated[Path, Parameter(help="Directory containing pytest .profraw files.")],
    wirecov_wheel_dir: Annotated[
        Path | None,
        Parameter(help="Optional directory containing instrumented pgdorm-wirecov wheel."),
    ] = None,
    budget: Annotated[Path, Parameter(help="Path to budget.toml.")] = DEFAULT_BUDGET,
    update_budget: Annotated[
        bool, Parameter(negative="", help="Ratchet budget floors to current coverage.")
    ] = False,
) -> int:
    ratchet = update_budget or os.environ.get("PGDORM_UPDATE_RUST_COV_BUDGET") == "1"
    return _cmd_combine_ci(
        cov_wheel_dir,
        profraw_dir,
        wirecov_wheel_dir=wirecov_wheel_dir,
        budget_path=budget,
        update_budget=ratchet,
    )


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
