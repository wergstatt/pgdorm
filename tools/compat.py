"""Backwards-compatibility tripwires against the latest release tag (enforced from v1.0.0).

`api`           griffe diff of the public Python API (informational pre-1.0; strict from v1.0.0).
`old-examples`  runs the released tag's executable examples against HEAD from v1.0.0+.

Before v1.0.0, UX-improving breaking changes are welcome without `tests/compat/accepted_breaks.toml`
waivers (SemVer still bumps minor via `BREAKING CHANGE:` footers). From v1.0.0+, deliberate breaks
require a major bump or an explicit waiver in `tests/compat/accepted_breaks.toml`.
"""

import io
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer

from _compat import frozendict
from release import Version, read_project_version
from subproc import run_git

REPO_ROOT = Path(__file__).resolve().parent.parent
ACCEPTED = REPO_ROOT / "tests" / "compat" / "accepted_breaks.toml"
_LOC_PREFIX_RE = re.compile(r"^\d{3}_")


def normalize_example_name(name: str) -> str:
    """Strip legacy `<NNN>_` LOC prefixes so compat matching works across renames."""
    return _LOC_PREFIX_RE.sub("", name)


def latest_tag() -> str | None:
    res = run_git(
        ["describe", "--tags", "--abbrev=0", "--match", "v*"],
        cwd=REPO_ROOT,
        check=False,
    )
    if res.returncode != 0:
        return None
    return res.stdout.strip() or None


def workspace_version() -> Version:
    return read_project_version(REPO_ROOT)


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


def should_enforce_compat(current: Version) -> bool:
    """Enforce backwards-compatibility gates starting at v1.0.0; pre-1.0 invites UX breaks."""
    return current.major >= 1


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
    raw_breaks = api_breaks(tag)
    if not should_enforce_compat(current):
        if raw_breaks:
            print(
                f"compat api: pre-1.0 ({current}) — {len(raw_breaks)} breaking change(s) "
                f"since {tag} (informational; enforced from v1.0.0):"
            )
            print("\n".join(f"  {b}" for b in raw_breaks))
        else:
            print(f"compat api: no breaking public-API changes since {tag}")
        return 0
    accepted = accepted_breaks().api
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
    current = workspace_version()
    if not should_enforce_compat(current):
        print(
            f"compat old-examples: pre-1.0 ({current}) — skipping {tag} example compatibility "
            "gate (enforced from v1.0.0)."
        )
        return 0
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


_APP = typer.Typer(
    name="tools/compat.py",
    help=__doc__,
    pretty_exceptions_show_locals=False,
    add_completion=False,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)


@_APP.command(name="api", help="Run griffe public-API diff against a release tag.")
def _cli_api(
    *,
    tag: Annotated[
        str | None, typer.Option("--tag", help="Release tag (default: latest v* tag).")
    ] = None,
) -> None:
    target = tag or latest_tag()
    if target is None:
        print("compat api: no reachable v* release tag on current branch; skipping.")
        return
    rc = cmd_api(target)
    if rc != 0:
        raise typer.Exit(rc)


@_APP.command(
    name="old-examples",
    help="Run a release tag's executable examples against HEAD.",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
)
def _cli_old_examples(
    ctx: typer.Context,
    *,
    tag: Annotated[
        str | None, typer.Option("--tag", help="Release tag (default: latest v* tag).")
    ] = None,
) -> None:
    target = tag or latest_tag()
    if target is None:
        print("compat old-examples: no reachable v* release tag on current branch; skipping.")
        return
    rc = cmd_old_examples(target, list(ctx.args))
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
    sys.exit(main())
