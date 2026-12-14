import importlib
import importlib.util
import itertools
import pkgutil
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from uuid import UUID

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    HazardLevel,
    HistoryDivergenceError,
    IndexSnapshot,
    LockPolicy,
    MigrationError,
    MigrationHazard,
    MigrationStep,
    PolicySnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    normalize_managed_schemas,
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
from pgdorm.model import (
    AnyTable,
    FrozenRegistry,
    Registry,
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


def _check_member_schema(kind: str, sch: str, name: str, managed: frozenset[str]) -> None:
    if sch not in managed:
        raise MigrationError(
            f"{kind} {sch}.{name!r} is outside MigrationApp.schemas {sorted(managed)!r}."
        )


def _validate_app_schema_membership(
    managed: frozenset[str],
    default_schema: str,
    tables: Sequence[AnyTable],
) -> None:
    for tbl in tables:
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None):
            _check_member_schema(
                "Table", tbl.__pg_schema__ or default_schema, tbl.__pg_table__, managed
            )


def _infer_app_schemas(tables: Sequence[AnyTable], *, default_schema: str) -> tuple[str, ...]:
    found = {
        tbl.__pg_schema__ or default_schema
        for tbl in tables
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None)
    }
    return tuple(sorted(found)) if found else (default_schema,)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    registry: Registry | FrozenRegistry | None = field(
        default=None, kw_only=False, repr=False, compare=False
    )
    tables: tuple[AnyTable, ...] = ()
    schemas: Sequence[str] = ()
    migrations: tuple[Migration, ...] = ()
    extensions: tuple[str, ...] = ()
    migrations_dir: str | Path = "migrations"
    schema: str = ""
    ignore_tables: frozenset[str] = frozenset()
    online: bool = True
    lock_timeout: str = "2s"
    statement_timeout: str = "30s"
    lock_retries: int = 3
    lock_retry_delay: float = 0.2

    def __post_init__(self) -> None:
        tables = tuple(self.tables)
        if self.registry is not None:
            if not isinstance(self.registry, (Registry, FrozenRegistry)):
                raise TypeError(
                    "MigrationApp positional argument must be a pg.Registry or FrozenRegistry, "
                    f"got {type(self.registry).__name__}."
                )
            tables = tuple(dict.fromkeys((*self.registry.tables, *tables)))
        object.__setattr__(self, "tables", tables)

        raw_schemas = self.schemas
        if not raw_schemas and self.registry is not None:
            raw_schemas = _infer_app_schemas(tables, default_schema=self.schema or "public")
        norm_schemas = normalize_managed_schemas(raw_schemas)
        object.__setattr__(self, "schemas", norm_schemas)
        eff_schema = self.schema or norm_schemas[0]
        if eff_schema not in norm_schemas:
            raise ValueError(
                f"Default schema {eff_schema!r} must be listed in MigrationApp.schemas "
                f"{norm_schemas!r}."
            )
        object.__setattr__(self, "schema", eff_schema)
        object.__setattr__(self, "extensions", tuple(sorted(set(self.extensions))))
        _validate_app_schema_membership(frozenset(norm_schemas), eff_schema, tables)
        validate_migration_versions([m.version for m in self.migrations])

    @property
    def migrations_path(self) -> Path:
        return Path(self.migrations_dir)

    @property
    def lock_policy(self) -> LockPolicy:
        return LockPolicy(
            lock_timeout=self.lock_timeout,
            statement_timeout=self.statement_timeout,
            lock_retries=self.lock_retries,
            lock_retry_delay=self.lock_retry_delay,
        )


def _collect_module_migrations(
    values: Sequence[object], seen_ids: set[int], found: list[Migration]
) -> None:
    for value in values:
        if isinstance(value, Migration) and id(value) not in seen_ids:
            seen_ids.add(id(value))
            found.append(value)


def _load_py_files(directory: Path, *, seen_ids: set[int], found: list[Migration]) -> None:
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        mod_name = f"_pgdorm_mig_{abs(hash(path.resolve()))}_{path.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, path)
        if spec is None or spec.loader is None:  # pragma: no cover - standard .py always has loader
            continue
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _collect_module_migrations(list(vars(mod).values()), seen_ids, found)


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
    FkSnapshot,
    CheckSnapshot,
    UniqueSnapshot,
    IndexSnapshot,
    PolicySnapshot,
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
