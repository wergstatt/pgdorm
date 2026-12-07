import argparse
import importlib
import importlib.metadata
import os
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

from pgdorm.enums import PoolMode
from pgdorm.migrate._assimilate import AdoptionMap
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
    PyprojectConfig,
    RenderCmd,
    ScaffoldCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)
from pgdorm.migrate._plan import MigrationApp
from pgdorm.migrate.enums import AdoptOutputFormat, ScaffoldMode, SurrogatePkType


def normalize_schemas(raw: Sequence[str]) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for entry in raw:
        for part in entry.split(","):
            name = part.strip()
            if name:
                seen[name] = None
    return tuple(seen)


def load_pyproject_config(config_path: Path | None = None) -> PyprojectConfig:
    path = config_path or Path.cwd() / "pyproject.toml"
    if not path.is_file():
        return PyprojectConfig()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    tool = data.get("tool", {})
    raw = tool.get("pgdorm", {}) if isinstance(tool, dict) else {}
    if not isinstance(raw, dict):
        return PyprojectConfig()
    raw_app, raw_dsn = raw.get("app"), raw.get("dsn")
    raw_ign = raw.get("ignore_tables", ())
    ign = (
        tuple(str(x) for x in raw_ign)
        if isinstance(raw_ign, Sequence) and not isinstance(raw_ign, (str, bytes))
        else ()
    )
    return PyprojectConfig(
        app=str(raw_app) if raw_app else None,
        dsn=str(raw_dsn) if raw_dsn else None,
        ignore_tables=ign,
    )


def _import_attr[T](target: str, expected: type[T], *, kind: str, label: str) -> T:
    if ":" not in target:
        raise ValueError(f"Invalid {kind} target {target!r}: expected 'module.path:attr'")
    cwd = str(Path.cwd())
    if cwd not in sys.path:
        sys.path.insert(0, cwd)
    mod_name, attr_name = target.split(":", 1)
    obj = getattr(importlib.import_module(mod_name), attr_name)
    if not isinstance(obj, expected):
        raise TypeError(f"{target!r} resolved to {type(obj).__name__}, expected {label}")
    return obj


def import_migration_app(target: str) -> MigrationApp:
    return _import_attr(target, MigrationApp, kind="app", label="pgm.MigrationApp")


def import_adoption_map(target: str) -> AdoptionMap:
    return _import_attr(target, AdoptionMap, kind="adoption", label="pgm.AdoptionMap")


def _add_global_options(
    parser: argparse.ArgumentParser,
    *,
    suppress: bool = False,
    include_dir: bool = True,
) -> None:
    sup = argparse.SUPPRESS
    parser.add_argument(
        "--app",
        default=sup if suppress else None,
        help="Dotted Python target 'module:attr' pointing to a `pgm.MigrationApp` "
        "(default: [tool.pgdorm].app in pyproject.toml).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=sup if suppress else None,
        help="Path to pyproject.toml containing [tool.pgdorm].",
    )
    parser.add_argument(
        "--dsn",
        default=sup if suppress else None,
        help="PostgreSQL DSN (default: $DATABASE_URL or [tool.pgdorm].dsn).",
    )
    parser.add_argument(
        "--schema",
        dest="_sub_schemas" if suppress else "schemas",
        action="append",
        default=[],
        help="Target PostgreSQL schema (repeatable or comma-separated).",
    )
    if include_dir:
        parser.add_argument(
            "--dir",
            dest="migrations_dir",
            type=Path,
            default=sup if suppress else None,
            help="Override migrations directory.",
        )
    parser.add_argument(
        "--ignore-table",
        dest="_sub_ignore_tables" if suppress else "ignore_tables",
        action="append",
        default=[],
        help="Table name to leave untouched during introspection/diffing (repeatable).",
    )
    parser.add_argument(
        "--pool-mode",
        choices=("direct", "transaction"),
        default=sup if suppress else "direct",
        help="Connection pool mode (use 'transaction' for PgBouncer).",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=sup if suppress else False,
        help="Emit JSON output.",
    )


