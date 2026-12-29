"""SemVer & Conventional Commits verifier and release bumper CLI for pgdorm."""

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from ci_dedup import write_verify_suite_file
from release_git import (
    REPO_ROOT,
    SEMVER_RE,
    Version,
    bump_version_files,
    check_mr,
    check_pypi_version_free,
    find_previous_tag,
    has_active_allowed_signers,
    list_release_tags,
    read_commit_messages,
    read_engine_version,
    read_init_version,
    read_project_version,
    read_project_version_at_ref,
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
    "bump_version_files",
    "check_mr",
    "check_pypi_version_free",
    "compute_required_bump",
    "find_previous_tag",
    "generate_release_notes",
    "has_active_allowed_signers",
    "list_release_tags",
    "parse_conventional_commit",
    "read_commit_messages",
    "read_engine_version",
    "read_init_version",
    "read_project_version",
    "read_project_version_at_ref",
    "tag_exists",
    "verify_release",
    "verify_tag_signature",
]

_APP = typer.Typer(
    name="release.py",
    help="SemVer & Conventional Commits verifier and release bumper for pgdorm.",
    pretty_exceptions_show_locals=False,
    add_completion=False,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command(name="check-msg", help="Validate a single commit message file (commit-msg hook).")
def _cmd_check_msg(
    path: Annotated[Path, typer.Argument(help="Path to the commit message file.")],
) -> None:
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    lines = [ln for ln in raw_lines if not ln.startswith("#")]
    msg = "\n".join(lines).strip()
    if not msg:
        print("ERROR: empty commit message.", file=sys.stderr)
        raise typer.Exit(1)
    first = msg.splitlines()[0].strip()
    if first.startswith(("Merge ", "Revert ")):
        return
    try:
        parse_conventional_commit(msg)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc


def _run_check_commits(rev_range: str | None) -> int:
    resolved_range = rev_range.strip() if rev_range else ""
    if not resolved_range:
        prev_tag = find_previous_tag()
        resolved_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    try:
        messages = read_commit_messages(resolved_range)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    bump, invalid = compute_required_bump(messages)
    if invalid:
        print(
            f"Found {len(invalid)} non-conventional commit(s) in {resolved_range}:",
            file=sys.stderr,
        )
        for err in invalid:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(
        f"OK: {len(messages)} commit(s) in {resolved_range} are valid "
        f"(implied bump: {bump.label()})."
    )
    return 0


@_APP.command(name="check-commits", help="Validate Conventional Commits in a git range.")
def _cmd_check_commits(
    *,
    rev_range: Annotated[
        str | None,
        typer.Option("--range", help="Git range (default: last v* tag..HEAD)."),
    ] = None,
) -> None:
    rc = _run_check_commits(rev_range)
    if rc != 0:
        raise typer.Exit(rc)


@_APP.command(name="next-version", help="Compute minimum SemVer bump since last v* tag.")
def _cmd_next_version(
    *,
    since: Annotated[
        str | None, typer.Option("--since", help="Base tag (default: latest reachable v*).")
    ] = None,
    promote_stable: Annotated[
        bool, typer.Option("--promote-stable", help="Promote 0.x breaking -> 1.0.")
    ] = False,
) -> None:
    current = read_project_version()
    prev_tag = since or find_previous_tag()
    rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    try:
        messages = read_commit_messages(rev_range)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    bump, invalid = compute_required_bump(messages)
    if invalid:
        for err in invalid:
            print(f"ERROR: {err}", file=sys.stderr)
        raise typer.Exit(1)
    base = Version.from_tag(prev_tag) if prev_tag else current
    suggested = base.bump(bump, promote_stable=promote_stable) if prev_tag else current
    print(f"Current pyproject.toml version : {current}")
    print(f"Previous reachable tag         : {prev_tag or '(none — initial release)'}")
    print(f"Commits analyzed               : {len(messages)} ({rev_range})")
    print(f"Implied SemVer bump            : {bump.label()}")
    print(f"Suggested next version         : {suggested}")


@_APP.command(name="check-mr", help="Enforce Conventional Commits and SemVer bump on MRs.")
def _cmd_check_mr(
    *,
    base_ref: Annotated[
        str, typer.Option("--base-ref", help="Target branch ref (e.g. origin/main).")
    ],
) -> None:
    try:
        ver, bump = check_mr(base_ref=base_ref)
    except (TypeError, ValueError, RuntimeError) as exc:
        print(f"MR SemVer check failed: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    print(f"OK: MR version {ver} passes SemVer & Conventional Commits (bump: {bump.label()}).")


@_APP.command(name="verify", help="Verify tag/pyproject/__init__/SemVer/signature parity.")
def _cmd_verify(
    *,
    tag: Annotated[
        str | None, typer.Option("--tag", help="Target tag (default: v<pyproject.toml>).")
    ] = None,
    check_signature: Annotated[
        bool, typer.Option("--check-signature", help="Verify SSH signature.")
    ] = False,
    check_unique: Annotated[
        bool, typer.Option("--check-unique", help="Fail if tag exists.")
    ] = False,
    check_pypi: Annotated[
        bool, typer.Option("--check-pypi", help="Fail if version is on PyPI.")
    ] = False,
    skip_commits: Annotated[
        bool, typer.Option("--skip-commits", help="Skip commit SemVer check.")
    ] = False,
    write_notes: Annotated[
        Path | None, typer.Option("--write-notes", help="Write generated notes to path.")
    ] = None,
    write_dotenv: Annotated[
        Path | None, typer.Option("--write-dotenv", help="Write RELEASE_* dotenv file.")
    ] = None,
    write_verify_suite: Annotated[
        Path | None, typer.Option("--write-verify-suite", help="Write child CI YAML path.")
    ] = None,
) -> None:
    resolved_tag = tag or f"v{read_project_version()}"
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
        raise typer.Exit(1) from exc
    print(f"OK: release v{ver} matches pyproject.toml, __init__.py, and SemVer rules.")


@_APP.command(name="notes", help="Render release notes from Conventional Commits.")
def _cmd_notes(
    *,
    since: Annotated[
        str | None, typer.Option("--since", help="Base tag (default: latest reachable v*).")
    ] = None,
    version: Annotated[
        str | None, typer.Option("--version", help="Target version (default: pyproject.toml).")
    ] = None,
) -> None:
    ver = Version.parse(version) if version else read_project_version()
    prev_tag = since or find_previous_tag(exclude_tag=f"v{ver}")
    rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    try:
        messages = read_commit_messages(rev_range)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    print(generate_release_notes(ver, messages, prev_tag=prev_tag))


@_APP.command(name="bump", help="Bump pyproject.toml and python/pgdorm/__init__.py versions.")
def _cmd_bump(
    version: Annotated[str, typer.Argument(help="Target version (e.g. 0.2.0, 1.0.0) or 'auto'.")],
    *,
    promote_stable: Annotated[
        bool, typer.Option("--promote-stable", help="Promote 0.x breaking -> 1.0.")
    ] = False,
) -> None:
    current = read_project_version()
    if version == "auto":
        prev_tag = find_previous_tag()
        rev_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
        bump, invalid = compute_required_bump(read_commit_messages(rev_range))
        if invalid:
            for err in invalid:
                print(f"ERROR: {err}", file=sys.stderr)
            raise typer.Exit(1)
        if bump is BumpLevel.NONE:
            print("No feat/fix/perf/breaking commits found; nothing to bump.")
            return
        target = current.bump(bump, promote_stable=promote_stable)
    else:
        target = Version.parse(version)

    bump_version_files(target)
    print(f"Bumped pyproject.toml & python/pgdorm/__init__.py: {current} -> {target}")
    print("Next steps:")
    print("  1. Sync lockfile:  uv lock")
    print(f"  2. Commit release: jj commit -m 'chore(release): prepare v{target}'")
    print("  3. Preview notes:  uv run --no-sync python tools/release.py notes")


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
def _cmd_pre_push() -> None:
    # Git passes lines of: <local_ref> <local_sha> <remote_ref> <remote_sha>
    zero_sha = "0" * 40
    lines = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    if not lines:
        rc = _run_check_commits(rev_range=None)
        if rc != 0:
            raise typer.Exit(rc)
        return

    for line in lines:
        parts = line.split()
        if len(parts) != 4:
            continue
        local_ref, local_sha, _remote_ref, remote_sha = parts
        rc = _verify_pushed_ref(local_ref, local_sha, remote_sha, zero_sha=zero_sha)
        if rc != 0:
            raise typer.Exit(rc)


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
    raise SystemExit(main())
