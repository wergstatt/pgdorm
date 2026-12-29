"""Version model and git/tag/PyPI verification helpers for `tools/release.py`."""

import json
import re
import subprocess
import tomllib
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from packaging.version import InvalidVersion
from packaging.version import Version as PackagingVersion

from release_notes import BumpLevel, compute_required_bump, generate_release_notes
from subproc import run_git

REPO_ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:(?P<pre_kind>a|b|rc)(?P<pre_num>0|[1-9]\d*))?$"
)

_INIT_REL = Path("python") / "pgdorm" / "__init__.py"
_INIT_VERSION_RE = re.compile(
    r'(?m)^(__version__(?:\s*:\s*str)?\s*=\s*["\'])([^"\']+)(["\'])[ \t]*$'
)
_OPTIONS_REL = Path("python") / "pgdorm" / "runtime" / "_primitives" / "_options.py"
_ENGINE_VERSION_RE = re.compile(
    r'(?m)^(_ENGINE_VERSION(?:\s*:\s*str)?\s*=\s*["\'])([^"\']+)(["\'])[ \t]*$'
)

_RELEASE_BRANCH_RE = re.compile(r"refs/remotes/origin/(main|release/\d+\.\d+)$")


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


def read_project_version(root: Path = REPO_ROOT) -> Version:
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    raw = data["project"]["version"]
    if not isinstance(raw, str):
        raise TypeError("pyproject.toml [project].version must be a string.")
    return Version.parse(raw)


def read_init_version(root: Path = REPO_ROOT) -> Version:
    init_path = root / _INIT_REL
    match = _INIT_VERSION_RE.search(init_path.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"Could not find __version__ assignment in {_INIT_REL}.")
    return Version.parse(match.group(2))


def read_engine_version(root: Path = REPO_ROOT) -> Version:
    opts_path = root / _OPTIONS_REL
    match = _ENGINE_VERSION_RE.search(opts_path.read_text(encoding="utf-8"))
    if match is None:
        raise ValueError(f"Could not find _ENGINE_VERSION assignment in {_OPTIONS_REL}.")
    return Version.parse(match.group(2))


def _run_git(args: Sequence[str], *, root: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    return run_git(args, cwd=root)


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


def check_tag_on_release_branch(tag: str, *, root: Path = REPO_ROOT) -> None:
    """Require that `tag` points to a commit on `origin/main` or `origin/release/X.Y`."""
    res = _run_git(
        ["for-each-ref", f"--contains={tag}", "--format=%(refname)", "refs/remotes/origin/"],
        root=root,
    )
    if res.returncode != 0 or not any(map(_RELEASE_BRANCH_RE.match, res.stdout.splitlines())):
        raise ValueError(
            f"Tag '{tag}' is not on main or a release/X.Y branch; merge the release commit first."
        )


def read_project_version_at_ref(ref: str, *, root: Path = REPO_ROOT) -> Version:
    res = _run_git(["show", f"{ref}:pyproject.toml"], root=root)
    if res.returncode != 0:
        raise RuntimeError(f"git show {ref}:pyproject.toml failed: {res.stderr.strip()}")
    data = tomllib.loads(res.stdout)
    project = data.get("project", {})
    raw = project.get("version") if isinstance(project, dict) else None
    if raw is None:
        tag_res = _run_git(["describe", "--tags", "--abbrev=0", "--match", "v*", ref], root=root)
        if tag_res.returncode == 0 and (tag := tag_res.stdout.strip()):
            return Version.parse(tag.lstrip("v"))
        raise KeyError(f"{ref}:pyproject.toml is missing [project].version")
    if not isinstance(raw, str):
        raise TypeError(f"{ref}:pyproject.toml [project].version must be a string.")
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
            "increment pyproject.toml before releasing again."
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


def _check_version_parity(project_ver: Version, *, root: Path) -> None:
    init_ver = read_init_version(root)
    if init_ver != project_ver:
        raise ValueError(
            f"Version mismatch: pyproject.toml is '{project_ver}', "
            f"but {_INIT_REL} __version__ is '{init_ver}'. "
            "Run `uv run --no-sync python tools/release.py bump <ver>` to keep them in sync."
        )
    if (root / _OPTIONS_REL).is_file():
        engine_ver = read_engine_version(root)
        if engine_ver != project_ver:
            raise ValueError(
                f"Version mismatch: pyproject.toml is '{project_ver}', "
                f"but {_OPTIONS_REL} _ENGINE_VERSION is '{engine_ver}'. "
                "Run `uv run --no-sync python tools/release.py bump <ver>` to keep them in sync."
            )


def check_mr(*, base_ref: str, root: Path = REPO_ROOT) -> tuple[Version, BumpLevel]:
    mr_ver = read_project_version(root)
    _check_version_parity(mr_ver, root=root)

    messages = read_commit_messages(f"{base_ref}..HEAD", root=root)
    req_bump, invalid = compute_required_bump(messages)
    if invalid:
        joined = "\n  - ".join(invalid)
        raise ValueError(f"Non-conventional commits in {base_ref}..HEAD:\n  - {joined}")

    existing_tags = list_release_tags(root=root)
    if f"v{mr_ver}" in existing_tags:
        raise ValueError(
            f"Version {mr_ver} is already released as tag v{mr_ver}; "
            "increment pyproject.toml [project].version in this MR."
        )

    if existing_tags:
        base_ver = read_project_version_at_ref(base_ref, root=root)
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
    root: Path,
) -> None:
    if write_notes is not None:
        notes = generate_release_notes(tag_version, messages, prev_tag=prev_tag)
        write_notes.write_text(notes + "\n", encoding="utf-8")
    if write_dotenv is not None:
        newer = any(Version.from_tag(t) > tag_version for t in list_release_tags(root=root))
        write_dotenv.write_text(
            f"RELEASE_VERSION={tag_version}\nRELEASE_TAG={tag}\n"
            f"RELEASE_IS_LATEST={'false' if newer else 'true'}\n",
            "utf-8",
        )


