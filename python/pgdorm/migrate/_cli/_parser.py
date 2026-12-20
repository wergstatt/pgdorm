import importlib.metadata
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Group, Parameter

from pgdorm.enums import PoolMode
from pgdorm.migrate._cli._config import normalize_schemas
from pgdorm.migrate._cli._types import (
    AdoptCmd,
    BaselineCmd,
    CliCmd,
    CommonOptions,
    DoctorCmd,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    PlanCmd,
    RebaseCmd,
    RenderCmd,
    SquashCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)

_CONN_GROUP = Group("Connection & Project Options", sort_key=20)
_CORE_GROUP = Group("Core Commands", sort_key=-20)
_GROUPS_GROUP = Group("Command Groups", sort_key=-10)


def _pgdorm_version() -> str:
    try:
        return importlib.metadata.version("pgdorm")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover - uninstalled source tree
        return "0.0.0+dev"


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCli:
    common: CommonOptions
    cmd: CliCmd


@dataclass(frozen=True, kw_only=True, slots=True)
class DbOptions:
    config: Annotated[
        Path | None,
        Parameter(group=_CONN_GROUP, help="Path to pyproject.toml containing [tool.pgdorm]."),
    ] = None
    dsn: Annotated[
        str | None,
        Parameter(
            group=_CONN_GROUP, help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn)."
        ),
    ] = None
    schema: Annotated[
        tuple[str, ...],
        Parameter(
            name="--schema",
            negative="",
            group=_CONN_GROUP,
            help="Target PostgreSQL schema (repeatable or comma-separated).",
        ),
    ] = ()
    ignore_table: Annotated[
        tuple[str, ...],
        Parameter(
            name="--ignore-table",
            negative="",
            group=_CONN_GROUP,
            help="Table name to leave untouched during introspection/diffing (repeatable).",
        ),
    ] = ()
    pool_mode: Annotated[
        PoolMode,
        Parameter(
            group=_CONN_GROUP, help="Connection pool mode (use 'transaction' for PgBouncer)."
        ),
    ] = PoolMode.DIRECT
    as_json: Annotated[
        bool, Parameter(name="--json", negative="", group=_CONN_GROUP, help="Emit JSON output.")
    ] = False
    migrations_dir: Annotated[
        Path | None,
        Parameter(name="--dir", group=_CONN_GROUP, help="Override migrations directory."),
    ] = None
    prepared_statements: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-prepared-statements",
            group=_CONN_GROUP,
            help="Run with unnamed statements (for max_prepared_statements=0 proxies).",
        ),
    ] = True

    def to_common(self, *, app: str | None = None) -> CommonOptions:
        schemas = normalize_schemas(self.schema)
        return CommonOptions(
            app=app,
            config=self.config,
            dsn=self.dsn,
            schema=schemas[0] if schemas else None,
            schemas=schemas,
            ignore_tables=self.ignore_table,
            pool_mode=self.pool_mode,
            as_json=self.as_json,
            migrations_dir=self.migrations_dir,
            prepared_statements=self.prepared_statements,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class AppOptions:
    app: Annotated[
        str | None,
        Parameter(
            group=_CONN_GROUP,
            help="Dotted Python target 'module:attr' pointing to a `pgm.MigrationApp` "
            "(default: [tool.pgdorm].app in pyproject.toml).",
        ),
    ] = None
    db: Annotated[DbOptions, Parameter(name="*")] = DbOptions()

    def to_common(self) -> CommonOptions:
        return self.db.to_common(app=self.app)


type _AllowDestructive = Annotated[
    bool, Parameter(negative="", help="Permit DESTRUCTIVE operations.")
]
type _AllowBreaking = Annotated[bool, Parameter(negative="", help="Permit BREAKING operations.")]

_APP = App(
    name="pgdorm",
    help="PostgreSQL self-hosted (_pgdorm) migration CLI for pgdorm.",
    version=f"pgdorm {_pgdorm_version()}",
    version_flags=("-V", "--version"),
)
_MIGRATION_APP = App(
    name="migration",
    help="Versioned migration authoring, upgrades, and history.",
    group=_GROUPS_GROUP,
)
_APP.command(_MIGRATION_APP)


@_APP.command(
    name="init",
    group=_CORE_GROUP,
    help="Scaffold a starter pgdorm project layout (no DB connection required).",
)
def _cmd_init(
    *,
    package: Annotated[str, Parameter(help="Python package name (default: dorm).")] = "dorm",
    directory: Annotated[
        Path, Parameter(name="--project-dir", help="Target project directory.")
    ] = Path(),
) -> ParsedCli:
    return ParsedCli(common=CommonOptions(), cmd=InitCmd(package=package, directory=directory))


@_APP.command(
    name="doctor",
    group=_CORE_GROUP,
    help="Probe live PostgreSQL compatibility (works without --app).",
)
def _cmd_doctor(
    *,
    write_probe: Annotated[
        bool,
        Parameter(
            negative="",
            help="Also exercise pg_temp, UNNEST, and RETURNING OLD/NEW inside a rolled-back tx.",
        ),
    ] = False,
    db: Annotated[DbOptions, Parameter(name="*")] = DbOptions(),
) -> ParsedCli:
    return ParsedCli(common=db.to_common(), cmd=DoctorCmd(write_probe=write_probe))


@_APP.command(
    name="status",
    group=_CORE_GROUP,
    help="Show latest applied migration, drift, and pending op count.",
)
def _cmd_status(*, opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions()) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=StatusCmd())


