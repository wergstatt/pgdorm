"""Typed CLI option and subcommand dataclasses for `pgdorm.migrate._cli`."""

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, kw_only=True, slots=True)
class CommonOptions:
    """Shared connection, app, schema, and output flags across `pgdorm` CLI subcommands."""

    app: str | None = None
    dsn: str | None = None
    config: Path = Path("pyproject.toml")
    schema: str | None = None
    schemas: tuple[str, ...] = ()
    pool_mode: str | None = None
    ignore_tables: frozenset[str] = field(default_factory=frozenset)
    json_output: bool = False
    prepared_statements: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class InitCmd:
    package: str = "app"
    project_dir: Path = Path()


@dataclass(frozen=True, kw_only=True, slots=True)
class DoctorCmd:
    write_probe: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class PlanCmd:
    title: str = "migration"
    online: bool = True
    sql: bool = False
    check: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class SyncCmd:
    title: str = "sync"
    online: bool = True
    allow_destructive: bool = False
    allow_breaking: bool = False
    allow_drift: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class StatusCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class DriftCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class BaselineCmd:
    title: str = "baseline"
    as_of: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class AdoptCmd:
    from_alembic: Path | bool = False
    from_django: bool = False
    version_table: str | None = None
    version_table_schema: str | None = None
    title: str | None = None
    render_initial: bool = False
    out_dir: Path | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class NewCmd:
    title: str = "migration"
    out_dir: Path | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderCmd:
    title: str = "migration"
    var_name: str | None = None
    out_dir: Path | None = None
    from_empty: bool = False
    offline: bool = False
    online: bool = True
    allow_empty: bool = False
    no_rename: bool = False
    renames: tuple[str, ...] = ()
    rename_tables: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class UpgradeCmd:
    migrations_dir: Path | None = None
    target_version: str | None = None
    dry_run: bool = False
    check: bool = False
    sql: bool = False
    online: bool = True
    allow_destructive: bool = False
    allow_breaking: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class HistoryCmd:
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class RebaseCmd:
    after: str | None = None
    migrations_dir: Path = Path("migrations")
    versions: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True, slots=True)
class SquashCmd:
    through: str
    title: str = "squashed"
    migrations_dir: Path = Path("migrations")
    force: bool = False


@dataclass(frozen=True, kw_only=True, slots=True)
class VerifyCmd:
    against: Path


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovExportCmd:
    input_path: Path
    fmt: str = "manifest"
    out_path: Path | None = None
    base_dir: Path | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class SkillsInstallCmd:
    dirs: tuple[Path, ...] = ()
    check: bool = False


type CliCommand = (
    InitCmd
    | DoctorCmd
    | PlanCmd
    | SyncCmd
    | StatusCmd
    | DriftCmd
    | BaselineCmd
    | AdoptCmd
    | NewCmd
    | RenderCmd
    | UpgradeCmd
    | HistoryCmd
    | RebaseCmd
    | SquashCmd
    | VerifyCmd
    | SqlCovExportCmd
    | SkillsInstallCmd
)


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCli:
    """Parsed CLI command paired with normalized `CommonOptions`."""

    cmd: CliCommand
    common: CommonOptions
