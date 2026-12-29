"""Lazy-loaded Typer 0.29+ application and argument parser for the `pgdorm` CLI."""

from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from pgdorm.migrate._cli._skills import _package_version
from pgdorm.migrate._cli._types import (
    AdoptCmd,
    BaselineCmd,
    CliCommand,
    CommonOptions,
    DoctorCmd,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    ParsedCli,
    PlanCmd,
    RebaseCmd,
    RenderCmd,
    SkillsInstallCmd,
    SqlCovExportCmd,
    SquashCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
    VerifyCmd,
)

_ALEMBIC_DEFAULT_SENTINEL = "__ALEMBIC_DEFAULT__"
_DEFAULT_CONFIG = Path("pyproject.toml")
_DEFAULT_PROJECT_DIR = Path()
_DEFAULT_MIGRATIONS_DIR = Path("migrations")

OptApp = Annotated[
    str | None, typer.Option("--app", help="MigrationApp target 'module.path:attr'.")
]
OptDsn = Annotated[str | None, typer.Option("--dsn", help="PostgreSQL connection DSN.")]
OptConfig = Annotated[Path, typer.Option("--config", help="Path to pyproject.toml.")]
OptSchema = Annotated[
    list[str] | None,
    typer.Option("--schema", help="Target schema(s); repeatable or comma-separated."),
]
OptPoolMode = Annotated[
    str | None, typer.Option("--pool-mode", help="Pool mode: direct or transaction.")
]
OptIgnoreTable = Annotated[
    list[str] | None,
    typer.Option("--ignore-table", help="Table name to ignore during diff/drift; repeatable."),
]
OptJson = Annotated[bool, typer.Option("--json", help="Emit machine-readable JSON output.")]
OptPrepared = Annotated[
    bool,
    typer.Option(
        "--prepared-statements/--no-prepared-statements",
        help="Toggle server-side prepared statements.",
    ),
]
OptOffline = Annotated[
    bool, typer.Option("--offline", help="Compile DDL offline or replay migrations without PG.")
]
OptDir = Annotated[Path | None, typer.Option("--dir", help="Migrations directory path.")]
OptAllowDestructive = Annotated[
    bool, typer.Option("--allow-destructive", help="Permit destructive DDL operations.")
]
OptAllowBreaking = Annotated[
    bool, typer.Option("--allow-breaking", help="Permit breaking DDL operations.")
]


class _ParseBox:
    __slots__ = ("parsed",)

    def __init__(self) -> None:
        self.parsed: ParsedCli | None = None


def _split_schemas(raw_items: Sequence[str] | None) -> tuple[str, ...]:
    if not raw_items:
        return ()
    seen: list[str] = []
    for raw in raw_items:
        for part in raw.split(","):
            clean = part.strip()
            if clean and clean not in seen:
                seen.append(clean)
    return tuple(seen)


def _make_common(
    *,
    app: str | None = None,
    dsn: str | None = None,
    config: Path = _DEFAULT_CONFIG,
    schema: Sequence[str] | None = None,
    pool_mode: str | None = None,
    ignore_table: Sequence[str] | None = None,
    json_output: bool = False,
    prepared_statements: bool = True,
) -> CommonOptions:
    schemas = _split_schemas(schema)
    return CommonOptions(
        app=app,
        dsn=dsn,
        config=config,
        schema=schemas[0] if len(schemas) == 1 else None,
        schemas=schemas,
        pool_mode=pool_mode,
        ignore_tables=frozenset(ignore_table or ()),
        json_output=json_output,
        prepared_statements=prepared_statements,
    )


def _store(ctx: typer.Context, cmd: CliCommand, common: CommonOptions) -> None:
    if isinstance(ctx.obj, _ParseBox):
        ctx.obj.parsed = ParsedCli(cmd=cmd, common=common)


def _normalize_adopt_argv(args: list[str]) -> list[str]:
    if not args or args[0] != "adopt":
        return args
    out: list[str] = ["adopt"]
    i = 1
    while i < len(args):
        tok = args[i]
        if tok == "--from-alembic":
            if i + 1 < len(args) and not args[i + 1].startswith("-"):
                out.append(f"--from-alembic={args[i + 1]}")
                i += 2
                continue
            out.append(f"--from-alembic={_ALEMBIC_DEFAULT_SENTINEL}")
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


_HELP_CTX: dict[str, object] = {"help_option_names": ["-h", "--help"]}

