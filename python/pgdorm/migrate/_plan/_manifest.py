import hashlib
import importlib
import importlib.util
import itertools
import pkgutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from pgdorm.migrate._catalog import (
    HazardLevel,
    HistoryDivergenceError,
    MigrationHazard,
    MigrationStep,
    SchemaSnapshot,
)
from pgdorm.migrate._plan._ops import (
    MigrationOp,
    compute_checksum,
)
from pgdorm.migrate._plan._render import render_migration_source
from pgdorm.migrate._plan._version import (
    format_migration_slug,
    validate_migration_title,
    validate_migration_versions,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: UUID
    target_snapshot: SchemaSnapshot | None = None
    current_snapshot: SchemaSnapshot | None = None
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    @property
    def is_empty(self) -> bool:
        return not self.steps

    @property
    def has_destructive(self) -> bool:
        return any(h.level is HazardLevel.DESTRUCTIVE for h in self.hazards)

    @property
    def has_breaking(self) -> bool:
        return any(h.level is HazardLevel.BREAKING for h in self.hazards)


@dataclass(frozen=True, kw_only=True, slots=True)
class Migration:
    """Pure immutable migration value (no subclassing ceremony required)."""

    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    before_snapshot_hash: str | None = None
    after_snapshot_hash: str | None = None

    def __post_init__(self) -> None:
        if not self.version:
            raise ValueError(f"Migration {self.title!r} must declare a non-empty `version`")
        validate_migration_title(self.title)

    @property
    def slug(self) -> str:
        return format_migration_slug(self.version, self.title)

    @property
    def checksum(self) -> UUID:
        return compute_checksum(self.version, self.ops)


def verify_migration_chain(migrations: Sequence[Migration]) -> None:
    """Verify monotonic versions and adjacent snapshot hash continuity."""
    validate_migration_versions([m.version for m in migrations])
    for prev, curr in itertools.pairwise(migrations):
        if (
            prev.after_snapshot_hash is not None
            and curr.before_snapshot_hash is not None
            and prev.after_snapshot_hash != curr.before_snapshot_hash
        ):
            raise HistoryDivergenceError(
                f"Migration snapshot chain broken between {prev.slug!r} "
                f"(after={prev.after_snapshot_hash[:12]}...) and {curr.slug!r} "
                f"(before={curr.before_snapshot_hash[:12]}...)."
            )


@dataclass(frozen=True, kw_only=True, slots=True)
class DiscoveredMigration:
    """A `Migration` value discovered from a specific `.py` file and module variable."""

    path: Path
    var_name: str
    migration: Migration


def _collect_module_migrations(
    values: Sequence[object], seen_ids: set[int], found: list[Migration]
) -> None:
    for value in values:
        if isinstance(value, Migration) and id(value) not in seen_ids:
            seen_ids.add(id(value))
            found.append(value)


def _exec_migration_module(path: Path) -> dict[str, object]:
    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]
    mod_name = f"_pgdorm_mig_{digest}_{path.stem}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - standard .py always has loader
        return {}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(vars(mod))


def discover_migration_files(directory: Path) -> list[DiscoveredMigration]:
    """Load `*.py` migrations from `directory` with source paths without enforcing chain hashes."""
    if not directory.is_dir():
        raise ValueError(f"Migrations directory does not exist: {directory}")
    seen_ids: set[int] = set()
    discovered: list[DiscoveredMigration] = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        for var_name, value in _exec_migration_module(path).items():
            if isinstance(value, Migration) and id(value) not in seen_ids:
                seen_ids.add(id(value))
                discovered.append(
                    DiscoveredMigration(path=path, var_name=var_name, migration=value)
                )
    discovered.sort(key=lambda item: (item.migration.version, item.path.name))
    return discovered


def _is_dir_source(source: str | Path) -> bool:
    if isinstance(source, Path):
        return True
    p = Path(source)
    return p.is_dir() and ("/" in source or "\\" in source or not (p / "__init__.py").is_file())


def _load_package_migrations(package: str, *, seen_ids: set[int], found: list[Migration]) -> None:
    pkg = importlib.import_module(package)
    pkg_path = getattr(pkg, "__path__", None)
    if pkg_path is None:
        raise ValueError(f"{package!r} is not a package (missing __path__).")
    for mod_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
        if mod_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{pkg.__name__}.{mod_info.name}")
        _collect_module_migrations(list(vars(mod).values()), seen_ids, found)


def discover_migrations(source: str | Path, *, verify_chain: bool = True) -> tuple[Migration, ...]:
    """Load sorted Python `Migration` values from a directory path or package."""
    seen_ids: set[int] = set()
    found: list[Migration] = []
    if _is_dir_source(source):
        found = [item.migration for item in discover_migration_files(Path(source))]
    else:
        _load_package_migrations(str(source), seen_ids=seen_ids, found=found)

    found.sort(key=lambda m: m.version)
    if verify_chain:
        verify_migration_chain(found)
    else:
        validate_migration_versions([m.version for m in found])
    return tuple(found)


def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str:
    """Render a human-reviewable, self-contained `pgdm.Migration` data value from `plan`."""
    return render_migration_source(
        version=plan.version,
        title=plan.title,
        slug=plan.slug,
        ops=plan.ops,
        before_snapshot_hash=plan.before_snapshot_hash,
        after_snapshot_hash=plan.after_snapshot_hash,
        var_name=var_name,
    )
