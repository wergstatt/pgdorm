import json
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter
from packaging.version import InvalidVersion
from packaging.version import Version as PackagingVersion

from ci_dedup import write_verify_suite_file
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
    "BumpLevel",
    "ParsedCommit",
    "Version",
    "build_macos_wheel",
    "bump_version_files",
    "check_mr",
    "compute_required_bump",
    "generate_release_notes",
    "parse_conventional_commit",
    "verify_release",
]

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:(?P<pre_kind>a|b|rc)(?P<pre_num>0|[1-9]\d*)|"
    r"-(?P<cargo_pre>alpha|beta|rc)\.(?P<cargo_num>0|[1-9]\d*))?$"
)

_PEP_TO_CARGO_PRE: frozendict[str, str] = frozendict({"a": "alpha", "b": "beta", "rc": "rc"})


@dataclass(frozen=True, kw_only=True, slots=True)
class Version:
    major: int
    minor: int
    patch: int
    pre_kind: str | None = None
    pre_num: int | None = None

    @classmethod
    def parse(cls, raw: str) -> Version:
        text = raw.strip()
        if SEMVER_RE.match(text) is None:
            raise ValueError(
                f"Invalid PEP 440 / SemVer version '{raw}'. "
                "Expected MAJOR.MINOR.PATCH with optional aN/bN/rcN (e.g. 0.1.0, 1.2.3rc1)."
            )
        try:
            parsed = PackagingVersion(text)
        except InvalidVersion as exc:
            raise ValueError(f"Invalid PEP 440 / SemVer version '{raw}'.") from exc
        pre_kind, pre_num = parsed.pre if parsed.pre is not None else (None, None)
        return cls(
            major=parsed.major,
            minor=parsed.minor,
            patch=parsed.micro,
            pre_kind=pre_kind,
            pre_num=pre_num,
        )

    @classmethod
    def from_tag(cls, tag: str) -> Version:
        if not tag.startswith("v"):
            raise ValueError(f"Release tag '{tag}' must start with 'v' (e.g. v0.1.0).")
        return cls.parse(tag[1:])

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre_kind is not None and self.pre_num is not None:
            return f"{base}{self.pre_kind}{self.pre_num}"
        return base

    def cargo_str(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre_kind is not None and self.pre_num is not None:
            return f"{base}-{_PEP_TO_CARGO_PRE[self.pre_kind]}.{self.pre_num}"
        return base

    def release_base(self) -> Version:
        return Version(major=self.major, minor=self.minor, patch=self.patch)

    def _as_pep440(self) -> PackagingVersion:
        return PackagingVersion(str(self))

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._as_pep440() < other._as_pep440()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        return self._as_pep440() <= other._as_pep440()

    def bump(self, level: BumpLevel, *, promote_stable: bool = False) -> Version:
        if level is BumpLevel.NONE:
            return self
        if self.major == 0:
            if level is BumpLevel.MAJOR and promote_stable:
                return Version(major=1, minor=0, patch=0)
            if level in (BumpLevel.MAJOR, BumpLevel.MINOR):
                return Version(major=0, minor=self.minor + 1, patch=0)
            return Version(major=0, minor=self.minor, patch=self.patch + 1)
        if level is BumpLevel.MAJOR:
            return Version(major=self.major + 1, minor=0, patch=0)
        if level is BumpLevel.MINOR:
            return Version(major=self.major, minor=self.minor + 1, patch=0)
        return Version(major=self.major, minor=self.minor, patch=self.patch + 1)


def read_cargo_version(root: Path = REPO_ROOT) -> Version:
    data = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    raw = data["workspace"]["package"]["version"]
    if not isinstance(raw, str):
        raise TypeError("Cargo.toml [workspace.package].version must be a string.")
    return Version.parse(raw)


def read_cargo_lock_version(root: Path = REPO_ROOT, package_name: str = "pgdorm-py") -> Version:
    data = tomllib.loads((root / "Cargo.lock").read_text(encoding="utf-8"))
    packages = data.get("package", [])
    for pkg in packages:
        if isinstance(pkg, dict) and pkg.get("name") == package_name:
            raw = pkg.get("version")
            if isinstance(raw, str):
                return Version.parse(raw)
    raise ValueError(f"Package '{package_name}' not found in Cargo.lock.")


def _run_git(args: Sequence[str], *, root: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=False)


def _run_uv(args: Sequence[str], root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["uv", *args], cwd=root, text=True, capture_output=True, check=False)


def build_macos_wheel(
    *,
    out_dir: Path = REPO_ROOT / "dist",
    python: str = "python3.15",
    root: Path = REPO_ROOT,
    platform_name: str | None = None,
    runner: Callable[[Sequence[str], Path], subprocess.CompletedProcess[str]] | None = None,
) -> list[Path]:
    """Build a stripped Apple Silicon (`aarch64-apple-darwin`) release wheel and check via twine."""
    active_platform = platform_name if platform_name is not None else sys.platform
    if active_platform != "darwin":
        raise RuntimeError(
            f"build-macos-wheel requires macOS (darwin), got platform {active_platform!r}."
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    exec_uv = runner or _run_uv
    build_args = [
        "run",
        "--no-sync",
        "maturin",
        "build",
        "--locked",
        "--release",
        "--strip",
        "--target",
        "aarch64-apple-darwin",
        "-i",
        python,
        "--out",
        str(out_dir),
    ]
    res = exec_uv(build_args, root)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"maturin build failed (exit {res.returncode}): {detail}")
    wheels = sorted(out_dir.glob("pgdorm-*macosx*arm64*.whl"))
    if not wheels:
        raise RuntimeError(f"No macOS arm64 wheel found in {out_dir} after maturin build.")
    twine_args = ["tool", "run", "twine", "check", *(str(w) for w in wheels)]
    twine_res = exec_uv(twine_args, root)
    if twine_res.returncode != 0:
        detail = (twine_res.stderr or twine_res.stdout).strip()
        raise RuntimeError(f"twine check failed (exit {twine_res.returncode}): {detail}")
    return wheels


def _parse_version_tags(stdout: str, *, exclude_tag: str | None = None) -> list[str]:
    parsed: list[tuple[Version, str]] = []
    for line in stdout.splitlines():
        tag = line.strip()
        if not tag or tag == exclude_tag:
            continue
        try:
            parsed.append((Version.from_tag(tag), tag))
        except ValueError:
            continue
    parsed.sort(key=lambda item: item[0], reverse=True)
    return [tag for _, tag in parsed]


def find_previous_tag(
    *, exclude_tag: str | None = None, ref: str = "HEAD", root: Path = REPO_ROOT
) -> str | None:
    res = _run_git(["tag", "--merged", ref, "--list", "v*"], root=root)
    if res.returncode != 0:
        return None
    tags = _parse_version_tags(res.stdout, exclude_tag=exclude_tag)
    return tags[0] if tags else None


def read_commit_messages(rev_range: str, *, root: Path = REPO_ROOT) -> list[str]:
    res = _run_git(["log", "--format=%B%x1e", rev_range], root=root)
    if res.returncode != 0:
        raise RuntimeError(f"git log failed for range {rev_range!r}: {res.stderr.strip()}")
    return [chunk.strip() for chunk in res.stdout.split("\x1e") if chunk.strip()]


def has_active_allowed_signers(root: Path = REPO_ROOT) -> bool:
    path = root / ".gitlab" / "allowed_signers"
    if not path.is_file():
        return False
    return any(
        (s := line.strip()) and not s.startswith("#")
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def verify_tag_signature(tag: str, *, root: Path = REPO_ROOT) -> None:
    if not has_active_allowed_signers(root):
        print(f"Note: .gitlab/allowed_signers has no active keys; skipping signature for {tag}.")
        return
    allowed = root / ".gitlab" / "allowed_signers"
    res = _run_git(["-c", f"gpg.ssh.allowedSignersFile={allowed}", "tag", "-v", tag], root=root)
    if res.returncode != 0:
        raise ValueError(f"SSH tag signature verification failed for {tag}:\n{res.stderr.strip()}")
    print(f"Verified SSH signature on tag {tag} against {allowed.relative_to(root)}.")


def list_release_tags(*, root: Path = REPO_ROOT) -> list[str]:
    res = _run_git(["tag", "--list", "v*"], root=root)
    return _parse_version_tags(res.stdout) if res.returncode == 0 else []


def tag_exists(tag: str, *, root: Path = REPO_ROOT) -> bool:
    res = _run_git(["rev-parse", "-q", "--verify", f"refs/tags/{tag}"], root=root)
    return res.returncode == 0


def read_cargo_version_at_ref(ref: str, *, root: Path = REPO_ROOT) -> Version:
    res = _run_git(["show", f"{ref}:Cargo.toml"], root=root)
    if res.returncode != 0:
        raise RuntimeError(f"git show {ref}:Cargo.toml failed: {res.stderr.strip()}")
    data = tomllib.loads(res.stdout)
    raw = data["workspace"]["package"]["version"]
    if not isinstance(raw, str):
        raise TypeError(f"{ref}:Cargo.toml [workspace.package].version must be a string.")
    return Version.parse(raw)


def check_pypi_version_free(version: Version, *, package: str = "pgdorm") -> None:
    url = f"https://pypi.org/pypi/{package}/json"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        raise ValueError(f"PyPI lookup failed for {package} (HTTP {exc.code}).") from exc
    except urllib.error.URLError as exc:
        raise ValueError(f"PyPI lookup failed for {package}: {exc.reason}") from exc

    releases = payload.get("releases", {})
    if isinstance(releases, dict) and str(version) in releases:
        raise ValueError(
            f"Version {version} is already published on PyPI ({url}); "
            "increment Cargo.toml before releasing again."
        )


def _min_release_base(prev: Version, level: BumpLevel) -> Version:
    if prev.pre_kind is None:
        return prev.bump(level)
    if level in (BumpLevel.NONE, BumpLevel.PATCH):
        return prev.release_base()
    if (level is BumpLevel.MINOR or prev.major == 0) and prev.patch == 0:
        return prev.release_base()
    if level is BumpLevel.MAJOR and prev.minor == 0 and prev.patch == 0:
        return prev.release_base()
    return prev.bump(level)


def _check_semver_bump(ver: Version, prev: Version, level: BumpLevel, *, context: str) -> None:
    min_base = _min_release_base(prev, level)
    if ver <= prev:
        raise ValueError(
            f"SemVer violation ({context}): version {ver} must exceed {prev} "
            f"(minimum base: {min_base})."
        )
    if ver.release_base() < min_base:
        raise ValueError(
            f"Insufficient SemVer bump ({context}): commits require at least a {level.label()} "
            f"bump from {prev} (base >= {min_base}), got {ver}."
        )


def _check_cargo_lock_packages(mr_ver: Version, *, root: Path) -> None:
    lock_ver = read_cargo_lock_version(root, package_name="pgdorm-py")
    if lock_ver != mr_ver:
        raise ValueError(
            f"Version mismatch: Cargo.toml is '{mr_ver}', "
            f"but Cargo.lock pgdorm-py is '{lock_ver}'. "
            "Run `cargo check --workspace` to sync Cargo.lock."
        )


def check_mr(*, base_ref: str, root: Path = REPO_ROOT) -> tuple[Version, BumpLevel]:
    mr_ver = read_cargo_version(root)
    _check_cargo_lock_packages(mr_ver, root=root)

    messages = read_commit_messages(f"{base_ref}..HEAD", root=root)
    req_bump, invalid = compute_required_bump(messages)
    if invalid:
        joined = "\n  - ".join(invalid)
        raise ValueError(f"Non-conventional commits in {base_ref}..HEAD:\n  - {joined}")

    existing_tags = list_release_tags(root=root)
    if f"v{mr_ver}" in existing_tags:
        raise ValueError(
            f"Version {mr_ver} is already released as tag v{mr_ver}; "
            "increment Cargo.toml [workspace.package].version in this MR."
        )

    if existing_tags:
        base_ver = read_cargo_version_at_ref(base_ref, root=root)
        min_bump = req_bump if req_bump is not BumpLevel.NONE else BumpLevel.PATCH
        _check_semver_bump(mr_ver, base_ver, min_bump, context=f"target {base_ref}")

    return mr_ver, req_bump


def _load_release_messages(*, prev_tag: str | None, require_git: bool, root: Path) -> list[str]:
    rev_range = f"{prev_tag}..HEAD" if prev_tag is not None else "HEAD"
    try:
        return read_commit_messages(rev_range, root=root)
    except RuntimeError:
        if require_git:
            raise
        return []


def _validate_release_commits(tag_version: Version, prev_tag: str, messages: Sequence[str]) -> None:
    prev_ver = Version.from_tag(prev_tag)
    req_bump, invalid = compute_required_bump(messages)
    if invalid:
        joined = "\n  - ".join(invalid)
        raise ValueError(f"Non-conventional commits since {prev_tag}:\n  - {joined}")
    if req_bump is not BumpLevel.NONE:
        _check_semver_bump(tag_version, prev_ver, req_bump, context=f"since {prev_tag}")


def _write_verify_artifacts(
    tag_version: Version,
    tag: str,
    messages: Sequence[str],
    *,
    prev_tag: str | None,
    write_notes: Path | None,
    write_dotenv: Path | None,
) -> None:
    if write_notes is not None:
        notes = generate_release_notes(tag_version, messages, prev_tag=prev_tag)
        write_notes.write_text(notes + "\n", encoding="utf-8")
    if write_dotenv is not None:
        write_dotenv.write_text(f"RELEASE_VERSION={tag_version}\nRELEASE_TAG={tag}\n", "utf-8")


def verify_release(
    *,
    tag: str,
    check_signature: bool = False,
    check_commits: bool = True,
    check_unique: bool = False,
    check_pypi: bool = False,
    write_notes: Path | None = None,
    write_dotenv: Path | None = None,
    root: Path = REPO_ROOT,
) -> Version:
    tag_version = Version.from_tag(tag)
    cargo_version = read_cargo_version(root)
    lock_version = read_cargo_lock_version(root)

    if cargo_version != tag_version:
        raise ValueError(
            f"Version mismatch: tag is '{tag}' ({tag_version}), "
            f"but Cargo.toml [workspace.package].version is '{cargo_version}'."
        )
    if lock_version != tag_version:
        raise ValueError(
            f"Version mismatch: Cargo.lock pgdorm-py is '{lock_version}', "
            f"expected '{cargo_version}'. Run `cargo check --workspace` to sync Cargo.lock."
        )
    if check_unique and tag_exists(tag, root=root):
        raise ValueError(
            f"Duplicate release blocked: Git tag '{tag}' already exists. "
            "Merge an MR that increments Cargo.toml before running a new release."
        )
    if check_pypi:
        check_pypi_version_free(tag_version, package="pgdorm")

    prev_tag = find_previous_tag(exclude_tag=tag, root=root)
    need_commit_check = check_commits and prev_tag is not None
    messages = (
        _load_release_messages(prev_tag=prev_tag, require_git=need_commit_check, root=root)
        if need_commit_check or write_notes is not None
        else []
    )
    if need_commit_check:
        assert prev_tag is not None
        _validate_release_commits(tag_version, prev_tag, messages)
    if check_signature:
        verify_tag_signature(tag, root=root)
    _write_verify_artifacts(
        tag_version,
        tag,
        messages,
        prev_tag=prev_tag,
        write_notes=write_notes,
        write_dotenv=write_dotenv,
    )
    return tag_version


def bump_version_files(target: Version, *, root: Path = REPO_ROOT) -> None:
    current = read_cargo_version(root)
    if target <= current:
        raise ValueError(f"Target version {target} must be greater than current version {current}.")

    cargo_path = root / "Cargo.toml"
    cargo_text = cargo_path.read_text(encoding="utf-8")
    updated_cargo, count = re.subn(
        r'(?m)^(\[workspace\.package\][^\[]*?^version\s*=\s*")[^"]+(")',
        rf"\g<1>{target.cargo_str()}\g<2>",
        cargo_text,
        count=1,
        flags=re.DOTALL,
    )
    if count != 1:
        raise ValueError("Could not update [workspace.package].version in Cargo.toml.")
    cargo_path.write_text(updated_cargo, encoding="utf-8")


_APP = App(
    name="release.py",
    help="SemVer & Conventional Commits verifier and release bumper for pgdorm.",
)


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
