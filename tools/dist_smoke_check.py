"""Shared sdist and wheel smoke validator used by local `verify.py` and GitLab CI."""

import fnmatch
import sys
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

from cyclopts import App, Parameter

MAX_SDIST_KIB = 1024.0
MAX_DEV_WHEEL_MIB = 40.0
MAX_RELEASE_WHEEL_MIB = 5.0

REQUIRED_RELEASE_WHEEL_PATTERNS: tuple[str, ...] = (
    "pgdorm-*manylinux*x86_64.whl",
    "pgdorm-*manylinux*aarch64.whl",
    "pgdorm-*musllinux*x86_64.whl",
    "pgdorm-*musllinux*aarch64.whl",
    "pgdorm-*macosx*arm64.whl",
    "pgdorm-*win_amd64.whl",
)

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
    elif mode == "release":
        missing = [
            pattern
            for pattern in REQUIRED_RELEASE_WHEEL_PATTERNS
            if not any(fnmatch.fnmatch(whl.name, pattern) for whl in wheels)
        ]
        if missing:
            found_names = [whl.name for whl in wheels]
            raise AssertionError(
                f"Missing required release wheel(s) in {dist_dir}: {missing} (found: {found_names})"
            )
        limit_mb = MAX_RELEASE_WHEEL_MIB
    else:
        raise ValueError(f"Unsupported wheel validation mode: {mode!r}")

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


_APP = App(name="dist_smoke_check.py", help=__doc__)


@_APP.default
def _run_cli(
    *,
    dist_dir: Annotated[Path, Parameter(help="Directory containing built sdist and wheel(s).")],
    mode: Annotated[Literal["dev", "release"], Parameter(help="Wheel validation mode.")],
) -> int:
    check_sdist(dist_dir)
    check_wheels(dist_dir, mode=mode)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    sys.exit(main())
