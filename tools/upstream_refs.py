"""Vendor and drift-check the famous upstream references behind the Proving Grounds docs.

`refresh` re-vendors pinned sources; `check` (local pre-push hook, cached for 24 h) fails when
upstream changed; `verify` (offline, pytest) proves vendored files still match their pins.
"""

import argparse
import sys
import time
import urllib.error
from pathlib import Path

from upstream_common import REPO_ROOT, Drift
from upstream_git import GIT_SOURCES, git_drift, git_listing, refresh_git, verify_git
from upstream_image import IMAGE_SOURCES, image_drift, refresh_image, registry_tags, verify_image

STAMP = next(
    (
        REPO_ROOT / d / "pgdorm-upstream-drift.stamp"
        for d in (".jj", ".git")
        if (REPO_ROOT / d).is_dir()
    ),
    REPO_ROOT / ".git" / "pgdorm-upstream-drift.stamp",
)


STAMP_TTL_S = 24 * 3600


def verify_all() -> list[str]:
    return [
        *(e for src in GIT_SOURCES.values() for e in verify_git(src)),
        *(e for src in IMAGE_SOURCES.values() for e in verify_image(src)),
    ]


def drift_all() -> list[Drift]:
    found: list[Drift] = []
    for src in GIT_SOURCES.values():
        found += [
            Drift(path=f"{src.name}:{d.path}", pinned=d.pinned, upstream=d.upstream)
            for d in git_drift(src, git_listing(src, src.ref))
        ]
    for img in IMAGE_SOURCES.values():
        found += image_drift(img, registry_tags(img))
    return found


def stamp_fresh(now: float, stamp: Path = STAMP) -> bool:
    try:
        return now - float(stamp.read_text(encoding="utf-8")) < STAMP_TTL_S
    except OSError, ValueError:
        return False


def cmd_check(*, force: bool) -> int:
    now = time.time()
    if not force and stamp_fresh(now):
        print("proving: upstream references checked within the last 24 h (use --force)")
        return 0
    try:
        drifted = drift_all()
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"WARNING: upstream drift check skipped, upstream unreachable ({exc})")
        return 0
    for d in drifted:
        print(f"DRIFT {d.path}: pinned {d.pinned[:12]} -> upstream {d.upstream[:12]}")
    if drifted:
        print(
            "Upstream reference material changed. Run `uv run --no-sync python "
            "tools/upstream_refs.py refresh`, re-run `pytest tests/proving`, and update the "
            "affected solutions and docs."
        )
        return 1
    if STAMP.parent.is_dir():
        STAMP.write_text(str(now), encoding="utf-8")
    print("proving: all pinned upstream references unchanged")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/upstream_refs.py", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify", help="offline: vendored files match their pins")
    chk = sub.add_parser("check", help="online: fail when upstream drifted from the pins")
    chk.add_argument("--force", action="store_true", help="ignore the 24 h success stamp")
    ref = sub.add_parser("refresh", help="online: re-vendor upstream and re-pin")
    ref.add_argument("source", choices=(*GIT_SOURCES, *IMAGE_SOURCES))
    ref.add_argument("--ref", default="master", help="git ref, or image tag for image sources")
    args = parser.parse_args(argv)
    if args.cmd == "verify":
        errors = verify_all()
        print("\n".join(errors) or "proving: vendored references match their pins")
        return 1 if errors else 0
    if args.cmd == "refresh":
        if args.source in IMAGE_SOURCES:
            tag = None if args.ref == "master" else args.ref
            manifest = refresh_image(IMAGE_SOURCES[args.source], tag)
        else:
            manifest = refresh_git(GIT_SOURCES[args.source])
        print(f"re-pinned {manifest.relative_to(REPO_ROOT)}")
        return 0
    return cmd_check(force=args.force)


if __name__ == "__main__":
    sys.exit(main())
