"""Shared Cyclopts CLI option groups, parameter dataclasses, and version metadata."""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from cyclopts import Group, Parameter

from pgdorm.enums import PoolMode
from pgdorm.migrate._cli._config import normalize_schemas, pgdorm_version
from pgdorm.migrate._cli._types import CliCmd, CommonOptions

CONN_GROUP = Group("Connection & Project Options", sort_key=20)
CORE_GROUP = Group("Core Commands", sort_key=-20)
GROUPS_GROUP = Group("Command Groups", sort_key=-10)

__all__ = [
    "CONN_GROUP",
    "CORE_GROUP",
    "DEFAULT_APP_OPTIONS",
    "DEFAULT_DB_OPTIONS",
    "DEFAULT_RENDER_OPTIONS",
    "GROUPS_GROUP",
    "AllowBreaking",
    "AllowDestructive",
    "AppOptions",
    "DbOptions",
    "ParsedCli",
    "RenderOptions",
    "pgdorm_version",
]


@dataclass(frozen=True, kw_only=True, slots=True)
class ParsedCli:
    common: CommonOptions
    cmd: CliCmd


@dataclass(frozen=True, kw_only=True, slots=True)
class DbOptions:
    config: Annotated[
        Path | None,
        Parameter(group=CONN_GROUP, help="Path to pyproject.toml containing [tool.pgdorm]."),
    ] = None
    dsn: Annotated[
        str | None,
        Parameter(
            group=CONN_GROUP, help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn)."
        ),
    ] = None
    schema: Annotated[
        tuple[str, ...],
        Parameter(
            name="--schema",
            negative="",
            group=CONN_GROUP,
            help="Target PostgreSQL schema (repeatable or comma-separated).",
        ),
    ] = ()
    ignore_table: Annotated[
        tuple[str, ...],
        Parameter(
            name="--ignore-table",
            negative="",
            group=CONN_GROUP,
            help="Table name to leave untouched during introspection/diffing (repeatable).",
        ),
    ] = ()
    pool_mode: Annotated[
        PoolMode,
        Parameter(group=CONN_GROUP, help="Connection pool mode (use 'transaction' for PgBouncer)."),
    ] = PoolMode.DIRECT
    as_json: Annotated[
        bool, Parameter(name="--json", negative="", group=CONN_GROUP, help="Emit JSON output.")
    ] = False
    migrations_dir: Annotated[
        Path | None,
        Parameter(name="--dir", group=CONN_GROUP, help="Override migrations directory."),
    ] = None
    prepared_statements: Annotated[
        bool,
        Parameter(
            name=(),
            negative="--no-prepared-statements",
            group=CONN_GROUP,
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


DEFAULT_DB_OPTIONS = DbOptions()


@dataclass(frozen=True, kw_only=True, slots=True)
class AppOptions:
    app: Annotated[
        str | None,
        Parameter(
            group=CONN_GROUP,
            help="Dotted Python target 'module:attr' pointing to a `pgdm.MigrationApp` "
            "(default: [tool.pgdorm].app in pyproject.toml).",
        ),
    ] = None
    db: Annotated[DbOptions, Parameter(name="*")] = DEFAULT_DB_OPTIONS

    def to_common(self) -> CommonOptions:
        return self.db.to_common(app=self.app)


DEFAULT_APP_OPTIONS = AppOptions()


type AllowDestructive = Annotated[
    bool, Parameter(negative="", help="Permit DESTRUCTIVE operations.")
]
type AllowBreaking = Annotated[bool, Parameter(negative="", help="Permit BREAKING operations.")]


@dataclass(frozen=True, kw_only=True, slots=True)
class RenderOptions:
    no_rename: Annotated[
        bool,
        Parameter(
            name="--no-rename",
            negative="",
            help="Confirm DROP + ADD when rename candidates are detected.",
        ),
    ] = False
    allow_empty: Annotated[
        bool,
        Parameter(
            name="--allow-empty",
            negative="",
            help="Write an empty migration file even when no schema changes are detected.",
        ),
    ] = False
    from_empty: Annotated[
        bool,
        Parameter(
            negative="",
            help="Render an initial migration from an empty schema (no DB connection required).",
        ),
    ] = False
    offline: Annotated[
        bool,
        Parameter(
            negative="",
            help=(
                "Replay committed migrations offline instead of connecting to PostgreSQL "
                "(live DB remains preferred when PG expression canonicalization is needed)."
            ),
        ),
    ] = False


DEFAULT_RENDER_OPTIONS = RenderOptions()
