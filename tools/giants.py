"""ADR-0001 Giants Test Harness: sparse shallow sync, offline verify, and online drift check."""

import argparse
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOCKFILE = REPO_ROOT / "tests" / "cases" / "giants.lock.toml"
DEFAULT_CACHE_DIR = REPO_ROOT / ".research" / "giants"

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, kw_only=True, slots=True)
class GiantSpec:
    name: str
    repo: str
    ref: str
    commit: str
    licence: str
    sparse_paths: tuple[str, ...]
    pytest_targets: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftReport:
    name: str
    pinned: str
    upstream: str

    @property
    def drifted(self) -> bool:
        return self.pinned != self.upstream


def _parse_spec(name: str, raw: dict[str, object]) -> GiantSpec:
    repo = str(raw["repo"])
    ref = str(raw.get("ref", "HEAD"))
    commit = str(raw["commit"]).lower()
    licence = str(raw["licence"])
    sparse_raw = raw.get("sparse_paths", [])
    targets_raw = raw.get("pytest_targets", [])
    if not isinstance(sparse_raw, list) or not all(isinstance(p, str) for p in sparse_raw):
        raise ValueError(f"{name}: sparse_paths must be a list of strings")
    if not isinstance(targets_raw, list) or not all(isinstance(p, str) for p in targets_raw):
        raise ValueError(f"{name}: pytest_targets must be a list of strings")
    return GiantSpec(
        name=name,
        repo=repo,
        ref=ref,
        commit=commit,
        licence=licence,
        sparse_paths=tuple(sparse_raw),
        pytest_targets=tuple(targets_raw),
    )


def load_lockfile(lockfile: Path = DEFAULT_LOCKFILE) -> tuple[GiantSpec, ...]:
    data = tomllib.loads(lockfile.read_text(encoding="utf-8"))
    giants_tbl = data.get("giants")
    if not isinstance(giants_tbl, dict) or not giants_tbl:
        raise ValueError(f"{lockfile}: missing non-empty [giants.*] table")
    return tuple(_parse_spec(name, raw) for name, raw in giants_tbl.items())


def select_giants(specs: Sequence[GiantSpec], giant: str | None = None) -> tuple[GiantSpec, ...]:
    if giant is None:
        return tuple(specs)
    selected = tuple(s for s in specs if s.name == giant)
    if not selected:
        known = ", ".join(s.name for s in specs)
        raise ValueError(f"unknown giant {giant!r}; expected one of: {known}")
    return selected


def validate_spec(spec: GiantSpec) -> list[str]:
    errs: list[str] = []
    if not spec.repo:
        errs.append(f"{spec.name}: empty repo")
    if not _SHA_RE.match(spec.commit):
        errs.append(f"{spec.name}: commit {spec.commit!r} is not a 40-char hex SHA")
    if not spec.licence:
        errs.append(f"{spec.name}: empty licence")
    if not spec.sparse_paths:
        errs.append(f"{spec.name}: sparse_paths must not be empty")
    return errs


def _run_git(args: Sequence[str], *, cwd: Path | None = None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def head_sha(dest: Path) -> str | None:
    if not (dest / ".git").exists():
        return None
    try:
        return _run_git(["rev-parse", "HEAD"], cwd=dest).lower()
    except subprocess.CalledProcessError:
        return None


def sync_giant(spec: GiantSpec, *, cache_dir: Path = DEFAULT_CACHE_DIR) -> Path:
    dest = cache_dir / spec.name
    if head_sha(dest) == spec.commit:
        return dest
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_git(["init", "-q", str(dest)])
    _run_git(["remote", "add", "origin", spec.repo], cwd=dest)
    _run_git(["config", "core.sparseCheckout", "true"], cwd=dest)
    _run_git(["sparse-checkout", "set", "--no-cone", *spec.sparse_paths], cwd=dest)
    _run_git(["fetch", "--depth=1", "--filter=blob:none", "origin", spec.commit], cwd=dest)
    _run_git(["checkout", "-q", "FETCH_HEAD"], cwd=dest)
    return dest


def verify_giant(spec: GiantSpec, *, cache_dir: Path = DEFAULT_CACHE_DIR) -> list[str]:
    errs = validate_spec(spec)
    dest = cache_dir / spec.name
    actual = head_sha(dest)
    if actual is None:
        errs.append(f"{spec.name}: not materialized at {dest} (run `tools/giants.py sync`)")
        return errs
    if actual != spec.commit:
        errs.append(f"{spec.name}: HEAD {actual} != pinned {spec.commit}")
    for rel in spec.sparse_paths:
        if not (dest / rel).exists():
            errs.append(f"{spec.name}: missing sparse path {rel!r} under {dest}")
    return errs


def check_giant_drift(spec: GiantSpec) -> DriftReport:
    out = _run_git(["ls-remote", spec.repo, spec.ref])
    first = out.splitlines()[0] if out else ""
    upstream = first.split()[0].lower() if first else ""
    if not _SHA_RE.match(upstream):
        raise RuntimeError(f"{spec.name}: unable to resolve {spec.ref} at {spec.repo}")
    return DriftReport(name=spec.name, pinned=spec.commit, upstream=upstream)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ADR-0001 upstream giants test harness")
    parser.add_argument("--lockfile", type=Path, default=DEFAULT_LOCKFILE)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("sync", "verify", "check"):
        p = sub.add_parser(name)
        p.add_argument("--giant", default=None, help="Limit operation to one giant")
    return parser


def _cmd_sync(specs: Sequence[GiantSpec], cache_dir: Path) -> int:
    for spec in specs:
        dest = sync_giant(spec, cache_dir=cache_dir)
        print(f"synced {spec.name} @ {spec.commit[:12]} -> {dest}")
    return 0


def _cmd_verify(specs: Sequence[GiantSpec], cache_dir: Path) -> int:
    errors: list[str] = []
    for spec in specs:
        errors.extend(verify_giant(spec, cache_dir=cache_dir))
    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(f"verified {len(specs)} giant(s) cleanly")
    return 0


def _cmd_check(specs: Sequence[GiantSpec]) -> int:
    drifted = 0
    for spec in specs:
        report = check_giant_drift(spec)
        status = "DRIFT" if report.drifted else "OK"
        print(
            f"{status:5s} {report.name}: "
            f"pinned={report.pinned[:12]} upstream={report.upstream[:12]}"
        )
        if report.drifted:
            drifted += 1
    return 1 if drifted else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    specs = select_giants(load_lockfile(args.lockfile), args.giant)
    if args.cmd == "sync":
        return _cmd_sync(specs, args.cache_dir)
    if args.cmd == "verify":
        return _cmd_verify(specs, args.cache_dir)
    return _cmd_check(specs)


if __name__ == "__main__":
    raise SystemExit(main())
