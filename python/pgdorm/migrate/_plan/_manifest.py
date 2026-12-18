import importlib
import importlib.util
import itertools
import pkgutil
import re
from collections.abc import Sequence
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from uuid import UUID

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    GrantSnapshot,
    HazardLevel,
    HistoryDivergenceError,
    IndexSnapshot,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    PolicySnapshot,
    RoleSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
)
from pgdorm.migrate._plan._ops import (
    CreatePolicy,
    MigrationOp,
    RunPython,
    compute_checksum,
)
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
    mod_name = f"_pgdorm_mig_{abs(hash(path.resolve()))}_{path.stem}"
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


def _load_py_files(directory: Path, *, seen_ids: set[int], found: list[Migration]) -> None:
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        _collect_module_migrations(list(_exec_migration_module(path).values()), seen_ids, found)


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
        dir_path = Path(source)
        if not dir_path.is_dir():
            raise ValueError(f"Migrations directory does not exist: {dir_path}")
        _load_py_files(dir_path, seen_ids=seen_ids, found=found)
    else:
        _load_package_migrations(str(source), seen_ids=seen_ids, found=found)

    found.sort(key=lambda m: m.version)
    if verify_chain:
        verify_migration_chain(found)
    else:
        validate_migration_versions([m.version for m in found])
    return tuple(found)


_SNAPSHOT_TYPES = (
    TableSnapshot,
    ColumnSnapshot,
    TemporalSnapshot,
    ExcludeSnapshot,
    FkSnapshot,
    CheckSnapshot,
    UniqueSnapshot,
    IndexSnapshot,
    PolicySnapshot,
    RoleSnapshot,
    GrantSnapshot,
)


def render_python_migration(plan: MigrationPlan, *, var_name: str | None = None) -> str:
    """Render a self-contained, type-check-clean `pgm.Migration` data value from `plan`."""
    ident = var_name or f"M_{re.sub(r'[^0-9A-Za-z]+', '_', plan.slug).strip('_').upper()}"
    lines = [
        "import pgdorm.migrate as pgm",
        "",
        f"{ident} = pgm.Migration(",
        f"    version={plan.version!r},",
        f"    title={plan.title!r},",
        "    ops=(",
        *(f"        {_render_op_expr(op)}," for op in plan.ops),
        "    ),",
    ]
    if plan.before_snapshot_hash is not None:
        lines.append(f"    before_snapshot_hash={plan.before_snapshot_hash!r},")
    if plan.after_snapshot_hash is not None:
        lines.append(f"    after_snapshot_hash={plan.after_snapshot_hash!r},")
    lines.extend([")", ""])
    return "\n".join(lines)


def _render_value(val: object) -> str:
    if isinstance(val, _SNAPSHOT_TYPES):
        return f"pgm.{type(val).__name__}.from_dict({val.to_dict()!r})"
    if isinstance(val, StrEnum):
        return f"pgm.enums.{type(val).__name__}.{val.name}"
    return repr(val)


def _render_op_expr(op: MigrationOp) -> str:
    if isinstance(op, CreatePolicy):
        raise MigrationError(
            f"CreatePolicy {op.name!r} on {op.table!r} uses typed pg.Expr predicates "
            "and cannot be auto-rendered; author CreatePolicy directly in Python."
        )
    if isinstance(op, RunPython):
        atom = ", atomic=False" if not op.atomic else ""
        return f"pgm.RunPython(name={op.name!r}, fn={getattr(op.fn, '__name__', op.name)}{atom})"
    args = ", ".join(f"{f.name}={_render_value(getattr(op, f.name))}" for f in fields(op))
    return f"pgm.{type(op).__name__}({args})"