def _add_assimilation_subcommands(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
    parents: list[argparse.ArgumentParser],
) -> None:
    p_as = sub.add_parser(
        "audit-schema",
        parents=parents,
        help="Audit a PostgreSQL schema for assimilation readiness.",
    )
    p_as.add_argument(
        "--no-definitions",
        dest="include_definitions",
        action="store_false",
        default=True,
        help="Omit live SQL definitions for unmanaged views, triggers, and routines in JSON.",
    )

    p_scaf = sub.add_parser(
        "scaffold",
        parents=parents,
        help="Generate pgdorm models + AdoptionMap.",
    )
    p_scaf.add_argument(
        "--mode",
        choices=("assimilate",),
        default="assimilate",
        help="Scaffolding mode (default: assimilate).",
    )
    p_scaf.add_argument(
        "--type-table",
        dest="type_tables",
        action="append",
        default=[],
        help="Legacy lookup table to scaffold as a pg.TypeTable subclass (repeatable).",
    )
    p_scaf.add_argument(
        "--strip-prefix",
        dest="strip_prefixes",
        action="append",
        default=[],
        help="Strip a legacy table-name prefix before singularizing (repeatable, e.g. auth_).",
    )
    p_scaf.add_argument(
        "--assimilate-enums",
        dest="assimilate_enums",
        action="store_true",
        default=False,
        help="Promote native PostgreSQL ENUM types into pg.TypeTable lookup tables.",
    )
    p_scaf.add_argument(
        "--modernize",
        action="store_true",
        help="Upgrade legacy UUID PK defaults (gen_random_uuid/uuid_generate_v4) to pg.uuidv7().",
    )
    p_scaf.add_argument(
        "--surrogate-pk",
        choices=("bigint", "uuidv7"),
        default="bigint",
        help=(
            "Surrogate PK type for tables lacking a compliant <table_name>_id key "
            "(default: bigint)."
        ),
    )
    p_scaf.add_argument(
        "--out",
        metavar="FILE.py",
        default=None,
        help="Output Python file path (or directory, writing <dir>/models.py); default: stdout.",
    )

    p_adopt = sub.add_parser(
        "adopt-plan",
        parents=parents,
        help="Validate AdoptionMap and dry-run plan + impacts.",
    )
    p_adopt.add_argument(
        "--adoption",
        default=None,
        help=(
            "Dotted Python target 'module:attr' for AdoptionMap "
            "(default: <app_module>:ADOPTION_MAP)."
        ),
    )
    p_adopt.add_argument(
        "--title",
        default="assimilate",
        help="Human title for the planned adoption migration (default: assimilate).",
    )
    p_adopt.add_argument(
        "--format",
        dest="output_format",
        choices=("text", "json", "sql"),
        default="text",
        help="Output format for the plan and impact report (default: text).",
    )
    p_apply = sub.add_parser(
        "adopt-apply",
        parents=parents,
        help="Validate AdoptionMap, plan assimilation, and apply to PostgreSQL.",
    )
    p_apply.add_argument(
        "--adoption",
        default=None,
        help=(
            "Dotted Python target 'module:attr' for AdoptionMap "
            "(default: <app_module>:ADOPTION_MAP)."
        ),
    )
    p_apply.add_argument(
        "--title",
        default="assimilate",
        help="Human title for the applied adoption migration (default: assimilate).",
    )
    p_apply.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned SQL statements without executing them.",
    )
    p_apply.add_argument(
        "--allow-destructive",
        action="store_true",
        help="Permit DESTRUCTIVE operations (DROP TABLE, DROP COLUMN, etc.).",
    )
    p_apply.add_argument(
        "--allow-breaking",
        action="store_true",
        help="Permit BREAKING operations (type narrowing, unsafe rewrites).",
    )
    p_apply.add_argument(
        "--allow-unmapped-drops",
        action="store_true",
        help="Permit dropping unmapped tables or columns during adoption.",
    )


