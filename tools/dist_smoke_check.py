"""Shared sdist and wheel smoke validator used by local `verify.py` and GitLab CI."""

import fnmatch
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

import typer

MAX_SDIST_KIB = 1024.0
MAX_DEV_WHEEL_MIB = 1.5
MAX_RELEASE_WHEEL_MIB = 1.5

REQUIRED_DEV_WHEEL_PATTERNS: tuple[str, ...] = ("pgdorm-*-py3-none-any.whl",)
REQUIRED_RELEASE_WHEEL_PATTERNS: tuple[str, ...] = ("pgdorm-*-py3-none-any.whl",)

FORBIDDEN_SDIST_PARTS: tuple[str, ...] = (
    ".research/",
    ".DS_Store",
    "site/",
    "public/",
    ".github/",
    ".gitlab/",
    "/packages/",
    "/docs/",
    "/examples/",
    "/bench/",
    "/tools/",
    "/tests/",
)

FORBIDDEN_NATIVE_SUFFIXES: tuple[str, ...] = (".so", ".pyd", ".dll", ".dylib", ".rs")
FORBIDDEN_NATIVE_BASENAMES: frozenset[str] = frozenset({"Cargo.toml", "Cargo.lock"})
REQUIRED_CORE_DEPS: tuple[str, ...] = ("psycopg", "pydantic", "typer")


def _find_native_artifacts(names: Sequence[str]) -> list[str]:
    bad: list[str] = []
    for name in names:
        basename = name.rsplit("/", 1)[-1]
        if basename in FORBIDDEN_NATIVE_BASENAMES or name.lower().endswith(
            FORBIDDEN_NATIVE_SUFFIXES
        ):
            bad.append(name)
    return bad


def check_sdist(dist_dir: Path) -> Path:
    sdists = sorted(dist_dir.glob("pgdorm-*.tar.gz"))
    if len(sdists) != 1:
        raise AssertionError(f"Expected 1 sdist in {dist_dir}, found {sdists}")
    sdist = sdists[0]
    sdist_kb = sdist.stat().st_size / 1024
    print(f"sdist size: {sdist_kb:.1f} KiB ({sdist.name})")
    if sdist_kb > MAX_SDIST_KIB:
        raise AssertionError(f"sdist exceeds {MAX_SDIST_KIB:.0f} KiB budget: {sdist_kb:.1f} KiB")

    with tarfile.open(sdist) as tf:
        names = tf.getnames()
        forbidden = [n for n in names if any(p in n for p in FORBIDDEN_SDIST_PARTS)]
        if forbidden:
            raise AssertionError(f"Forbidden files leaked into sdist: {forbidden[:10]}")
        native = _find_native_artifacts(names)
        if native:
            raise AssertionError(f"Native/compiled files leaked into sdist: {native[:10]}")
        pkg_infos = [n for n in names if n.endswith("/PKG-INFO") and n.count("/") == 1]
        if len(pkg_infos) != 1:
            raise AssertionError(f"Expected 1 top-level PKG-INFO in sdist, found {pkg_infos}")
        raw_member = tf.extractfile(pkg_infos[0])
        assert raw_member is not None
        pkg_info = raw_member.read().decode("utf-8")
        for needle in (
            "Metadata-Version:",
            "Name: pgdorm",
            "Description-Content-Type: text/markdown",
        ):
            if needle not in pkg_info:
                raise AssertionError(f"sdist PKG-INFO missing {needle!r}")
    print(f"sdist clean ({len(names)} entries): {sdist.name}")
    return sdist


def _check_required_patterns(
    dist_dir: Path,
    wheels: Sequence[Path],
    patterns: Sequence[str],
    *,
    mode: str,
) -> None:
    missing = [
        pattern
        for pattern in patterns
        if not any(fnmatch.fnmatch(whl.name, pattern) for whl in wheels)
    ]
    if missing:
        found_names = [whl.name for whl in wheels]
        raise AssertionError(
            f"Missing required {mode} wheel(s) in {dist_dir}: {missing} (found: {found_names})"
        )


def _validate_wheel_archive(whl: Path, *, mode: str, limit_mb: float) -> None:
    mb = whl.stat().st_size / (1024 * 1024)
    print(f"{mode} wheel size: {mb:.2f} MiB ({whl.name})")
    if mb > limit_mb:
        raise AssertionError(f"{whl.name} exceeds {limit_mb:.1f} MiB budget ({mb:.2f} MiB)")
    with zipfile.ZipFile(whl) as zf:
        znames = zf.namelist()
        native = _find_native_artifacts(znames)
        if native:
            raise AssertionError(f"Native/compiled files leaked into {whl.name}: {native[:10]}")
        zset = set(znames)
        if "pgdorm/py.typed" not in zset:
            raise AssertionError(f"{whl.name} missing pgdorm/py.typed")
        meta_entries = [n for n in zset if n.endswith(".dist-info/METADATA")]
        if not meta_entries:
            raise AssertionError(f"{whl.name} missing .dist-info/METADATA")
        metadata = zf.read(meta_entries[0]).decode("utf-8")
        for dep in REQUIRED_CORE_DEPS:
            if f"Requires-Dist: {dep}" not in metadata:
                raise AssertionError(f"{whl.name} METADATA missing core dependency {dep!r}")


def check_wheels(dist_dir: Path, *, mode: str) -> list[Path]:
    wheels = sorted(dist_dir.glob("pgdorm-*.whl"))
    if mode == "dev":
        patterns = REQUIRED_DEV_WHEEL_PATTERNS
        limit_mb = MAX_DEV_WHEEL_MIB
    elif mode == "release":
        patterns = REQUIRED_RELEASE_WHEEL_PATTERNS
        limit_mb = MAX_RELEASE_WHEEL_MIB
    else:
        raise ValueError(f"Unsupported wheel validation mode: {mode!r}")

    expected = len(patterns)
    if len(wheels) != expected:
        raise AssertionError(f"Expected {expected} {mode} wheel in {dist_dir}, found {wheels}")
    _check_required_patterns(dist_dir, wheels, patterns, mode=mode)

    for whl in wheels:
        _validate_wheel_archive(whl, mode=mode, limit_mb=limit_mb)
    return wheels


_APP = typer.Typer(
    name="dist_smoke_check.py",
    help=__doc__,
    pretty_exceptions_show_locals=False,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command()
def _run_cli(
    *,
    dist_dir: Annotated[
        Path, typer.Option("--dist-dir", help="Directory containing built sdist and wheel(s).")
    ],
    mode: Annotated[
        Literal["dev", "release"], typer.Option("--mode", help="Wheel validation mode.")
    ],
) -> None:
    check_sdist(dist_dir)
    check_wheels(dist_dir, mode=mode)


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
    sys.exit(main())
