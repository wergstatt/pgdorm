"""Version model, git/tag/PyPI verification, and wheel-build helpers for `tools/release.py`."""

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

from packaging.version import InvalidVersion
from packaging.version import Version as PackagingVersion

from _compat import frozendict
from release_notes import BumpLevel, compute_required_bump, generate_release_notes
from subproc import run_git, run_uv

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
    return run_git(args, cwd=root)


def _run_uv(args: Sequence[str], root: Path) -> subprocess.CompletedProcess[str]:
    return run_uv(args, cwd=root)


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
