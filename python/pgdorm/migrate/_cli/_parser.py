import importlib.metadata
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import App, Group, Parameter

from pgdorm.enums import PoolMode
from pgdorm.migrate._cli._config import normalize_schemas
from pgdorm.migrate._cli._types import (
    AdoptApplyCmd,
    AdoptPlanCmd,
    AuditSchemaCmd,
    BaselineCmd,
    CliCmd,
    CommonOptions,
    DoctorCmd,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    ObjectsCheckCmd,
    ObjectsSyncCmd,
    PlanCmd,
    RenderCmd,
    RollbackCmd,
    ScaffoldCmd,
    SqlCovCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate.enums import (
    AdoptOutputFormat,
    MigrationFormat,
    ScaffoldMode,
    SurrogatePkType,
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
type _OfflineFlag = Annotated[
    bool,
    Parameter(
        negative="", help="Replay app.migrations in memory instead of connecting to PostgreSQL."
    ),
]
type _AdoptionOpt = Annotated[
    str | None,
    Parameter(
        help="Dotted Python target 'module:attr' for AdoptionMap "
        "(default: <app_module>:ADOPTION_MAP)."
    ),
]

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
_OBJECTS_APP = App(
    name="objects", help="Canonical SQL object mirror sync and verification.", group=_GROUPS_GROUP
)
_ADOPT_APP = App(
    name="adopt",
    help="Brownfield PostgreSQL schema audit, scaffolding, and assimilation.",
    group=_GROUPS_GROUP,
)
_APP.command(_MIGRATION_APP)
_APP.command(_OBJECTS_APP)
_APP.command(_ADOPT_APP)


@_APP.command(
    name="init",
    group=_CORE_GROUP,
    help="Scaffold a starter pgdorm project layout (no DB connection required).",
)
def _cmd_init(
    *,
    package: Annotated[str, Parameter(help="Python package name (default: dorm).")] = "dorm",
    directory: Annotated[Path, Parameter(name="--dir", help="Target project directory.")] = Path(),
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
    prepared_statements: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-prepared-statements",
            help="Run probes with unnamed statements (for max_prepared_statements=0 proxies).",
        ),
    ] = True,
    db: Annotated[DbOptions, Parameter(name="*")] = DbOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=db.to_common(),
        cmd=DoctorCmd(write_probe=write_probe, prepared_statements=prepared_statements),
    )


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
    help="Compare last recorded _pgdorm snapshot against live pg_catalog "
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
    offline: _OfflineFlag = False,
    check: Annotated[
        bool, Parameter(negative="", help="Exit 2 when the plan contains pending operations.")
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(), cmd=PlanCmd(title=title, offline=offline, check=check)
    )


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
    name="rollback",
    group=_CORE_GROUP,
    help="Roll back applied migrations automatically from ledger snapshots.",
)
def _cmd_rollback(
    *,
    steps: Annotated[
        int | None, Parameter(help="Number of applied migrations to roll back (default: 1).")
    ] = None,
    to: Annotated[
        str | None, Parameter(help="Target applied migration version to roll back down to.")
    ] = None,
    dry_run: Annotated[
        bool, Parameter(negative="", help="Print planned rollback steps without executing DDL.")
    ] = False,
    allow_destructive: _AllowDestructive = False,
    allow_breaking: _AllowBreaking = False,
    verify_snapshot: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-verify-snapshot",
            help="Skip post-rollback pg_catalog canonical hash verification.",
        ),
    ] = True,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=RollbackCmd(
            steps=steps,
            to=to,
            dry_run=dry_run,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            verify_snapshot=verify_snapshot,
        ),
    )


@_MIGRATION_APP.command(
    name="new", help="Create an empty/data migration skeleton (no DB connection required)."
)
def _cmd_migration_new(
    *,
    title: Annotated[str, Parameter(help="Human title for the new migration.")],
    out_dir: Annotated[
        Path | None, Parameter(help="Directory to write `<version>_<slug>.py` into.")
    ] = None,
) -> ParsedCli:
    return ParsedCli(common=CommonOptions(), cmd=NewCmd(title=title, out_dir=out_dir))


