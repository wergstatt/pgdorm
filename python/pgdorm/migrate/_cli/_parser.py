from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

from cyclopts import App, Parameter

from pgdorm.migrate._cli._parser_opts import (
    CORE_GROUP,
    DEFAULT_APP_OPTIONS,
    DEFAULT_DB_OPTIONS,
    DEFAULT_RENDER_OPTIONS,
    GROUPS_GROUP,
    AllowBreaking,
    AllowDestructive,
    AppOptions,
    DbOptions,
    ParsedCli,
    RenderOptions,
    pgdorm_version,
)
from pgdorm.migrate._cli._types import (
    AdoptCmd,
    BaselineCmd,
    CommonOptions,
    DoctorCmd,
    DriftCmd,
    HistoryCmd,
    InitCmd,
    NewCmd,
    PlanCmd,
    RebaseCmd,
    RenderCmd,
    SkillsInstallCmd,
    SquashCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)

_APP = App(
    name="pgdorm",
    help="PostgreSQL self-hosted (_pgdorm) migration CLI for pgdorm.",
    version=f"pgdorm {pgdorm_version()}",
    version_flags=("-V", "--version"),
)
_MIGRATION_APP = App(
    name="migration",
    help="Versioned migration authoring, upgrades, and history.",
    group=GROUPS_GROUP,
)
_APP.command(_MIGRATION_APP)
_SKILLS_APP = App(
    name="skills",
    help="Install or verify version-pinned pgdorm Agent Skills (SKILL.md).",
    group=GROUPS_GROUP,
)
_APP.command(_SKILLS_APP)


@_APP.command(
    name="init",
    group=CORE_GROUP,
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
    group=CORE_GROUP,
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
    db: Annotated[DbOptions, Parameter(name="*")] = DEFAULT_DB_OPTIONS,
) -> ParsedCli:
    return ParsedCli(common=db.to_common(), cmd=DoctorCmd(write_probe=write_probe))


@_APP.command(
    name="status",
    group=CORE_GROUP,
    help="Show latest applied migration, drift, and pending op count.",
)
def _cmd_status(
    *, opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=StatusCmd())


@_APP.command(
    name="drift",
    group=CORE_GROUP,
    help="Compare last recorded _pgdorm snapshot hash against live pg_catalog "
    "(exit 2 on drift, 3 if no baseline; use 'plan' to compare against models).",
)
def _cmd_drift(
    *, opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=DriftCmd())


@_APP.command(
    name="plan", group=CORE_GROUP, help="Dry-run schema diff and print PostgreSQL compiled steps."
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
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=PlanCmd(title=title, check=check, as_sql=as_sql))


@_APP.command(
    name="sync", group=CORE_GROUP, help="Zero-file declarative sync encoded directly in _pgdorm."
)
def _cmd_sync(
    *,
    title: Annotated[str, Parameter(help="Human title for the migration.")],
    allow_destructive: AllowDestructive = False,
    allow_breaking: AllowBreaking = False,
    allow_drift: Annotated[
        bool, Parameter(negative="", help="Proceed despite live catalog drift.")
    ] = False,
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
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


@_APP.command(name="baseline", group=CORE_GROUP, help="Adopt an existing schema into _pgdorm.")
def _cmd_baseline(
    *,
    title: Annotated[str, Parameter(help="Human title for the baseline entry.")] = "baseline",
    as_of: Annotated[
        str | None,
        Parameter(
            help="Optional existing Migration version in app.migrations to mark as the baseline."
        ),
    ] = None,
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
) -> ParsedCli:
    return ParsedCli(common=opts.to_common(), cmd=BaselineCmd(title=title, as_of=as_of))


@_APP.command(
    name="adopt",
    group=CORE_GROUP,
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
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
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
    flags: Annotated[RenderOptions, Parameter(name="*")] = DEFAULT_RENDER_OPTIONS,
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=RenderCmd(
            title=title,
            out_dir=opts.db.migrations_dir,
            var_name=var_name,
            renames=rename,
            rename_tables=rename_table,
            no_rename=flags.no_rename,
            allow_empty=flags.allow_empty,
            from_empty=flags.from_empty,
            offline=flags.offline,
        ),
    )


@_MIGRATION_APP.command(name="upgrade", help="Apply code-defined `pgdm.Migration` values.")
def _cmd_migration_upgrade(
    *,
    allow_destructive: AllowDestructive = False,
    allow_breaking: AllowBreaking = False,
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
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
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
    *, opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS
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
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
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
    opts: Annotated[AppOptions, Parameter(name="*")] = DEFAULT_APP_OPTIONS,
) -> ParsedCli:
    return ParsedCli(
        common=opts.to_common(),
        cmd=SquashCmd(through=through, title=title, force=force),
    )


@_SKILLS_APP.command(
    name="install",
    help="Install version-pinned pgdorm-* Agent Skills into .agents/skills and .claude/skills.",
)
def _cmd_skills_install(
    *,
    dirs: Annotated[
        tuple[Path, ...],
        Parameter(
            name="--dir",
            negative="",
            help=(
                "Target skills directory (repeatable; defaults to "
                ".agents/skills and .claude/skills)."
            ),
        ),
    ] = (),
    check: Annotated[
        bool,
        Parameter(
            negative="",
            help=(
                "Exit 2 if any bundled pgdorm-* skill is missing or drifted without writing files."
            ),
        ),
    ] = False,
    as_json: Annotated[
        bool,
        Parameter(name="--json", negative="", help="Emit JSON output."),
    ] = False,
) -> ParsedCli:
    return ParsedCli(
        common=CommonOptions(as_json=as_json),
        cmd=SkillsInstallCmd(dirs=dirs, check=check),
    )


def parse_cli_args(raw_argv: Sequence[str]) -> ParsedCli | None:
    res: object = _APP(list(raw_argv), result_action="return_value")
    assert res is None or isinstance(res, ParsedCli)
    return res