APP = typer.Typer(
    name="pgdorm",
    help="PostgreSQL 18+ typed migrations, drift gates, and operational CLI.",
    pretty_exceptions_show_locals=False,
    add_completion=True,
    context_settings=_HELP_CTX,
)
MIGRATION_APP = typer.Typer(
    name="migration",
    help="Versioned Python migration commands.",
    pretty_exceptions_show_locals=False,
    context_settings=_HELP_CTX,
)
SKILLS_APP = typer.Typer(
    name="skills",
    help="Manage bundled pgdorm-* Agent Skills.",
    pretty_exceptions_show_locals=False,
    context_settings=_HELP_CTX,
)
SQL_COV_APP = typer.Typer(
    name="sql-cov",
    help="Export SQL branch coverage artifacts and query manifests.",
    pretty_exceptions_show_locals=False,
    context_settings=_HELP_CTX,
)
APP.add_typer(MIGRATION_APP, name="migration")
APP.add_typer(SKILLS_APP, name="skills")
APP.add_typer(SQL_COV_APP, name="sql-cov")


@APP.callback(invoke_without_command=True)
def _root_callback(
    ctx: typer.Context,
    *,
    version: Annotated[
        bool, typer.Option("--version", "-V", help="Print installed pgdorm version and exit.")
    ] = False,
) -> None:
    if version:
        typer.echo(f"pgdorm {_package_version()}")
        raise typer.Exit(0)
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@MIGRATION_APP.callback(invoke_without_command=True)
def _migration_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@SKILLS_APP.callback(invoke_without_command=True)
def _skills_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@SQL_COV_APP.callback(invoke_without_command=True)
def _sql_cov_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


@APP.command("init")
def cmd_init(
    ctx: typer.Context,
    *,
    package: Annotated[str, typer.Option("--package", help="Python package name.")] = "app",
    project_dir: Annotated[
        Path, typer.Option("--project-dir", help="Target directory.")
    ] = _DEFAULT_PROJECT_DIR,
) -> None:
    """Scaffold a runnable pgdorm project."""
    _store(ctx, InitCmd(package=package, project_dir=project_dir), CommonOptions())