@_MIGRATION_APP.command(
    name="render",
    help="Render a tamper-sealed JSON (default) or Python migration from current diff.",
)
def _cmd_migration_render(
    *,
    title: Annotated[str, Parameter(help="Human title for the rendered migration.")],
    out_dir: Annotated[
        Path | None,
        Parameter(
            help="Optional directory to write `<version>_<slug>.json` (or `.py`) instead of stdout."
        ),
    ] = None,
    var_name: Annotated[
        str | None, Parameter(help="Python variable name (implies --format python).")
    ] = None,
    output_format: Annotated[
        MigrationFormat | None,
        Parameter(name="--format", help="Output format: 'json' (default) or 'python'."),
    ] = None,
    offline: _OfflineFlag = False,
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
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=RenderCmd(
            title=title,
            out_dir=out_dir,
            var_name=var_name,
            output_format=output_format,
            offline=offline,
            renames=rename,
            rename_tables=rename_table,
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
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=UpgradeCmd(
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            allow_newer_migrations=allow_newer_migrations,
            to=to,
        ),
    )


@_MIGRATION_APP.command(name="history", help="Print DB-stored migration history.")
def _cmd_migration_history(
    *, opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions()
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=HistoryCmd())


@_OBJECTS_APP.command(name="sync", help="Sync canonical SQL object mirror to disk.")
def _cmd_objects_sync(
    *,
    prune: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-prune",
            help="Keep stale files in the object mirror directory instead of pruning them.",
        ),
    ] = True,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=ObjectsSyncCmd(prune=prune))


@_OBJECTS_APP.command(name="check", help="Check canonical SQL object mirror against live catalog.")
def _cmd_objects_check(
    *, opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions()
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=ObjectsCheckCmd())


@_ADOPT_APP.command(name="audit", help="Audit a PostgreSQL schema for assimilation readiness.")
def _cmd_adopt_audit(
    *,
    include_definitions: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-definitions",
            help="Omit live SQL definitions for unmanaged views, triggers, and routines in JSON.",
        ),
    ] = True,
    db: Annotated[DbOptions, Parameter(name="*")] = DbOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=db.to_common(), cmd=AuditSchemaCmd(include_definitions=include_definitions)
    )


@_ADOPT_APP.command(name="scaffold", help="Generate pgdorm models + AdoptionMap.")
def _cmd_adopt_scaffold(
    *,
    mode: Annotated[
        ScaffoldMode, Parameter(help="Scaffolding mode (default: assimilate).")
    ] = ScaffoldMode.ASSIMILATE,
    type_table: Annotated[
        tuple[str, ...],
        Parameter(
            name="--type-table",
            negative="",
            help="Legacy lookup table to scaffold as a pg.TypeTable subclass (repeatable).",
        ),
    ] = (),
    strip_prefix: Annotated[
        tuple[str, ...],
        Parameter(
            name="--strip-prefix",
            negative="",
            help="Strip a legacy table-name prefix before singularizing (repeatable, e.g. auth_).",
        ),
    ] = (),
    assimilate_enums: Annotated[
        bool,
        Parameter(
            negative="",
            help="Promote native PostgreSQL ENUM types into pg.TypeTable lookup tables.",
        ),
    ] = False,
    modernize: Annotated[
        bool,
        Parameter(
            negative="",
            help="Upgrade legacy UUID PK defaults (gen_random_uuid/uuid_generate_v4) "
            "to pg.uuidv7().",
        ),
    ] = False,
    surrogate_pk: Annotated[
        SurrogatePkType,
        Parameter(
            help="Surrogate PK type for tables lacking a compliant <table_name>_id key "
            "(default: bigint)."
        ),
    ] = SurrogatePkType.BIGINT,
    out: Annotated[
        str | None,
        Parameter(
            help="Output Python file path (or directory, writing <dir>/models.py); default: stdout."
        ),
    ] = None,
    db: Annotated[DbOptions, Parameter(name="*")] = DbOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=db.to_common(),
        cmd=ScaffoldCmd(
            mode=mode,
            type_tables=type_table,
            strip_prefixes=strip_prefix,
            assimilate_enums=assimilate_enums,
            modernize=modernize,
            surrogate_pk=surrogate_pk,
            out=Path(out) if out is not None else None,
            out_is_dir=out is not None and out.endswith(("/", os.sep)),
        ),
    )


@_ADOPT_APP.command(name="plan", help="Validate AdoptionMap and dry-run plan + impacts.")
def _cmd_adopt_plan(
    *,
    adoption: _AdoptionOpt = None,
    title: Annotated[
        str, Parameter(help="Human title for the planned adoption migration (default: assimilate).")
    ] = "assimilate",
    output_format: Annotated[
        AdoptOutputFormat,
        Parameter(
            name="--format", help="Output format for the plan and impact report (default: text)."
        ),
    ] = AdoptOutputFormat.TEXT,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=AdoptPlanCmd(adoption=adoption, title=title, output_format=output_format),
    )


