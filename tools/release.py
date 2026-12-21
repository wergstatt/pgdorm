"""SemVer & Conventional Commits verifier and release bumper CLI for pgdorm."""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from ci_dedup import write_verify_suite_file
from release_git import (
    REPO_ROOT,
    SEMVER_RE,
    Version,
    build_macos_wheel,
    bump_version_files,
    check_mr,
    check_pypi_version_free,
    find_previous_tag,
    has_active_allowed_signers,
    list_release_tags,
    read_cargo_lock_version,
    read_cargo_version,
    read_cargo_version_at_ref,
    read_commit_messages,
    tag_exists,
    verify_release,
    verify_tag_signature,
)
from release_notes import (
    BREAKING_FOOTER_RE,
    CONVENTIONAL_RE,
    BumpLevel,
    ParsedCommit,
    compute_required_bump,
    generate_release_notes,
    parse_conventional_commit,
)

__all__ = [
    "BREAKING_FOOTER_RE",
    "CONVENTIONAL_RE",
    "SEMVER_RE",
    "BumpLevel",
    "ParsedCommit",
    "Version",
    "build_macos_wheel",
    "bump_version_files",
    "check_mr",
    "check_pypi_version_free",
    "compute_required_bump",
    "find_previous_tag",
    "generate_release_notes",
    "has_active_allowed_signers",
    "list_release_tags",
    "parse_conventional_commit",
    "read_cargo_lock_version",
    "read_cargo_version",
    "read_cargo_version_at_ref",
    "read_commit_messages",
    "tag_exists",
    "verify_release",
    "verify_tag_signature",
]

_APP = App(
    name="release.py",
    help="SemVer & Conventional Commits verifier and release bumper for pgdorm.",
)


@_APP.command(name="check-msg", help="Validate a single commit message file (commit-msg hook).")
def _cmd_check_msg(
    path: Annotated[Path, Parameter(help="Path to the commit message file.")],
) -> int:
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    lines = [ln for ln in raw_lines if not ln.startswith("#")]
    msg = "\n".join(lines).strip()
    if not msg:
        print("ERROR: empty commit message.", file=sys.stderr)
        return 1
    first = msg.splitlines()[0].strip()
    if first.startswith(("Merge ", "Revert ")):
        return 0
    try:
        parse_conventional_commit(msg)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


@_APP.command(name="check-commits", help="Validate Conventional Commits in a git range.")
def _cmd_check_commits(
    *,
    rev_range: Annotated[
        str | None,
        Parameter(name="--range", help="Git range (default: last v* tag..HEAD)."),
    ] = None,
) -> int:
    if not rev_range:
        prev_tag = find_previous_tag()
        rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    messages = read_commit_messages(rev_range)
    bump, invalid = compute_required_bump(messages)
    if invalid:
        print(f"Found {len(invalid)} non-conventional commit(s) in {rev_range}:", file=sys.stderr)
        for err in invalid:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(f"OK: {len(messages)} commit(s) in {rev_range} are valid (implied bump: {bump.label()}).")
    return 0


@_APP.command(name="next-version", help="Compute minimum SemVer bump since last v* tag.")
def _cmd_next_version(
    *,
    since: Annotated[str | None, Parameter(help="Base tag (default: latest reachable v*).")] = None,
    promote_stable: Annotated[
        bool, Parameter(negative="", help="Promote 0.x breaking -> 1.0.")
    ] = False,
) -> int:
    current = read_cargo_version()
    prev_tag = since or find_previous_tag()
    rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    messages = read_commit_messages(rev_range)
    bump, invalid = compute_required_bump(messages)
    if invalid:
        for err in invalid:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    base = Version.from_tag(prev_tag) if prev_tag else current
    suggested = base.bump(bump, promote_stable=promote_stable) if prev_tag else current
    print(f"Current Cargo.toml version : {current}")
    print(f"Previous reachable tag     : {prev_tag or '(none — initial release)'}")
    print(f"Commits analyzed           : {len(messages)} ({rev_range})")
    print(f"Implied SemVer bump        : {bump.label()}")
    print(f"Suggested next version     : {suggested}")
    return 0


@_APP.command(name="check-mr", help="Enforce Conventional Commits and SemVer bump on MRs.")
def _cmd_check_mr(
    *,
    base_ref: Annotated[str, Parameter(help="Target branch ref (e.g. origin/main).")],
) -> int:
    try:
        ver, bump = check_mr(base_ref=base_ref)
    except (TypeError, ValueError, RuntimeError) as exc:
        print(f"MR SemVer check failed: {exc}", file=sys.stderr)
        return 1
    print(f"OK: MR version {ver} passes SemVer & Conventional Commits (bump: {bump.label()}).")
    return 0


