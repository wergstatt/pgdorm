import importlib
import importlib.util
import itertools
import json
import pkgutil
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path
from typing import Final
from uuid import UUID

from pgdorm.migrate._catalog import (
    CheckSnapshot,
    ChecksumMismatchError,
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
    MigrationOp,
    RunPython,
    apply_ops,
    compute_checksum,
    op_from_dict,
    op_to_dict,
)
from pgdorm.migrate._plan._serde import opt_str, req_int, req_str
from pgdorm.migrate._plan._version import (
    format_migration_slug,
    validate_migration_title,
    validate_migration_versions,
)
from pgdorm.migrate.enums import CommentPolicy
from pgdorm.model import (
    AnyTable,
    FrozenRegistry,
    JsonObject,
    JsonValue,
    Registry,
    RoutineSpec,
)
from pgdorm.routine import SqlFunction
from pgdorm.view import View

MIGRATION_JSON_SCHEMA_VERSION: Final[int] = 1
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _opt_sha256(data: Mapping[str, JsonValue], key: str) -> str | None:
    val = opt_str(data, key)
    if val is not None and not _SHA256_HEX_RE.match(val):
        raise MigrationError(
            f"Invalid SHA-256 hex digest for {key!r} in migration manifest: {val!r}"
        )
    return val


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationPlan:
    version: str
    title: str
    ops: tuple[MigrationOp, ...]
    steps: tuple[MigrationStep, ...]
    hazards: tuple[MigrationHazard, ...]
    checksum: UUID
    target_snapshot: SchemaSnapshot | None = None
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

    def to_dict(self) -> JsonObject:
        for op in self.ops:
            if isinstance(op, RunPython):
                raise MigrationError(
                    "Cannot serialize Migration containing RunPython to structural JSON; "
                    "use render_python_migration() instead."
                )
        return {
            "schema_version": MIGRATION_JSON_SCHEMA_VERSION,
            "version": self.version,
            "title": self.title,
            "checksum": str(self.checksum),
            "before_snapshot_hash": self.before_snapshot_hash,
            "after_snapshot_hash": self.after_snapshot_hash,
            "ops": [op_to_dict(op) for op in self.ops],
        }

    def to_json(self, *, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: Mapping[str, JsonValue], *, verify_checksum: bool = True) -> Migration:
        if not isinstance(data, Mapping):
            raise MigrationError(
                f"Expected JSON object for Migration manifest, got {type(data).__name__}"
            )
        schema_ver = req_int(data, "schema_version")
        if schema_ver != MIGRATION_JSON_SCHEMA_VERSION:
            raise MigrationError(
                f"Unsupported migration manifest schema_version={schema_ver}; "
                f"expected {MIGRATION_JSON_SCHEMA_VERSION}."
            )
        version = req_str(data, "version")
        title = req_str(data, "title")
        raw_ops = data.get("ops")
        if not isinstance(raw_ops, Sequence) or isinstance(raw_ops, (str, bytes)):
            raise MigrationError(
                f"Expected list for 'ops' in migration manifest, got {type(raw_ops).__name__}"
            )
        ops = tuple(_decode_op_item(item) for item in raw_ops)
        if verify_checksum:
            _verify_manifest_checksum(data, version=version, title=title, ops=ops)
        before_hash = _opt_sha256(data, "before_snapshot_hash")
        after_hash = _opt_sha256(data, "after_snapshot_hash")
        try:
            return cls(
                version=version,
                title=title,
                ops=ops,
                before_snapshot_hash=before_hash,
                after_snapshot_hash=after_hash,
            )
        except ValueError as exc:
            raise MigrationError(f"Invalid migration manifest metadata: {exc}") from exc

    @classmethod
    def from_json(cls, raw: str, *, verify_checksum: bool = True) -> Migration:
        try:
            parsed: JsonValue = json.loads(raw.removeprefix("\ufeff"))
        except json.JSONDecodeError as exc:
            raise MigrationError(f"Invalid migration JSON: {exc}") from exc
        if not isinstance(parsed, Mapping):
            raise MigrationError(
                f"Expected JSON object for Migration manifest, got {type(parsed).__name__}"
            )
        return cls.from_dict(parsed, verify_checksum=verify_checksum)