@_ADOPT_APP.command(
    name="apply", help="Validate AdoptionMap, plan assimilation, and apply to PostgreSQL."
)
def _cmd_adopt_apply(
    *,
    adoption: _AdoptionOpt = None,
    title: Annotated[
        str, Parameter(help="Human title for the applied adoption migration (default: assimilate).")
    ] = "assimilate",
    dry_run: Annotated[
        bool,
        Parameter(negative="", help="Print the planned SQL statements without executing them."),
    ] = False,
    allow_destructive: _AllowDestructive = False,
    allow_breaking: _AllowBreaking = False,
    allow_unmapped_drops: Annotated[
        bool,
        Parameter(negative="", help="Permit dropping unmapped tables or columns during adoption."),
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = AppOptions(),
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=AdoptApplyCmd(
            adoption=adoption,
            title=title,
            dry_run=dry_run,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            allow_unmapped_drops=allow_unmapped_drops,
        ),
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SqlCovOptions:
    dsn: Annotated[
        str | None,
        Parameter(
            group=_CONN_GROUP,
            help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn).",
        ),
    ] = None
    config: Annotated[
        Path | None,
        Parameter(group=_CONN_GROUP, help="Path to pyproject.toml containing [tool.pgdorm]."),
    ] = None
    as_json: Annotated[
        bool, Parameter(name="--json", negative="", group=_CONN_GROUP, help="Emit JSON output.")
    ] = False
    listen: Annotated[
        str,
        Parameter(help="Loopback address HOST:PORT for the proxy (default: 127.0.0.1:0)."),
    ] = "127.0.0.1:0"
    report: Annotated[
        tuple[str, ...],
        Parameter(
            name="--report",
            negative="",
            help=(
                "Repeatable report spec: 'term', 'term-missing' (default), 'json:<path>', "
                "'lcov:<path>', 'cobertura:<path>', 'codequality:<path>', or 'probes:<path>'."
            ),
        ),
    ] = ()
    fail_under: Annotated[
        float | None,
        Parameter(help="Exit non-zero if SQL branch coverage is below MIN (0..100)."),
    ] = None
    fail_on_probe_error: Annotated[
        bool,
        Parameter(negative="", help="Exit non-zero if any SQL coverage probe errored."),
    ] = False
    fail_on_unprobeable: Annotated[
        bool,
        Parameter(negative="", help="Exit non-zero if any observed query was unprobeable."),
    ] = False
    include_pg_catalog: Annotated[
        bool,
        Parameter(
            negative="",
            help="Include pg_catalog / information_schema driver queries in the report.",
        ),
    ] = False
    capture_probe_sql: Annotated[
        bool,
        Parameter(
            negative="",
            help="Retain compiled probe SQL in JSON output (auto-enabled for probes:<path>).",
        ),
    ] = False
    base_dir: Annotated[
        Path | None,
        Parameter(help="Base directory for repo-relative POSIX paths in reports."),
    ] = None
    source_map: Annotated[
        Path | None,
        Parameter(help="Optional JSON source map attributing external SQL to source files."),
    ] = None
    dsn_env: Annotated[
        tuple[str, ...],
        Parameter(
            name="--dsn-env",
            negative="",
            help="Environment variable(s) set to the proxy DSN in wrapped child processes.",
        ),
    ] = ()

    def to_common(self) -> CommonOptions:
        return CommonOptions(dsn=self.dsn, config=self.config, as_json=self.as_json)

    def to_cmd(self, command: tuple[str, ...]) -> SqlCovCmd:
        return SqlCovCmd(
            listen=self.listen,
            reports=self.report,
            fail_under=self.fail_under,
            fail_on_probe_error=self.fail_on_probe_error,
            fail_on_unprobeable=self.fail_on_unprobeable,
            include_pg_catalog=self.include_pg_catalog,
            capture_probe_sql=self.capture_probe_sql,
            base_dir=self.base_dir,
            source_map=self.source_map,
            dsn_envs=self.dsn_env or ("DATABASE_URL",),
            command=command,
        )


@_APP.command(
    name="sql-cov",
    group=_CORE_GROUP,
    help="Run a local PG v3 wire proxy to measure structural SQL AST branch coverage.",
)
def _cmd_sql_cov(
    command: Annotated[
        tuple[str, ...],
        Parameter(
            allow_leading_hyphen=True,
            help="Optional command after `--` to run with DATABASE_URL/PGHOST/PGPORT set.",
        ),
    ] = (),
    /,
    *,
    options: Annotated[SqlCovOptions, Parameter(name="*")] = SqlCovOptions(),
) -> ParsedCli:
    return ParsedCli(common=options.to_common(), cmd=options.to_cmd(command))


def parse_cli_args(raw_argv: Sequence[str]) -> ParsedCli | None:
    res: object = _APP(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, ParsedCli)
    return res