def _pgdorm_version() -> str:
    try:
        return importlib.metadata.version("pgdorm")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover - uninstalled source tree
        return "0.0.0+dev"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pgdorm",
        description="PostgreSQL self-hosted (_pgdorm) migration CLI for pgdorm.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {_pgdorm_version()}",
    )
    _add_global_options(parser, suppress=False, include_dir=True)

    sub_globals = argparse.ArgumentParser(add_help=False)
    _add_global_options(sub_globals, suppress=True, include_dir=True)
    init_globals = argparse.ArgumentParser(add_help=False)
    _add_global_options(init_globals, suppress=True, include_dir=False)
    parents = [sub_globals]

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser(
        "status",
        parents=parents,
        help="Show latest applied migration, drift, and pending op count.",
    )

    p_plan = sub.add_parser(
        "plan",
        parents=parents,
        help="Dry-run schema diff and print PostgreSQL compiled steps.",
    )
    p_plan.add_argument("--title", default="plan")
    p_plan.add_argument(
        "--offline",
        action="store_true",
        help="Replay app.migrations in memory instead of connecting to PostgreSQL.",
    )

    p_sync = sub.add_parser(
        "sync",
        parents=parents,
        help="Zero-file declarative sync encoded directly in _pgdorm.",
    )
    p_sync.add_argument("--title", required=True, help="Human title for the migration.")
    p_sync.add_argument("--allow-destructive", action="store_true")
    p_sync.add_argument("--allow-breaking", action="store_true")
    p_sync.add_argument("--allow-drift", action="store_true")

    p_up = sub.add_parser(
        "upgrade",
        parents=parents,
        help="Apply code-defined `pgm.Migration` values.",
    )
    p_up.add_argument("--allow-destructive", action="store_true")
    p_up.add_argument("--allow-breaking", action="store_true")
    p_up.add_argument("--allow-newer-migrations", action="store_true")

    p_osync = sub.add_parser(
        "objects-sync",
        parents=parents,
        help="Sync canonical SQL object mirror to disk.",
    )
    p_osync.add_argument("--no-prune", dest="prune", action="store_false", default=True)
    sub.add_parser(
        "objects-check",
        parents=parents,
        help="Check canonical SQL object mirror against live catalog.",
    )

    sub.add_parser(
        "drift",
        parents=parents,
        help=(
            "Compare last recorded _pgdorm snapshot against live pg_catalog "
            "(exit 2 on drift, 3 if no baseline; use 'plan' to compare against models)."
        ),
    )

    p_base = sub.add_parser(
        "baseline",
        parents=parents,
        help="Adopt an existing schema into _pgdorm.",
    )
    p_base.add_argument("--title", default="baseline")
    p_base.add_argument(
        "--as-of",
        default=None,
        help="Optional existing Migration version in app.migrations to mark as the baseline point.",
    )

    sub.add_parser("history", parents=parents, help="Print DB-stored migration history.")

    p_ren = sub.add_parser(
        "render",
        parents=parents,
        help="Render a `pgm.Migration` Python value from current diff.",
    )
    p_ren.add_argument("--title", required=True, help="Human title for the rendered migration.")
    p_ren.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Optional directory to write `<version>_<slug>.py` into instead of stdout.",
    )
    p_ren.add_argument("--var-name", default=None)
    p_ren.add_argument(
        "--offline",
        action="store_true",
        help="Replay app.migrations in memory instead of connecting to PostgreSQL.",
    )
    p_ren.add_argument(
        "--rename",
        dest="renames",
        action="append",
        default=[],
        help="Emit rename_column instead of drop+add (format: table.old_col=new_col).",
    )
    p_ren.add_argument(
        "--rename-table",
        dest="rename_tables",
        action="append",
        default=[],
        help="Emit rename_table instead of drop+create (format: old_table=new_table).",
    )

    p_new = sub.add_parser(
        "new",
        parents=parents,
        help="Create an empty/data migration skeleton (no DB connection required).",
    )
    p_new.add_argument("--title", required=True, help="Human title for the new migration.")
    p_new.add_argument("--out-dir", type=Path, default=None)

    p_init = sub.add_parser(
        "init",
        parents=[init_globals],
        help="Scaffold a starter pgdorm project layout (no DB connection required).",
    )
    p_init.add_argument("--package", default="dorm", help="Python package name (default: dorm).")
    p_init.add_argument("--dir", dest="directory", type=Path, default=Path())

    p_doc = sub.add_parser(
        "doctor",
        parents=parents,
        help="Probe live PostgreSQL compatibility (works without --app).",
    )
    p_doc.add_argument(
        "--write-probe",
        action="store_true",
        help="Also exercise pg_temp, UNNEST, and RETURNING OLD/NEW inside a rolled-back tx.",
    )
    p_doc.add_argument(
        "--no-prepared-statements",
        dest="prepared_statements",
        action="store_false",
        default=True,
        help="Run probes with unnamed statements (for max_prepared_statements=0 proxies).",
    )
    _add_assimilation_subcommands(sub, parents)
    return parser


def _parse_pool_mode(val: str) -> PoolMode:
    return PoolMode.TRANSACTION if val == "transaction" else PoolMode.DIRECT


def _parse_scaffold_mode(val: str) -> ScaffoldMode:
    del val
    return ScaffoldMode.ASSIMILATE


def _parse_surrogate_pk(val: str) -> SurrogatePkType:
    return SurrogatePkType.UUIDV7 if val == "uuidv7" else SurrogatePkType.BIGINT


def _parse_adopt_format(val: str) -> AdoptOutputFormat:
    if val == "json":
        return AdoptOutputFormat.JSON
    if val == "sql":
        return AdoptOutputFormat.SQL
    return AdoptOutputFormat.TEXT


