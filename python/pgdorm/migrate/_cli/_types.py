from dataclasses import dataclass
from pathlib import Path

from pgdorm.enums import PoolMode
from pgdorm.migrate._plan import MigrationApp
from pgdorm.migrate.enums import (
    AdoptOutputFormat,
    MigrationFormat,
    ScaffoldMode,
    SurrogatePkType,
)
from pgdorm.runtime import Pool


@dataclass(frozen=True, kw_only=True, slots=True)
class PyprojectConfig:
    app: str | None = None
    dsn: str | None = None
    ignore_tables: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class CommonOptions:
    app: str | None = None
    config: Path | None = None
    dsn: str | None = None
    schema: str | None = None
    schemas: tuple[str, ...] = ()
    ignore_tables: tuple[str, ...] = ()
    pool_mode: PoolMode = PoolMode.DIRECT
    as_json: bool = False
    migrations_dir: Path | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class CmdResult:
    output: str
    exit_code: int = 0
    trailing_newline: bool = True
    stderr: str = ""


@dataclass(frozen=True, kw_only=True, slots=True)
class AppContext:
    pool: Pool
    app: MigrationApp
    schema: str
    schemas: tuple[str, ...] | None = None
    ignore_tables: frozenset[str]
    as_json: bool
    migrations_dir: Path = Path("migrations")
    explicit_migrations_dir: bool = False
    app_target: str


@dataclass(frozen=True, kw_only=True, slots=True)
class StatusCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanCmd:
    title: str
    offline: bool = False
    check: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncCmd:
    title: str
    allow_destructive: bool
    allow_breaking: bool
    allow_drift: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeCmd:
    allow_destructive: bool
    allow_breaking: bool
    allow_newer_migrations: bool = False
    to: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectsSyncCmd:
    prune: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class ObjectsCheckCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class BaselineCmd:
    title: str
    as_of: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class HistoryCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class RollbackCmd:
    steps: int | None = None
    to: str | None = None
    dry_run: bool = False
    allow_destructive: bool = False
    allow_breaking: bool = False
    verify_snapshot: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderCmd:
    title: str
    out_dir: Path | None
    var_name: str | None
    output_format: MigrationFormat | None = None
    offline: bool = False
    renames: tuple[str, ...] = ()
    rename_tables: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class NewCmd:
    title: str
    out_dir: Path | None


@dataclass(frozen=True, kw_only=True, slots=True)
class InitCmd:
    package: str
    directory: Path


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptPlanCmd:
    adoption: str | None = None
    title: str
    output_format: AdoptOutputFormat


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptApplyCmd:
    adoption: str | None = None
    title: str
    dry_run: bool = False
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_unmapped_drops: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCmd:
    write_probe: bool
    prepared_statements: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class AuditSchemaCmd:
    include_definitions: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class ScaffoldCmd:
    mode: ScaffoldMode
    type_tables: tuple[str, ...]
    strip_prefixes: tuple[str, ...] = ()
    assimilate_enums: bool = False
    modernize: bool
    surrogate_pk: SurrogatePkType
    out: Path | None
    out_is_dir: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovCmd:
    listen: str = "127.0.0.1:0"
    reports: tuple[str, ...] = ()
    fail_under: float | None = None
    fail_on_probe_error: bool = False
    fail_on_unprobeable: bool = False
    include_pg_catalog: bool = False
    capture_probe_sql: bool = False
    base_dir: Path | None = None
    source_map: Path | None = None
    dsn_envs: tuple[str, ...] = ("DATABASE_URL",)
    command: tuple[str, ...] = ()


type LocalCmd = NewCmd | InitCmd
type StandaloneCmd = DoctorCmd | AuditSchemaCmd | ScaffoldCmd | SqlCovCmd
type AppCmd = (
    StatusCmd
    | PlanCmd
    | SyncCmd
    | UpgradeCmd
    | DriftCmd
    | BaselineCmd
    | HistoryCmd
    | RollbackCmd
    | RenderCmd
    | AdoptPlanCmd
    | AdoptApplyCmd
    | ObjectsSyncCmd
    | ObjectsCheckCmd
)
type CliCmd = LocalCmd | StandaloneCmd | AppCmd
