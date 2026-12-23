from dataclasses import dataclass
from pathlib import Path

from pgdorm.enums import PoolMode
from pgdorm.migrate._exec import MigrationApp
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
    prepared_statements: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class CmdResult:
    output: str
    exit_code: int = 0
    trailing_newline: bool = True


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


@dataclass(frozen=True, kw_only=True, slots=True)
class StatusCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanCmd:
    title: str
    check: bool = False
    as_sql: bool = False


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
    dry_run: bool = False
    as_sql: bool = False
    check: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class BaselineCmd:
    title: str
    as_of: str | None


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptCmd:
    from_alembic: Path | bool | None = None
    from_django: bool = False
    version_table_schema: str | None = None
    render_initial: bool = False
    out_dir: Path | None = None
    title: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class HistoryCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderCmd:
    title: str
    out_dir: Path | None
    var_name: str | None
    renames: tuple[str, ...] = ()
    rename_tables: tuple[str, ...] = ()
    no_rename: bool = False
    allow_empty: bool = False
    from_empty: bool = False
    offline: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class NewCmd:
    title: str
    out_dir: Path | None


@dataclass(frozen=True, kw_only=True, slots=True)
class InitCmd:
    package: str
    directory: Path


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillsInstallCmd:
    dirs: tuple[Path, ...] = ()
    check: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCmd:
    write_probe: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class RebaseCmd:
    after: str | None = None
    versions: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashCmd:
    through: str
    title: str | None = None
    force: bool = False


type LocalCmd = NewCmd | InitCmd | SkillsInstallCmd
type StandaloneCmd = DoctorCmd
type HybridCmd = RebaseCmd | SquashCmd
type AppCmd = (
    StatusCmd
    | PlanCmd
    | SyncCmd
    | UpgradeCmd
    | DriftCmd
    | BaselineCmd
    | AdoptCmd
    | HistoryCmd
    | RenderCmd
)
type CliCmd = LocalCmd | StandaloneCmd | HybridCmd | AppCmd