@_APP.command(name="verify", help="Verify tag/Cargo/SemVer/signature parity.")
def _cmd_verify(
    *,
    tag: Annotated[str | None, Parameter(help="Target tag (default: v<Cargo.toml>).")] = None,
    check_signature: Annotated[bool, Parameter(negative="", help="Verify SSH signature.")] = False,
    check_unique: Annotated[bool, Parameter(negative="", help="Fail if tag exists.")] = False,
    check_pypi: Annotated[bool, Parameter(negative="", help="Fail if version is on PyPI.")] = False,
    skip_commits: Annotated[bool, Parameter(negative="", help="Skip commit SemVer check.")] = False,
    write_notes: Annotated[Path | None, Parameter(help="Write generated notes to path.")] = None,
    write_dotenv: Annotated[Path | None, Parameter(help="Write RELEASE_* dotenv file.")] = None,
    write_verify_suite: Annotated[Path | None, Parameter(help="Write child CI YAML path.")] = None,
) -> int:
    resolved_tag = tag or f"v{read_cargo_version()}"
    try:
        ver = verify_release(
            tag=resolved_tag,
            check_signature=check_signature,
            check_commits=not skip_commits,
            check_unique=check_unique,
            check_pypi=check_pypi,
            write_notes=write_notes,
            write_dotenv=write_dotenv,
        )
        if write_verify_suite:
            write_verify_suite_file(write_verify_suite, ci_path=REPO_ROOT / ".gitlab-ci.yml")
    except (TypeError, ValueError) as exc:
        print(f"Release verification failed: {exc}", file=sys.stderr)
        return 1
    print(f"OK: release v{ver} matches Cargo.toml, Cargo.lock, and SemVer rules.")
    return 0


@_APP.command(name="notes", help="Render release notes from Conventional Commits.")
def _cmd_notes(
    *,
    since: Annotated[str | None, Parameter(help="Base tag (default: latest reachable v*).")] = None,
    version: Annotated[str | None, Parameter(help="Target version (default: Cargo.toml).")] = None,
) -> int:
    ver = Version.parse(version) if version else read_cargo_version()
    prev_tag = since or find_previous_tag(exclude_tag=f"v{ver}")
    rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    messages = read_commit_messages(rev_range)
    print(generate_release_notes(ver, messages, prev_tag=prev_tag))
    return 0


@_APP.command(name="bump", help="Bump Cargo.toml version.")
def _cmd_bump(
    version: Annotated[str, Parameter(help="Target version (e.g. 0.2.0, 1.0.0) or 'auto'.")],
    *,
    promote_stable: Annotated[
        bool, Parameter(negative="", help="Promote 0.x breaking -> 1.0.")
    ] = False,
) -> int:
    current = read_cargo_version()
    if version == "auto":
        prev_tag = find_previous_tag()
        rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
        bump, invalid = compute_required_bump(read_commit_messages(rev_range))
        if invalid:
            for err in invalid:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        if bump is BumpLevel.NONE:
            print("No feat/fix/perf/breaking commits found; nothing to bump.")
            return 0
        target = current.bump(bump, promote_stable=promote_stable)
    else:
        target = Version.parse(version)

    bump_version_files(target)
    print(f"Bumped Cargo.toml: {current} -> {target}")
    print("Next steps:")
    print("  1. Sync lockfile:  cargo metadata --format-version 1 > /dev/null")
    print(f"  2. Commit release: jj commit -m 'chore(release): prepare v{target}'")
    print("  3. Preview notes:  uv run --no-sync python tools/release.py notes")
    return 0


def _check_branch_commits(local_ref: str, rev_range: str) -> int:
    messages = read_commit_messages(rev_range)
    _bump, invalid = compute_required_bump(messages)
    if not invalid:
        return 0
    print(f"pre-push blocked {local_ref}:", file=sys.stderr)
    for err in invalid:
        print(f"  - {err}", file=sys.stderr)
    return 1


def _verify_pushed_ref(local_ref: str, local_sha: str, remote_sha: str, *, zero_sha: str) -> int:
    if local_sha == zero_sha:
        return 0
    if local_ref.startswith("refs/tags/v"):
        tag = local_ref.removeprefix("refs/tags/")
        try:
            verify_release(tag=tag, check_signature=True, check_commits=True)
        except (TypeError, ValueError) as exc:
            print(f"pre-push blocked tag {tag}: {exc}", file=sys.stderr)
            return 1
        return 0
    rev_range = local_sha if remote_sha == zero_sha else f"{remote_sha}..{local_sha}"
    return _check_branch_commits(local_ref, rev_range)


@_APP.command(name="pre-push", help="Git pre-push validator for commits and v* tags.")
def _cmd_pre_push() -> int:
    # Git passes lines of: <local_ref> <local_sha> <remote_ref> <remote_sha>
    zero_sha = "0" * 40
    lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    if not lines:
        return _cmd_check_commits(rev_range=None)

    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, _remote_ref, remote_sha = parts
        rc = _verify_pushed_ref(local_ref, local_sha, remote_sha, zero_sha=zero_sha)
        if rc != 0:
            return rc
    return 0


@_APP.command(
    name="build-macos-wheel",
    help="Build a stripped Apple Silicon (aarch64-apple-darwin) release wheel and run twine check.",
)
def _cmd_build_macos_wheel(
    *,
    out_dir: Annotated[Path, Parameter(help="Output directory for built wheel(s).")] = (
        REPO_ROOT / "dist"
    ),
    python: Annotated[str, Parameter(help="Target Python interpreter for maturin -i.")] = (
        "python3.15"
    ),
) -> int:
    try:
        wheels = build_macos_wheel(out_dir=out_dir, python=python)
    except RuntimeError as exc:
        print(f"macOS wheel build failed: {exc}", file=sys.stderr)
        return 1
    for whl in wheels:
        size_mb = whl.stat().st_size / (1024 * 1024)
        print(f"OK: built and verified {whl} ({size_mb:.2f} MiB)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    res: object = _APP(list(argv) if argv is not None else None, result_action="return_value")
    return res if isinstance(res, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