def _decode_op_item(item: JsonValue) -> MigrationOp:
    if not isinstance(item, Mapping):
        raise MigrationError(f"Expected JSON object for MigrationOp, got {type(item).__name__}")
    return op_from_dict(item)


def _verify_manifest_checksum(
    data: Mapping[str, JsonValue], *, version: str, title: str, ops: tuple[MigrationOp, ...]
) -> None:
    raw_sum = data.get("checksum")
    if not isinstance(raw_sum, str):
        raise ChecksumMismatchError(
            f"Migration manifest {version!r} ({title}) is missing a valid string 'checksum'."
        )
    try:
        declared = UUID(raw_sum)
    except ValueError as exc:
        raise ChecksumMismatchError(
            f"Migration manifest {version!r} ({title}) has malformed checksum {raw_sum!r}."
        ) from exc
    actual = compute_checksum(version, ops)
    if declared != actual:
        raise ChecksumMismatchError(
            f"Migration manifest {version!r} ({title}) failed checksum verification: "
            f"declared {declared}, computed {actual}."
        )


def render_migration_json(plan: MigrationPlan, *, indent: int = 2) -> str:
    """Render a tamper-sealed structural `<slug>.json` manifest from `plan`."""
    mig = Migration(
        version=plan.version,
        title=plan.title,
        ops=plan.ops,
        before_snapshot_hash=plan.before_snapshot_hash,
        after_snapshot_hash=plan.after_snapshot_hash,
    )
    return mig.to_json(indent=indent) + "\n"


def verify_migration_chain(
    migrations: Sequence[Migration], *, initial_snapshot: SchemaSnapshot | None = None
) -> None:
    """Verify monotonic versions, adjacent snapshot hash continuity, and optional full replay."""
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
    if initial_snapshot is not None:
        _verify_chain_replay(migrations, initial_snapshot)


def _verify_chain_replay(migrations: Sequence[Migration], initial_snapshot: SchemaSnapshot) -> None:
    cur = initial_snapshot
    for mig in migrations:
        if mig.before_snapshot_hash is not None and (cur_hash := cur.canonical_hash()) != (
            mig.before_snapshot_hash
        ):
            raise HistoryDivergenceError(
                f"Migration {mig.slug!r} before_snapshot_hash mismatch during replay: "
                f"expected {mig.before_snapshot_hash[:12]}..., got {cur_hash[:12]}..."
            )
        cur = apply_ops(cur, mig.ops)
        if mig.after_snapshot_hash is not None and (after_hash := cur.canonical_hash()) != (
            mig.after_snapshot_hash
        ):
            raise HistoryDivergenceError(
                f"Migration {mig.slug!r} after_snapshot_hash mismatch during replay: "
                f"expected {mig.after_snapshot_hash[:12]}..., got {after_hash[:12]}..."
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
    views: Sequence[type[View]],
    routines: Sequence[RoutineSpec],
) -> None:
    for tbl in tables:
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None):
            _check_member_schema(
                "Table", tbl.__pg_schema__ or default_schema, tbl.__pg_table__, managed
            )
    for view in views:
        _check_member_schema(
            "View", view.__pg_schema__ or default_schema, view.__pg_table__, managed
        )
    for routine in routines:
        if isinstance(routine, SqlFunction):
            for var in routine.variants:
                _check_member_schema("Function", var.schema, var.name, managed)


def _infer_app_schemas(
    tables: Sequence[AnyTable],
    views: Sequence[type[View]],
    routines: Sequence[RoutineSpec],
    *,
    default_schema: str,
) -> tuple[str, ...]:
    found: set[str] = set()
    for tbl in tables:
        if not (tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None):
            found.add(tbl.__pg_schema__ or default_schema)
    for view in views:
        found.add(view.__pg_schema__ or default_schema)
    for routine in routines:
        if isinstance(routine, SqlFunction):
            found.update(var.schema for var in routine.variants)
    return tuple(sorted(found)) if found else (default_schema,)


