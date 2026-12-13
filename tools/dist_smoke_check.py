"""Shared sdist and wheel smoke validator used by local `verify.py` and GitLab CI."""

import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

from cyclopts import App, Parameter

MAX_SDIST_KIB = 750.0
MAX_DEV_WHEEL_MIB = 40.0
MAX_RELEASE_WHEEL_MIB = 5.0

FORBIDDEN_SDIST_PARTS: tuple[str, ...] = (
    ".research/",
    ".DS_Store",
    "site/",
    "public/",
    ".gitlab/",
    "/crates/pgdorm-wirecov/",
    "/packages/",
    "/docs/",
    "/examples/",
    "/bench/",
    "/tools/",
    "/tests/",
)

FORBIDDEN_WIRECOV_SDIST_PARTS: tuple[str, ...] = (
    ".research/",
    ".DS_Store",
    "site/",
    "public/",
    ".gitlab/",
    "/docs/",
    "/examples/",
    "/bench/",
    "/tools/",
    "/tests/",
)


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


def check_wheels(dist_dir: Path, *, mode: str) -> list[Path]:
    wheels = sorted(dist_dir.glob("pgdorm-*.whl"))
    if mode == "dev":
        if len(wheels) != 1:
            raise AssertionError(f"Expected 1 dev wheel in {dist_dir}, found {wheels}")
        limit_mb = MAX_DEV_WHEEL_MIB
    else:
        if len(wheels) < 2:
            raise AssertionError(f"Expected >= 2 release wheels in {dist_dir}, found {wheels}")
        limit_mb = MAX_RELEASE_WHEEL_MIB

    for whl in wheels:
        mb = whl.stat().st_size / (1024 * 1024)
        print(f"{mode} wheel size: {mb:.2f} MiB ({whl.name})")
        if mb > limit_mb:
            raise AssertionError(f"{whl.name} exceeds {limit_mb:.1f} MiB budget ({mb:.2f} MiB)")
        with zipfile.ZipFile(whl) as zf:
            znames = set(zf.namelist())
            if "pgdorm/py.typed" not in znames:
                raise AssertionError(f"{whl.name} missing pgdorm/py.typed")
            if not any(n.endswith(".dist-info/METADATA") for n in znames):
                raise AssertionError(f"{whl.name} missing .dist-info/METADATA")
    return wheels


def check_wirecov_sdist(dist_dir: Path) -> Path:
    sdists = sorted(dist_dir.glob("pgdorm_wirecov-*.tar.gz"))
    if len(sdists) != 1:
        raise AssertionError(f"Expected 1 pgdorm-wirecov sdist in {dist_dir}, found {sdists}")
    sdist = sdists[0]
    sdist_kb = sdist.stat().st_size / 1024
    print(f"wirecov sdist size: {sdist_kb:.1f} KiB ({sdist.name})")
    if sdist_kb > MAX_SDIST_KIB:
        raise AssertionError(
            f"wirecov sdist exceeds {MAX_SDIST_KIB:.0f} KiB budget: {sdist_kb:.1f} KiB"
        )
    with tarfile.open(sdist) as tf:
        names = tf.getnames()
        forbidden = [n for n in names if any(p in n for p in FORBIDDEN_WIRECOV_SDIST_PARTS)]
        if forbidden:
            raise AssertionError(f"Forbidden files leaked into wirecov sdist: {forbidden[:10]}")
        pkg_infos = [n for n in names if n.endswith("/PKG-INFO") and n.count("/") == 1]
        if len(pkg_infos) != 1:
            raise AssertionError(
                f"Expected 1 top-level PKG-INFO in wirecov sdist, found {pkg_infos}"
            )
        raw_member = tf.extractfile(pkg_infos[0])
        assert raw_member is not None
        pkg_info = raw_member.read().decode("utf-8")
        for needle in (
            "Metadata-Version:",
            "Name: pgdorm-wirecov",
            "Description-Content-Type: text/markdown",
        ):
            if needle not in pkg_info:
                raise AssertionError(f"wirecov sdist PKG-INFO missing {needle!r}")
    print(f"wirecov sdist clean ({len(names)} entries): {sdist.name}")
    return sdist


def check_wirecov_wheels(dist_dir: Path, *, mode: str) -> list[Path]:
    wheels = sorted(dist_dir.glob("pgdorm_wirecov-*.whl"))
    if mode == "dev":
        if len(wheels) != 1:
            raise AssertionError(f"Expected 1 dev wirecov wheel in {dist_dir}, found {wheels}")
        limit_mb = MAX_DEV_WHEEL_MIB
    else:
        if len(wheels) < 2:
            raise AssertionError(
                f"Expected >= 2 release wirecov wheels in {dist_dir}, found {wheels}"
            )
        limit_mb = MAX_RELEASE_WHEEL_MIB

    for whl in wheels:
        mb = whl.stat().st_size / (1024 * 1024)
        print(f"{mode} wirecov wheel size: {mb:.2f} MiB ({whl.name})")
        if mb > limit_mb:
            raise AssertionError(f"{whl.name} exceeds {limit_mb:.1f} MiB budget ({mb:.2f} MiB)")
        with zipfile.ZipFile(whl) as zf:
            znames = set(zf.namelist())
            if "pgdorm_wirecov/py.typed" not in znames:
                raise AssertionError(f"{whl.name} missing pgdorm_wirecov/py.typed")
            if not any(n.endswith(".dist-info/METADATA") for n in znames):
                raise AssertionError(f"{whl.name} missing .dist-info/METADATA")
    return wheels


_APP = App(name="dist_smoke_check.py", help=__doc__)


@_APP.default
def _run_cli(
    *,
    dist_dir: Annotated[Path, Parameter(help="Directory containing built sdist and wheel(s).")],
    mode: Annotated[Literal["dev", "release"], Parameter(help="Wheel validation mode.")],
    wirecov_dist_dir: Annotated[
        Path | None,
        Parameter(help="Optional directory containing built pgdorm-wirecov sdist and wheel(s)."),
    ] = None,
) -> int:
    check_sdist(dist_dir)
    check_wheels(dist_dir, mode=mode)
    if wirecov_dist_dir is not None:
        check_wirecov_sdist(wirecov_dist_dir)
        check_wirecov_wheels(wirecov_dist_dir, mode=mode)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    sys.exit(main())