def verify_release(
    *,
    tag: str,
    check_signature: bool = False,
    check_commits: bool = True,
    check_branch: bool = False,
    check_pypi: bool = False,
    write_notes: Path | None = None,
    write_dotenv: Path | None = None,
    root: Path = REPO_ROOT,
) -> Version:
    tag_version = Version.from_tag(tag)
    project_version = read_project_version(root)

    if project_version != tag_version:
        raise ValueError(
            f"Version mismatch: tag is '{tag}' ({tag_version}), "
            f"but pyproject.toml [project].version is '{project_version}'."
        )
    _check_version_parity(project_version, root=root)
    if check_branch:
        check_tag_on_release_branch(tag, root=root)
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
        root=root,
    )
    return tag_version


def bump_version_files(target: Version, *, root: Path = REPO_ROOT) -> None:
    current = read_project_version(root)
    if target <= current:
        raise ValueError(f"Target version {target} must be greater than current version {current}.")

    pyproject_path = root / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    updated_pyproject, count = re.subn(
        r'(?m)^(\[project\][^\[]*?^version\s*=\s*")[^"]+(")',
        rf"\g<1>{target}\g<2>",
        pyproject_text,
        count=1,
        flags=re.DOTALL,
    )
    if count != 1:
        raise ValueError("Could not update [project].version in pyproject.toml.")
    pyproject_path.write_text(updated_pyproject, encoding="utf-8")

    init_path = root / _INIT_REL
    init_text = init_path.read_text(encoding="utf-8")
    updated_init, init_count = _INIT_VERSION_RE.subn(
        rf"\g<1>{target}\g<3>",
        init_text,
        count=1,
    )
    if init_count != 1:
        raise ValueError(f"Could not update __version__ in {_INIT_REL}.")
    init_path.write_text(updated_init, encoding="utf-8")

    opts_path = root / _OPTIONS_REL
    if opts_path.is_file():
        opts_text = opts_path.read_text(encoding="utf-8")
        updated_opts, opts_count = _ENGINE_VERSION_RE.subn(
            rf"\g<1>{target}\g<3>",
            opts_text,
            count=1,
        )
        if opts_count != 1:
            raise ValueError(f"Could not update _ENGINE_VERSION in {_OPTIONS_REL}.")
        opts_path.write_text(updated_opts, encoding="utf-8")

    starter_toml = root / "starter" / "pyproject.toml"
    if starter_toml.is_file():
        starter_text = starter_toml.read_text(encoding="utf-8")
        updated_starter, starter_count = re.subn(
            r'(?m)^(dependencies\s*=\s*\["pgdorm)(?:>=[^"]*)?("\])$',
            rf"\g<1>>={target}\g<2>",
            starter_text,
            count=1,
        )
        if starter_count != 1:
            raise ValueError("Could not update pgdorm version floor in starter/pyproject.toml.")
        starter_toml.write_text(updated_starter, encoding="utf-8")

    quickstart_doc = root / "docs" / "guide" / "migrations-quickstart.md"
    if quickstart_doc.is_file():
        qs_text = quickstart_doc.read_text(encoding="utf-8")
        updated_qs, qs_count = re.subn(
            r"(https://gitlab\.com/wergstatt/pgdorm/-/tree/)(?:main|v[^/]+)(/starter)",
            rf"\g<1>v{target}\g<2>",
            qs_text,
            count=1,
        )
        if qs_count != 1:
            raise ValueError(
                "Could not update tagged starter/ URL in docs/guide/migrations-quickstart.md."
            )
        quickstart_doc.write_text(updated_qs, encoding="utf-8")