@dataclass(frozen=True, kw_only=True, slots=True)
class MigrationApp:
    """Typed application manifest pointed to by `[tool.pgdorm] app = "module:attr"`."""

    registry: Registry | FrozenRegistry | None = field(
        default=None, kw_only=False, repr=False, compare=False
    )
    tables: tuple[AnyTable, ...] = ()
    schemas: Sequence[str] = ()
    views: tuple[type[View], ...] = ()
    routines: tuple[RoutineSpec, ...] = ()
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
    comments: Mapping[str, str] = frozendict()
    comment_policy: CommentPolicy = CommentPolicy.IGNORE_UNDECLARED

    def __post_init__(self) -> None:
        tables = tuple(self.tables)
        views = tuple(self.views)
        routines = tuple(self.routines)
        if self.registry is not None:
            if not isinstance(self.registry, (Registry, FrozenRegistry)):
                raise TypeError(
                    "MigrationApp positional argument must be a pg.Registry or FrozenRegistry, "
                    f"got {type(self.registry).__name__}."
                )
            reg_views = tuple(
                v for v in self.registry.views if isinstance(v, type) and issubclass(v, View)
            )
            tables = tuple(dict.fromkeys((*self.registry.tables, *tables)))
            views = tuple(dict.fromkeys((*reg_views, *views)))
            routines = tuple(dict.fromkeys((*self.registry.routines, *routines)))
        object.__setattr__(self, "tables", tables)
        object.__setattr__(self, "views", views)
        object.__setattr__(self, "routines", routines)

        raw_schemas = self.schemas
        if not raw_schemas and self.registry is not None:
            raw_schemas = _infer_app_schemas(
                tables, views, routines, default_schema=self.schema or "public"
            )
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
        _validate_app_schema_membership(
            frozenset(norm_schemas), eff_schema, tables, views, routines
        )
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


def _load_json_files(directory: Path, *, verify_checksums: bool, found: list[Migration]) -> None:
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_"):
            continue
        found.append(
            Migration.from_json(
                path.read_text(encoding="utf-8-sig"), verify_checksum=verify_checksums
            )
        )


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


def _load_package_migrations(
    package: str, *, verify_checksums: bool, seen_ids: set[int], found: list[Migration]
) -> None:
    pkg = importlib.import_module(package)
    pkg_path = getattr(pkg, "__path__", None)
    if pkg_path is None:
        raise ValueError(f"{package!r} is not a package (missing __path__).")
    for mod_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
        if mod_info.name.startswith("_"):
            continue
        mod = importlib.import_module(f"{pkg.__name__}.{mod_info.name}")
        _collect_module_migrations(list(vars(mod).values()), seen_ids, found)
    for entry in pkg_path:
        if (p := Path(entry)).is_dir():  # pragma: no branch - package __path__ entries are dirs
            _load_json_files(p, verify_checksums=verify_checksums, found=found)


def discover_migrations(
    source: str | Path, *, verify_checksums: bool = True, verify_chain: bool = True
) -> tuple[Migration, ...]:
    """Load sorted `Migration` values (`.json` and `.py`) from a directory path or package."""
    seen_ids: set[int] = set()
    found: list[Migration] = []
    if _is_dir_source(source):
        dir_path = Path(source)
        if not dir_path.is_dir():
            raise ValueError(f"Migrations directory does not exist: {dir_path}")
        _load_json_files(dir_path, verify_checksums=verify_checksums, found=found)
        _load_py_files(dir_path, seen_ids=seen_ids, found=found)
    else:
        _load_package_migrations(
            str(source), verify_checksums=verify_checksums, seen_ids=seen_ids, found=found
        )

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
    if isinstance(op, RunPython):
        rev = (
            f", reverse_fn={getattr(op.reverse_fn, '__name__', 'reverse_fn')}"
            if op.reverse_fn is not None
            else ""
        )
        atom = ", atomic=False" if not op.atomic else ""
        return (
            f"pgm.RunPython(name={op.name!r}, fn={getattr(op.fn, '__name__', op.name)}{rev}{atom})"
        )
    args = ", ".join(f"{f.name}={_render_value(getattr(op, f.name))}" for f in fields(op))
    return f"pgm.{type(op).__name__}({args})"
