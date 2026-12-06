"""Backwards-compatibility tripwires against the latest release tag.

`api`           griffe diff of the public Python API; a break needs a minor bump (0.x) or major.
`old-examples`  runs the released tag's executable examples against HEAD: `# =>` output must hold.

Accepted behaviour changes go in `tests/compat/accepted_breaks.toml` with a reason, and must be
announced with a `BREAKING CHANGE:` footer in the commit that introduces them.
"""

import argparse
import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from release import Version

REPO_ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = REPO_ROOT / "tests" / "compat" / "accepted_breaks.toml"
_LOC_PREFIX_RE = re.compile(r"^\d{3}_")


def normalize_example_name(name: str) -> str:
    """Strip legacy `<NNN>_` LOC prefixes so compat matching works across renames."""
    return _LOC_PREFIX_RE.sub("", name)


def latest_tag() -> str:
    out = subprocess.run(
        ["git", "describe", "--tags", "--abbrev=0", "--match", "v*"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def workspace_version() -> Version:
    cargo = tomllib.loads((REPO_ROOT / "Cargo.toml").read_text(encoding="utf-8"))
    return Version.parse(str(cargo["workspace"]["package"]["version"]))


@dataclass(frozen=True, kw_only=True, slots=True)
class AcceptedBreaks:
    api: frozendict[str, str] = frozendict()
    examples: frozendict[str, str] = frozendict()


def accepted_breaks() -> AcceptedBreaks:
    if not ACCEPTED.is_file():
        return AcceptedBreaks()
    data = tomllib.loads(ACCEPTED.read_text(encoding="utf-8"))
    return AcceptedBreaks(
        api=frozendict({str(k): str(v) for k, v in data.get("api", {}).items()}),
        examples=frozendict({str(k): str(v) for k, v in data.get("examples", {}).items()}),
    )


def break_allowed(current: Version, released: Version) -> bool:
    """SemVer: 0.x breaks need a minor bump, >= 1.0 a major bump."""
    if current.major == 0 and released.major == 0:
        return current.minor > released.minor
    return current.major > released.major


def api_breaks(tag: str) -> list[str]:
    out = subprocess.run(
        ["griffe", "check", "pgdorm", "-s", "python", "-a", tag],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    return [ln for ln in (out.stdout + out.stderr).splitlines() if ": " in ln]


def unused_api_waivers(accepted: frozendict[str, str], raw_breaks: list[str]) -> list[str]:
    """Return `[api]` waiver keys that match no griffe break against the tag."""
    return sorted(key for key in accepted if not any(key in brk for brk in raw_breaks))


def unused_example_waivers(accepted: frozendict[str, str], exported_names: set[str]) -> list[str]:
    """Return `[examples]` waiver keys whose normalized slug matches no exported example."""
    exported_slugs = {normalize_example_name(name) for name in exported_names}
    return sorted(name for name in accepted if normalize_example_name(name) not in exported_slugs)


def cmd_api(tag: str) -> int:
    released = Version.parse(tag.removeprefix("v"))
    current = workspace_version()
    accepted = accepted_breaks().api
    raw_breaks = api_breaks(tag)
    if stale := unused_api_waivers(accepted, raw_breaks):
        print(
            f"compat api: {len(stale)} unused [api] waiver(s) in "
            f"tests/compat/accepted_breaks.toml against {tag}:"
        )
        print("\n".join(f"  {key}" for key in stale))
        return 1
    breaks = [b for b in raw_breaks if not any(key in b for key in accepted)]
    if not breaks:
        print(f"compat api: no breaking public-API changes since {tag}")
        return 0
    print(f"compat api: {len(breaks)} breaking change(s) since {tag}:")
    print("\n".join(f"  {b}" for b in breaks))
    if break_allowed(current, released):
        print(f"compat api: allowed by the {released} -> {current} bump (announce them)")
        return 0
    print(f"compat api: {current} must bump past {released} to break the API")
    return 1


def export_examples(tag: str, dest: Path) -> Path:
    archive = subprocess.run(
        ["git", "archive", "--format=tar", tag, "examples"],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
        tf.extractall(dest, filter="data")
    return dest / "examples"


def cmd_old_examples(tag: str, pytest_args: list[str]) -> int:
    with tempfile.TemporaryDirectory(prefix=f"pgdorm-compat-{tag}-") as tmp:
        examples = export_examples(tag, Path(tmp))
        accepted = accepted_breaks().examples
        exported_names = {p.name for p in examples.glob("*.py")}
        if stale := unused_example_waivers(accepted, exported_names):
            print(
                f"compat old-examples: {len(stale)} unused [examples] waiver(s) in "
                f"tests/compat/accepted_breaks.toml against {tag}:"
            )
            print("\n".join(f"  {name}" for name in stale))
            return 1
        waived_slugs = sorted({normalize_example_name(name) for name in accepted})
        env = {
            **os.environ,
            "PGDORM_COMPAT_EXAMPLES_DIR": str(examples),
            "PGDORM_COMPAT_WAIVED_EXAMPLES": ",".join(waived_slugs),
        }
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            "tests/docs/test_examples.py",
            "-p",
            "no:cacheprovider",
            *pytest_args,
        ]
        note = f" ({len(waived_slugs)} accepted break(s) strict-xfailed)" if waived_slugs else ""
        print(f"compat old-examples: running {tag} examples against HEAD{note}")
        return subprocess.run(cmd, cwd=REPO_ROOT, env=env, check=False).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tools/compat.py", description=__doc__)
    parser.add_argument("cmd", choices=("api", "old-examples"))
    parser.add_argument("--tag", default=None, help="release tag (default: latest v* tag)")
    args, rest = parser.parse_known_args(argv)
    tag = args.tag or latest_tag()
    if args.cmd == "api":
        return cmd_api(tag)
    return cmd_old_examples(tag, rest)


if __name__ == "__main__":
    sys.exit(main())