_CMD_PARSERS: frozendict[str, Callable[[argparse.Namespace], CliCmd]] = frozendict(
    {
        "status": lambda _ns: StatusCmd(),
        "plan": lambda ns: PlanCmd(title=str(ns.title), offline=bool(ns.offline)),
        "sync": lambda ns: SyncCmd(
            title=str(ns.title),
            allow_destructive=bool(ns.allow_destructive),
            allow_breaking=bool(ns.allow_breaking),
            allow_drift=bool(ns.allow_drift),
        ),
        "upgrade": lambda ns: UpgradeCmd(
            allow_destructive=bool(ns.allow_destructive),
            allow_breaking=bool(ns.allow_breaking),
            allow_newer_migrations=bool(ns.allow_newer_migrations),
        ),
        "objects-sync": lambda ns: ObjectsSyncCmd(prune=bool(ns.prune)),
        "objects-check": lambda _ns: ObjectsCheckCmd(),
        "drift": lambda _ns: DriftCmd(),
        "baseline": lambda ns: BaselineCmd(
            title=str(ns.title),
            as_of=str(ns.as_of) if ns.as_of is not None else None,
        ),
        "history": lambda _ns: HistoryCmd(),
        "render": lambda ns: RenderCmd(
            title=str(ns.title),
            out_dir=ns.out_dir if isinstance(ns.out_dir, Path) else None,
            var_name=str(ns.var_name) if ns.var_name is not None else None,
            offline=bool(ns.offline),
            renames=tuple(str(x) for x in ns.renames),
            rename_tables=tuple(str(x) for x in ns.rename_tables),
        ),
        "new": lambda ns: NewCmd(
            title=str(ns.title),
            out_dir=ns.out_dir if isinstance(ns.out_dir, Path) else None,
        ),
        "init": lambda ns: InitCmd(
            package=str(ns.package),
            directory=ns.directory if isinstance(ns.directory, Path) else Path(),
        ),
        "doctor": lambda ns: DoctorCmd(
            write_probe=bool(ns.write_probe),
            prepared_statements=bool(ns.prepared_statements),
        ),
        "audit-schema": lambda ns: AuditSchemaCmd(include_definitions=bool(ns.include_definitions)),
        "scaffold": lambda ns: ScaffoldCmd(
            mode=_parse_scaffold_mode(str(ns.mode)),
            type_tables=tuple(str(x) for x in ns.type_tables),
            strip_prefixes=tuple(str(x) for x in ns.strip_prefixes),
            assimilate_enums=bool(ns.assimilate_enums),
            modernize=bool(ns.modernize),
            surrogate_pk=_parse_surrogate_pk(str(ns.surrogate_pk)),
            out=Path(str(ns.out)) if ns.out is not None else None,
            out_is_dir=isinstance(ns.out, str) and ns.out.endswith(("/", os.sep)),
        ),
        "adopt-plan": lambda ns: AdoptPlanCmd(
            adoption=str(ns.adoption) if ns.adoption is not None else None,
            title=str(ns.title),
            output_format=_parse_adopt_format(str(ns.output_format)),
        ),
        "adopt-apply": lambda ns: AdoptApplyCmd(
            adoption=str(ns.adoption) if ns.adoption is not None else None,
            title=str(ns.title),
            dry_run=bool(ns.dry_run),
            allow_destructive=bool(ns.allow_destructive),
            allow_breaking=bool(ns.allow_breaking),
            allow_unmapped_drops=bool(ns.allow_unmapped_drops),
        ),
    }
)


def parse_cli_args(raw_argv: Sequence[str]) -> tuple[CommonOptions, CliCmd]:
    ns = build_parser().parse_args(list(raw_argv))
    schemas = normalize_schemas(tuple(str(x) for x in (*ns.schemas, *ns._sub_schemas)))
    common = CommonOptions(
        app=str(ns.app) if ns.app is not None else None,
        config=ns.config if isinstance(ns.config, Path) else None,
        dsn=str(ns.dsn) if ns.dsn is not None else None,
        schema=schemas[0] if schemas else None,
        schemas=schemas,
        ignore_tables=tuple(str(x) for x in (*ns.ignore_tables, *ns._sub_ignore_tables)),
        pool_mode=_parse_pool_mode(str(ns.pool_mode)),
        as_json=bool(ns.as_json),
        migrations_dir=ns.migrations_dir if isinstance(ns.migrations_dir, Path) else None,
    )
    return common, _CMD_PARSERS[str(ns.command)](ns)
