"""UTC-monotonic migration versioning, slug formatting, MD5 UUID checksums, and discovery."""

import hashlib
import importlib.util
import json
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, is_dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Protocol, overload, runtime_checkable
from uuid import UUID

from pgdorm.migrate._catalog import HistoryDivergenceError, to_json_value
from pgdorm.migrate._plan._op_base import PlanOp


@runtime_checkable
class _HasToDict(Protocol):
    def to_dict(self) -> object: ...


@runtime_checkable
class _HasOpKind(Protocol):
    op_kind: str


@runtime_checkable
class _HasModule(Protocol):
    __module__: str


@runtime_checkable
class _HasQualname(Protocol):
    __qualname__: str


_VERSION_RE = re.compile(r"^(\d{8})_([a-z]{6})$")
_SLUG_SEP_RE = re.compile(r"[^a-z0-9]+")
_MS_PER_DAY = 86_400_000
_BASE26_WIDTH = 6
_MONOTONIC_LOCK = threading.Lock()
_LAST_VERSION_STATE: list[tuple[str, int]] = [("", -1)]


def _encode_ms(ms: int) -> str:
    chars: list[str] = []
    rem = ms
    for _ in range(_BASE26_WIDTH):
        chars.append(chr(ord("a") + (rem % 26)))
        rem //= 26
    return "".join(reversed(chars))


def _decode_ms(code: str) -> int:
    val = 0
    for ch in code:
        val = val * 26 + (ord(ch) - ord("a"))
    return val