@APP.command("doctor")
def cmd_doctor(
    ctx: typer.Context,
    *,
    write_probe: Annotated[
        bool, typer.Option("--write-probe", help="Run rolled-back temp/UNNEST/RETURNING probe.")
    ] = False,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Verify PostgreSQL 18+ connectivity and server settings."""
    common = _make_common(
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, DoctorCmd(write_probe=write_probe), common)


@APP.command("plan")
def cmd_plan(
    ctx: typer.Context,
    *,
    title: Annotated[str, typer.Option("--title", help="Planned migration title.")] = "migration",
    offline: OptOffline = False,
    sql: Annotated[bool, typer.Option("--sql", help="Emit pure SQL statements.")] = False,
    check: Annotated[bool, typer.Option("--check", help="Exit 2 when changes exist.")] = False,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Preview declarative schema changes against live PostgreSQL."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, PlanCmd(title=title, online=not offline, sql=sql, check=check), common)


@APP.command("sync")
def cmd_sync(
    ctx: typer.Context,
    *,
    title: Annotated[str, typer.Option("--title", help="Sync title recorded in _pgdm.")] = "sync",
    offline: OptOffline = False,
    allow_destructive: OptAllowDestructive = False,
    allow_breaking: OptAllowBreaking = False,
    allow_drift: Annotated[
        bool, typer.Option("--allow-drift", help="Proceed despite live catalog drift.")
    ] = False,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Apply declarative schema changes to live PostgreSQL."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = SyncCmd(
        title=title,
        online=not offline,
        allow_destructive=allow_destructive,
        allow_breaking=allow_breaking,
        allow_drift=allow_drift,
    )
    _store(ctx, cmd, common)


@APP.command("status")
def cmd_status(
    ctx: typer.Context,
    *,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Show ledger status and drift summary."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, StatusCmd(), common)


@APP.command("drift")
def cmd_drift(
    ctx: typer.Context,
    *,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Exit 2 if live PostgreSQL schema drifted from models."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, DriftCmd(), common)


@APP.command("baseline")
def cmd_baseline(
    ctx: typer.Context,
    *,
    title: Annotated[str, typer.Option("--title", help="Baseline migration title.")] = "baseline",
    as_of: Annotated[
        str | None, typer.Option("--as-of", help="Existing migration version to baseline at.")
    ] = None,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Record current live PostgreSQL schema as a baseline."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, BaselineCmd(title=title, as_of=as_of), common)


@APP.command("adopt")
def cmd_adopt(
    ctx: typer.Context,
    *,
    from_alembic: Annotated[
        str | None,
        typer.Option("--from-alembic", help="Adopt from Alembic (optional versions dir)."),
    ] = None,
    from_django: Annotated[
        bool, typer.Option("--from-django", help="Adopt from Django django_migrations.")
    ] = False,
    version_table: Annotated[
        str | None, typer.Option("--version-table", help="Legacy version table name.")
    ] = None,
    version_table_schema: Annotated[
        str | None, typer.Option("--version-table-schema", help="Legacy version table schema.")
    ] = None,
    title: Annotated[str | None, typer.Option("--title", help="Baseline/initial title.")] = None,
    render_initial: Annotated[
        bool, typer.Option("--render-initial", help="Render canonical initial migration file.")
    ] = False,
    out_dir: OptDir = None,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Adopt existing Alembic or Django schema into _pgdm."""
    alembic_val: Path | bool = (
        False
        if from_alembic is None
        else (True if from_alembic == _ALEMBIC_DEFAULT_SENTINEL else Path(from_alembic))
    )
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = AdoptCmd(
        from_alembic=alembic_val,
        from_django=from_django,
        version_table=version_table,
        version_table_schema=version_table_schema,
        title=title,
        render_initial=render_initial,
        out_dir=out_dir,
    )
    _store(ctx, cmd, common)


@MIGRATION_APP.command("new")
def cmd_migration_new(
    ctx: typer.Context,
    *,
    title: Annotated[str, typer.Option("--title", help="Migration title.")] = "migration",
    out_dir: OptDir = None,
) -> None:
    """Create an empty versioned migration file."""
    _store(ctx, NewCmd(title=title, out_dir=out_dir), CommonOptions())


@MIGRATION_APP.command("render")
def cmd_migration_render(
    ctx: typer.Context,
    *,
    title: Annotated[str, typer.Option("--title", help="Migration title.")] = "migration",
    var_name: Annotated[
        str | None, typer.Option("--var-name", help="Python variable name for Migration.")
    ] = None,
    out_dir: OptDir = None,
    from_empty: Annotated[
        bool, typer.Option("--from-empty", help="Diff against an empty schema.")
    ] = False,
    offline: OptOffline = False,
    allow_empty: Annotated[
        bool, typer.Option("--allow-empty", help="Write a file even with 0 operations.")
    ] = False,
    no_rename: Annotated[
        bool, typer.Option("--no-rename", help="Disable heuristic rename hints.")
    ] = False,
    rename: Annotated[
        list[str] | None, typer.Option("--rename", help="Column rename table.old=new; repeatable.")
    ] = None,
    rename_table: Annotated[
        list[str] | None, typer.Option("--rename-table", help="Table rename old=new; repeatable.")
    ] = None,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Generate a typed Python migration file."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = RenderCmd(
        title=title,
        var_name=var_name,
        out_dir=out_dir,
        from_empty=from_empty,
        offline=offline,
        online=not offline,
        allow_empty=allow_empty,
        no_rename=no_rename,
        renames=tuple(rename or ()),
        rename_tables=tuple(rename_table or ()),
    )
    _store(ctx, cmd, common)


@MIGRATION_APP.command("upgrade")
def cmd_migration_upgrade(
    ctx: typer.Context,
    *,
    migrations_dir: OptDir = None,
    target_version: Annotated[
        str | None, typer.Option("--to", "--target", help="Stop after this migration version.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview pending upgrades without running DDL.")
    ] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Exit 2 if pending migrations exist (with --dry-run).")
    ] = False,
    sql: Annotated[
        bool, typer.Option("--sql", help="Emit reviewable SQL statements (with --dry-run).")
    ] = False,
    offline: OptOffline = False,
    allow_destructive: OptAllowDestructive = False,
    allow_breaking: OptAllowBreaking = False,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Apply pending versioned migrations."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = UpgradeCmd(
        migrations_dir=migrations_dir,
        target_version=target_version,
        dry_run=dry_run,
        check=check,
        sql=sql,
        online=not offline,
        allow_destructive=allow_destructive,
        allow_breaking=allow_breaking,
    )
    _store(ctx, cmd, common)


