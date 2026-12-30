"""Runtime CPython audit-hook guard enforcing CI-container subprocess hermeticity."""

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "check_subprocess_event",
    "install_hermetic_subprocess_guard",
    "resolve_test_relpath",
    "set_active_test_relpath",
]

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_INTEGRATION_PREFIXES: tuple[str, ...] = ("tests/integration/", "tests/docs/")
_NATIVE_PG_BINARIES: frozenset[str] = frozenset({"cp", "initdb", "pg_ctl", "postgres", "psql"})
_NATIVE_PG_MODULE_SUFFIX = "pgdorm/testing/_native_pg.py"
_DOCKER_CRED_PREFIX = "docker-credential-"
_DOCKER_SDK_MARKERS: tuple[str, ...] = ("/docker/credentials/", "/docker/auth.py")


@dataclass(kw_only=True, slots=True)
class _GuardState:
    active_test_relpath: str | None = None
    hook_installed: bool = False


_state = _GuardState()


def resolve_test_relpath(path: Path, nodeid: str) -> str:
    """Return a repo-relative POSIX path for a pytest item."""
    try:
        return path.resolve().relative_to(_REPO_ROOT).as_posix()
    except ValueError:
        return nodeid.split("::", 1)[0]


def set_active_test_relpath(relpath: str | None) -> None:
    """Enable or disable the hermetic subprocess audit hook for the current test."""
    _state.active_test_relpath = relpath


def _extract_raw_command(executable: object, argv: object) -> str | None:
    candidate = argv[0] if isinstance(argv, (list, tuple)) and argv else executable
    if isinstance(candidate, str):
        return candidate or None
    if isinstance(candidate, (bytes, bytearray, memoryview)):
        return os.fsdecode(bytes(candidate)) or None
    if isinstance(candidate, os.PathLike):
        return os.fsdecode(candidate) or None
    return None


def _resolve_command_path(raw: str) -> Path | None:
    if "/" in raw:
        return Path(raw)
    found = shutil.which(raw)
    return Path(found) if found is not None else None


def _called_from_native_pg_provider() -> bool:
    """Return True when the active stack spawns a PG binary from `pgdorm.testing._native_pg`."""
    frame = sys._getframe(1)
    while frame is not None:
        filename = Path(frame.f_code.co_filename).as_posix()
        if filename.endswith(_NATIVE_PG_MODULE_SUFFIX):
            return True
        frame = frame.f_back
    return False


def _called_from_docker_sdk() -> bool:
    """Return True when the active stack spawns a Docker credential helper from `docker-py`."""
    frame = sys._getframe(1)
    while frame is not None:
        filename = Path(frame.f_code.co_filename).as_posix()
        if any(marker in filename for marker in _DOCKER_SDK_MARKERS):
            return True
        frame = frame.f_back
    return False


def _is_permitted_binary(resolved: Path, relpath: str) -> bool:
    resolved_abs = resolved.resolve()
    sys_exec = Path(sys.executable)
    if (
        resolved_abs == sys_exec.resolve()
        or resolved_abs.is_relative_to(Path(sys.prefix).resolve())
        or resolved.parent.resolve() == sys_exec.parent.resolve()
    ):
        return True
    if any(p.name.startswith(("pytest-of-", "tmp")) for p in resolved_abs.parents):
        return True
    if resolved.name in _NATIVE_PG_BINARIES and _called_from_native_pg_provider():
        return True
    if relpath.startswith(_INTEGRATION_PREFIXES):
        return (
            resolved.name == "openssl"
            or (resolved.name == "psql" and not os.environ.get("PGDORM_TEST_CONTAINER_ID"))
            or (resolved.name.startswith(_DOCKER_CRED_PREFIX) and _called_from_docker_sdk())
        )
    return False


def check_subprocess_event(executable: object, argv: object, relpath: str) -> None:
    """Raise `RuntimeError` if a `subprocess.Popen` spawns a host binary absent in CI."""
    raw = _extract_raw_command(executable, argv)
    if raw is None:
        return
    resolved = _resolve_command_path(raw)
    if resolved is None or _is_permitted_binary(resolved, relpath):
        return
    raise RuntimeError(
        f"CI container hermeticity violation in {relpath}: spawned host binary "
        f"{raw!r} ({resolved}), absent from minimal CI container. "
        "Use sys.executable or an injected runner."
    )


def _audit_hook(event: str, args: tuple[object, ...]) -> None:
    relpath = _state.active_test_relpath
    if event != "subprocess.Popen" or relpath is None:
        return
    executable = args[0] if args else None
    argv = args[1] if len(args) > 1 else None
    check_subprocess_event(executable, argv, relpath)


def install_hermetic_subprocess_guard() -> None:
    """Register the subprocess hermeticity audit hook once per Python process."""
    if _state.hook_installed:
        return
    sys.addaudithook(_audit_hook)
    _state.hook_installed = True