def format_migration_version(dt: datetime) -> str:
    """Format a timezone-aware datetime as a 15-char `YYYYMMDD_xxxxxx` UTC migration version."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Migration version timestamp must be timezone-aware")
    utc_dt = dt.astimezone(UTC)
    ms = (
        utc_dt.hour * 3600 + utc_dt.minute * 60 + utc_dt.second
    ) * 1000 + utc_dt.microsecond // 1000
    return f"{utc_dt:%Y%m%d}_{_encode_ms(ms)}"


def new_migration_version(*, now: datetime | None = None) -> str:
    """Generate a strictly monotonic UTC migration version (`YYYYMMDD_xxxxxx`)."""
    if now is not None:
        return format_migration_version(now)
    with _MONOTONIC_LOCK:
        utc_dt = datetime.now(UTC)
        day = f"{utc_dt:%Y%m%d}"
        ms = (
            utc_dt.hour * 3600 + utc_dt.minute * 60 + utc_dt.second
        ) * 1000 + utc_dt.microsecond // 1000
        last_day, last_ms = _LAST_VERSION_STATE[0]
        if day < last_day or (day == last_day and ms <= last_ms):
            day = last_day
            ms = last_ms + 1
            if ms >= _MS_PER_DAY:
                next_day = datetime.strptime(day, "%Y%m%d").replace(tzinfo=UTC) + timedelta(days=1)
                day = f"{next_day:%Y%m%d}"
                ms = 0
        _LAST_VERSION_STATE[0] = (day, ms)
        return f"{day}_{_encode_ms(ms)}"


def parse_migration_version(version: str) -> datetime:
    """Parse a `YYYYMMDD_xxxxxx` UTC migration version back to a timezone-aware UTC datetime."""
    m = _VERSION_RE.match(version)
    if m is None:
        raise ValueError(f"Invalid UTC migration version: {version!r}")
    day_str, code = m.group(1), m.group(2)
    ms = _decode_ms(code)
    if ms >= _MS_PER_DAY:
        raise ValueError(f"Migration version millisecond offset out of range: {version!r}")
    year, month, day = int(day_str[:4]), int(day_str[4:6]), int(day_str[6:8])
    base = datetime(year, month, day, tzinfo=UTC)
    return base + timedelta(milliseconds=ms)


def next_migration_version_after(version: str, *, now: datetime | None = None) -> str:
    """Return a version strictly greater than `version` using `now` (or wall clock) when ahead."""
    after_dt = parse_migration_version(version)
    if now is not None:
        cand = format_migration_version(now)
        if cand > version:
            return cand
        return format_migration_version(after_dt + timedelta(milliseconds=1))
    live = format_migration_version(datetime.now(UTC))
    if live > version:
        return live
    return format_migration_version(after_dt + timedelta(milliseconds=1))


def format_migration_slug(version: str, title: str) -> str:
    """Build `<version>_<slug>` with <=40-char word-boundary slug truncation."""
    clean = _SLUG_SEP_RE.sub("_", title.strip().lower()).strip("_")
    if not clean:
        raise ValueError("Migration title must contain at least one letter or digit")
    if len(clean) > 40:
        if clean[40] == "_":
            clean = clean[:40]
        else:
            cut = clean.rfind("_", 0, 40)
            clean = clean[:cut] if cut > 0 else clean[:40]
    return f"{version}_{clean}"


def _callable_qualname(val: object) -> str:
    mod = val.__module__ if isinstance(val, _HasModule) else ""
    assert isinstance(val, _HasQualname)
    qual = val.__qualname__
    return f"{mod}.{qual}" if mod else qual


def _serialize_op_field(val: object) -> object:
    if isinstance(val, _HasToDict):
        return val.to_dict()
    if isinstance(val, Enum):
        return val.value
    if callable(val):
        return _callable_qualname(val)
    if isinstance(val, (tuple, list)):
        return [_serialize_op_field(x) for x in val]
    if is_dataclass(val) and not isinstance(val, type):
        return {k: _serialize_op_field(getattr(val, k)) for k in val.__dataclass_fields__}
    return to_json_value(val)


def op_to_dict(op: object) -> dict[str, object]:
    """Serialize any `MigrationOp` into a canonical JSON-compatible dictionary."""
    if isinstance(op, _HasToDict):
        raw = op.to_dict()
        if isinstance(raw, Mapping):
            return {str(k): v for k, v in raw.items()}
    out: dict[str, object] = {"op_kind": op.op_kind if isinstance(op, _HasOpKind) else ""}
    if is_dataclass(op) and not isinstance(op, type):
        for fname in op.__dataclass_fields__:
            out[fname] = _serialize_op_field(getattr(op, fname))
    return out


def compute_checksum(version: str, ops: Sequence[PlanOp]) -> UUID:
    """Compute a deterministic MD5 UUID checksum over `(version, ops)` (ignoring title)."""
    payload = {
        "version": version,
        "ops": [op_to_dict(op) for op in ops],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest())


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class Migration:
    """Versioned, tamper-sealed Python migration definition."""

    version: str
    title: str
    ops: tuple[PlanOp, ...] = ()
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None

    def __init__(
        self,
        *,
        version: str,
        title: str,
        ops: Sequence[PlanOp] = (),
        before_snapshot_hash: str | None = None,
        after_snapshot_hash: str | None = None,
    ) -> None:
        if not isinstance(version, str) or not version.strip():
            raise ValueError("Migration requires a non-empty `version`")
        format_migration_slug(version, title)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "title", title)
        object.__setattr__(self, "ops", tuple(ops))
        object.__setattr__(self, "before_snapshot_hash", before_snapshot_hash)
        object.__setattr__(self, "after_snapshot_hash", after_snapshot_hash)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    @property
    def checksum(self) -> UUID:
        return compute_checksum(self.version, self.ops)


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscoveredMigrationFile:
    """Single `Migration` object discovered inside a Python migration file."""

    path: Path
    var_name: str
    migration: Migration


def verify_migration_chain(migrations: Sequence[Migration]) -> None:
    """Verify migration versions are strictly increasing and snapshot hashes chain cleanly."""
    prev: Migration | None = None
    seen: set[str] = set()
    for mig in migrations:
        if mig.version in seen:
            raise HistoryDivergenceError(f"Duplicate migration version: {mig.version}")
        seen.add(mig.version)
        if prev is not None:
            if mig.version <= prev.version:
                raise HistoryDivergenceError(
                    f"Migration '{mig.version}' is out of order after '{prev.version}'"
                )
            if (
                prev.after_snapshot_hash is not None
                and mig.before_snapshot_hash is not None
                and prev.after_snapshot_hash != mig.before_snapshot_hash
            ):
                raise HistoryDivergenceError(
                    f"Migration snapshot chain broken between '{prev.version}' and '{mig.version}'"
                )
        prev = mig


def _load_migrations_from_file(path: Path) -> list[DiscoveredMigrationFile]:
    mod_name = f"_pgdorm_mig_{hashlib.sha256(str(path).encode()).hexdigest()[:12]}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        return []
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    seen_ids: set[int] = set()
    out: list[DiscoveredMigrationFile] = []
    for name, val in vars(mod).items():
        if isinstance(val, Migration) and id(val) not in seen_ids:
            seen_ids.add(id(val))
            out.append(DiscoveredMigrationFile(path=path, var_name=name, migration=val))
    return out


def _discover_from_package(pkg_name: str) -> list[DiscoveredMigrationFile]:
    import importlib  # noqa: PLC0415
    import pkgutil  # noqa: PLC0415

    mod = importlib.import_module(pkg_name)
    pkg_paths = getattr(mod, "__path__", None)
    if pkg_paths is None:
        raise ValueError(f"Module '{pkg_name}' is not a package")
    found: list[DiscoveredMigrationFile] = []
    seen_ids: set[int] = set()
    for mod_info in sorted(pkgutil.iter_modules(pkg_paths), key=lambda m: m.name):
        if mod_info.name.startswith("_"):
            continue
        sub = importlib.import_module(f"{pkg_name}.{mod_info.name}")
        sub_path = Path(sub.__file__ or mod_info.name)
        for name, val in vars(sub).items():
            if isinstance(val, Migration) and id(val) not in seen_ids:
                seen_ids.add(id(val))
                found.append(DiscoveredMigrationFile(path=sub_path, var_name=name, migration=val))
    return found


@overload
def discover_migration_files(directory: Path) -> tuple[DiscoveredMigrationFile, ...]: ...


@overload
def discover_migration_files(*, package: str) -> tuple[DiscoveredMigrationFile, ...]: ...


def discover_migration_files(
    directory: Path | None = None,
    *,
    package: str | None = None,
) -> tuple[DiscoveredMigrationFile, ...]:
    """Discover all `Migration` objects from a directory `Path` or Python `package=` name."""
    if (directory is None) == (package is None):
        raise ValueError("Specify exactly one of directory (Path) or package= (str)")
    if package is not None:
        found = _discover_from_package(package)
    else:
        assert directory is not None
        if not isinstance(directory, Path):
            raise TypeError(
                f"directory must be a pathlib.Path (or pass package=...), "
                f"got {type(directory).__name__}"
            )
        if not directory.is_dir():
            raise ValueError(f"Migrations directory does not exist: {directory}")
        found = []
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            found.extend(_load_migrations_from_file(path))
    found.sort(key=lambda item: (item.migration.version, item.path.name, item.var_name))
    return tuple(found)


@overload
def discover_migrations(directory: Path, *, verify_chain: bool = True) -> tuple[Migration, ...]: ...


@overload
def discover_migrations(*, package: str, verify_chain: bool = True) -> tuple[Migration, ...]: ...


def discover_migrations(
    directory: Path | None = None,
    *,
    package: str | None = None,
    verify_chain: bool = True,
) -> tuple[Migration, ...]:
    """Load and verify all `Migration` definitions from `directory` or `package=`."""
    if package is not None:
        if directory is not None:
            raise ValueError("Specify exactly one of directory (Path) or package= (str)")
        discovered = discover_migration_files(package=package)
    elif directory is not None:
        discovered = discover_migration_files(directory)
    else:
        raise ValueError("Specify exactly one of directory (Path) or package= (str)")
    migs = tuple(item.migration for item in discovered)
    if verify_chain:
        verify_migration_chain(migs)
    return migs