@MIGRATION_APP.command("history")
def cmd_migration_history(
    ctx: typer.Context,
    *,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """List applied migrations and adopted legacy provenance."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, HistoryCmd(), common)


@MIGRATION_APP.command("rebase")
def cmd_migration_rebase(
    ctx: typer.Context,
    *,
    after: Annotated[
        str | None, typer.Option("--after", help="Rebase offline past this version.")
    ] = None,
    migrations_dir: Annotated[
        Path, typer.Option("--dir", help="Migrations directory path.")
    ] = _DEFAULT_MIGRATIONS_DIR,
    rev: Annotated[
        list[str] | None, typer.Option("--rev", help="Specific revision(s) to rebase; repeatable.")
    ] = None,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Re-version unapplied migration files past an applied head."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = RebaseCmd(after=after, migrations_dir=migrations_dir, versions=tuple(rev or ()))
    _store(ctx, cmd, common)


@MIGRATION_APP.command("squash")
def cmd_migration_squash(
    ctx: typer.Context,
    *,
    through: Annotated[str, typer.Option("--through", help="Inclusive target version to squash.")],
    title: Annotated[str, typer.Option("--title", help="Squashed migration title.")] = "squashed",
    migrations_dir: Annotated[
        Path, typer.Option("--dir", help="Migrations directory path.")
    ] = _DEFAULT_MIGRATIONS_DIR,
    force: Annotated[
        bool, typer.Option("--force", help="Permit squashing live-applied VERSIONED entries.")
    ] = False,
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    ignore_table: OptIgnoreTable = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Collapse a prefix of migration files into one file."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        ignore_table=ignore_table,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    cmd = SquashCmd(through=through, title=title, migrations_dir=migrations_dir, force=force)
    _store(ctx, cmd, common)


@MIGRATION_APP.command("verify")
def cmd_migration_verify(
    ctx: typer.Context,
    *,
    against: Annotated[
        Path,
        typer.Option(
            "--against",
            help="Path to query manifest or SqlCoverageReport JSON to verify via PG Describe.",
        ),
    ],
    app: OptApp = None,
    dsn: OptDsn = None,
    config: OptConfig = _DEFAULT_CONFIG,
    schema: OptSchema = None,
    pool_mode: OptPoolMode = None,
    json_output: OptJson = False,
    prepared_statements: OptPrepared = True,
) -> None:
    """Verify a query manifest against PostgreSQL using zero-execution Describe."""
    common = _make_common(
        app=app,
        dsn=dsn,
        config=config,
        schema=schema,
        pool_mode=pool_mode,
        json_output=json_output,
        prepared_statements=prepared_statements,
    )
    _store(ctx, VerifyCmd(against=against), common)


@SQL_COV_APP.command("export")
def cmd_sql_cov_export(
    ctx: typer.Context,
    *,
    input_path: Annotated[
        Path, typer.Option("--input", "-i", help="Path to SqlCoverageReport JSON file.")
    ],
    fmt: Annotated[
        str,
        typer.Option(
            "--format",
            "-f",
            help="Output format: manifest, lcov, cobertura, codequality, probes, or term.",
        ),
    ] = "manifest",
    out_path: Annotated[
        Path | None, typer.Option("--output", "-o", help="Destination file path (defaults stdout).")
    ] = None,
    base_dir: Annotated[
        Path | None, typer.Option("--base-dir", help="Base directory for relative paths.")
    ] = None,
) -> None:
    """Export a SQL coverage JSON report into a query manifest or CI report format."""
    _store(
        ctx,
        SqlCovExportCmd(input_path=input_path, fmt=fmt, out_path=out_path, base_dir=base_dir),
        CommonOptions(),
    )


@SKILLS_APP.command("install")
def cmd_skills_install(
    ctx: typer.Context,
    *,
    dirs: Annotated[
        list[Path] | None, typer.Option("--dir", help="Target skills directory; repeatable.")
    ] = None,
    check: Annotated[
        bool, typer.Option("--check", help="Exit 2 if bundled skills are missing or drifted.")
    ] = False,
    json_output: OptJson = False,
) -> None:
    """Install bundled pgdorm-* Agent Skills."""
    _store(
        ctx,
        SkillsInstallCmd(dirs=tuple(dirs or ()), check=check),
        CommonOptions(json_output=json_output),
    )


def parse_with_typer(argv: Sequence[str]) -> tuple[ParsedCli | None, int]:
    """Parse CLI arguments via Typer, trapping `SystemExit` into `(parsed, exit_code)`."""
    box = _ParseBox()
    cmd = typer.main.get_command(APP)
    rc = 0
    try:
        cmd.main(
            args=_normalize_adopt_argv(list(argv)),
            prog_name="pgdorm",
            standalone_mode=True,
            obj=box,
        )
    except SystemExit as exc:
        rc = exc.code if isinstance(exc.code, int) else 1
    return box.parsed, rc