@_APP.command(
    name="drift",
    group=_CORE_GROUP,
    help="Compare last recorded _pgdorm snapshot hash against live pg_catalog "
    "(exit 2 on drift, 3 if no baseline; use 'plan' to compare against models).",
)
def _cmd_drift(*, opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions()) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=DriftCmd())


@_APP.command(
    name="plan", group=_CORE_GROUP, help="Dry-run schema diff and print PostgreSQL compiled steps."
)
def _cmd_plan(
    *,
    title: Annotated[str, Parameter(help="Human title for the dry-run plan.")] = "plan",
    check: Annotated[
        bool, Parameter(negative="", help="Exit 2 when the plan contains pending operations.")
    ] = False,
    as_sql: Annotated[
        bool,
        Parameter(name="--sql", negative="", help="Emit pure reviewable SQL statements."),
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=PlanCmd(title=title, check=check, as_sql=as_sql))


@_APP.command(
    name="sync", group=_CORE_GROUP, help="Zero-file declarative sync encoded directly in _pgdorm."
)
def _cmd_sync(
    *,
    title: Annotated[str, Parameter(help="Human title for the migration.")],
    allow_destructive: _AllowDestructive = False,
    allow_breaking: _AllowBreaking = False,
    allow_drift: Annotated[
        bool, Parameter(negative="", help="Proceed despite live catalog drift.")
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=SyncCmd(
            title=title,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            allow_drift=allow_drift,
        ),
    )


@_APP.command(name="baseline", group=_CORE_GROUP, help="Adopt an existing schema into _pgdorm.")
def _cmd_baseline(
    *,
    title: Annotated[str, Parameter(help="Human title for the baseline entry.")] = "baseline",
    as_of: Annotated[
        str | None,
        Parameter(
            help="Optional existing Migration version in app.migrations to mark as the baseline."
        ),
    ] = None,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=BaselineCmd(title=title, as_of=as_of))


@_APP.command(
    name="adopt",
    group=_CORE_GROUP,
    help="Adopt an existing Alembic or Django schema into _pgdorm.",
)
def _cmd_adopt(
    *,
    from_alembic: Annotated[
        Path | bool | None,
        Parameter(
            negative="",
            help="Adopt from Alembic (optionally pass path to alembic/versions directory).",
        ),
    ] = None,
    from_django: Annotated[
        bool,
        Parameter(negative="", help="Adopt from Django's django_migrations table."),
    ] = False,
    version_table_schema: Annotated[
        str | None,
        Parameter(
            help=(
                "Schema containing alembic_version or django_migrations (default: target schema)."
            )
        ),
    ] = None,
    render_initial: Annotated[
        bool,
        Parameter(
            negative="",
            help="Render a canonical initial Migration from models and baseline as_of it.",
        ),
    ] = False,
    title: Annotated[
        str | None,
        Parameter(help="Optional title for the baseline/initial migration."),
    ] = None,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=AdoptCmd(
            from_alembic=from_alembic,
            from_django=from_django,
            version_table_schema=version_table_schema,
            render_initial=render_initial,
            out_dir=opts.db.migrations_dir,
            title=title,
        ),
    )


@_MIGRATION_APP.command(
    name="new", help="Create an empty/data migration skeleton (no DB connection required)."
)
def _cmd_migration_new(
    *,
    title: Annotated[str, Parameter(help="Human title for the new migration.")],
    out_dir: Annotated[
        Path | None,
        Parameter(name="--dir", help="Directory to write `<version>_<slug>.py` into."),
    ] = None,
) -> ParsedCli:
    return ParsedCli(common=CommonOptions(), cmd=NewCmd(title=title, out_dir=out_dir))


@_MIGRATION_APP.command(
    name="render",
    help="Render a typed Python migration from the current live diff.",
)
def _cmd_migration_render(
    *,
    title: Annotated[str, Parameter(help="Human title for the rendered migration.")],
    var_name: Annotated[
        str | None, Parameter(help="Python variable name for the migration.")
    ] = None,
    rename: Annotated[
        tuple[str, ...],
        Parameter(
            name="--rename",
            negative="",
            help="Emit rename_column instead of drop+add (format: table.old_col=new_col).",
        ),
    ] = (),
    rename_table: Annotated[
        tuple[str, ...],
        Parameter(
            name="--rename-table",
            negative="",
            help="Emit rename_table instead of drop+create (format: old_table=new_table).",
        ),
    ] = (),
    from_empty: Annotated[
        bool,
        Parameter(
            negative="",
            help="Render an initial migration from an empty schema (no DB connection required).",
        ),
    ] = False,
    offline: Annotated[
        bool,
        Parameter(
            negative="",
            help=(
                "Replay committed migrations offline instead of connecting to PostgreSQL "
                "(live DB remains preferred when PG expression canonicalization is needed)."
            ),
        ),
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=RenderCmd(
            title=title,
            out_dir=opts.db.migrations_dir,
            var_name=var_name,
            renames=rename,
            rename_tables=rename_table,
            from_empty=from_empty,
            offline=offline,
        ),
    )


@_MIGRATION_APP.command(name="upgrade", help="Apply code-defined `pgm.Migration` values.")
def _cmd_migration_upgrade(
    *,
    allow_destructive: _AllowDestructive = False,
    allow_breaking: _AllowBreaking = False,
    allow_newer_migrations: Annotated[
        bool,
        Parameter(
            negative="",
            help="Allow applying migrations when DB already contains newer versions.",
        ),
    ] = False,
    to: Annotated[
        str | None,
        Parameter(help="Stop upgrading after applying this migration version."),
    ] = None,
    dry_run: Annotated[
        bool,
        Parameter(
            negative="",
            help=(
                "Preview pending migrations, TX groups, lock modes, hazards, "
                "and SQL without applying."
            ),
        ),
    ] = False,
    as_sql: Annotated[
        bool,
        Parameter(
            name="--sql",
            negative="",
            help="Emit pure reviewable SQL for pending migrations (requires --dry-run).",
        ),
    ] = False,
    check: Annotated[
        bool,
        Parameter(
            negative="",
            help="Exit 2 when pending migrations exist (requires --dry-run).",
        ),
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=UpgradeCmd(
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            allow_newer_migrations=allow_newer_migrations,
            to=to,
            dry_run=dry_run,
            as_sql=as_sql,
            check=check,
        ),
    )


@_MIGRATION_APP.command(name="history", help="Print DB-stored migration history.")
def _cmd_migration_history(
    *, opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions()
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=HistoryCmd())


@_MIGRATION_APP.command(
    name="rebase",
    help="Rebase unapplied local migrations past the latest applied version or --after.",
)
def _cmd_migration_rebase(
    *,
    after: Annotated[
        str | None,
        Parameter(
            help="Rebase offline past this canonical UTC version (no DB connection required)."
        ),
    ] = None,
    version: Annotated[
        tuple[str, ...],
        Parameter(
            name="--rev",
            negative="",
            help="Specific local migration version(s) to rebase (repeatable).",
        ),
    ] = (),
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=RebaseCmd(after=after, versions=version),
    )


@_MIGRATION_APP.command(
    name="squash",
    help="Collapse local migrations through --through into a single migration file.",
)
def _cmd_migration_squash(
    *,
    through: Annotated[
        str,
        Parameter(help="Inclusive upper-bound migration version to squash through."),
    ],
    title: Annotated[
        str | None,
        Parameter(help="Optional title for the squashed migration (default: tip title)."),
    ] = None,
    force: Annotated[
        bool,
        Parameter(
            negative="",
            help="Allow squashing migrations already recorded as live-applied VERSIONED.",
        ),
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=SquashCmd(through=through, title=title, force=force),
    )


def parse_cli_args(raw_argv: Sequence[str]) -> ParsedCli | None:
    res: object = _APP(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, ParsedCli)
    return res
