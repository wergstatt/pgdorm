"""CLI argument parser producing typed `ParsedCli` dataclasses without eager `cyclopts` imports."""

from collections.abc import Sequence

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
    SquashCmd,
    StatusCmd,
    SyncCmd,
    UpgradeCmd,
)

CLI_HELP_TEXT = """\
Usage: pgdorm <command> [options]

Commands:
  init                Scaffold a runnable pgdorm project
  doctor              Verify PostgreSQL 18+ connectivity and server settings
  plan                Preview declarative schema changes against live PostgreSQL
  sync                Apply declarative schema changes to live PostgreSQL
  status              Show ledger status and drift summary
  drift               Exit 2 if live PostgreSQL schema drifted from models
  baseline            Record current live PostgreSQL schema as a baseline
  adopt               Adopt existing Alembic or Django schema into _pgdorm
  migration new       Create an empty versioned migration file
  migration render    Generate a typed Python migration file
  migration upgrade   Apply pending versioned migrations
  migration history   List applied migrations and adopted legacy provenance
  migration rebase    Re-version unapplied migration files past an applied head
  migration squash    Collapse a prefix of migration files into one file
  skills install      Install bundled pgdorm-* Agent Skills
"""

HELP_TEXT = CLI_HELP_TEXT


class _RawFlags:
    __slots__ = (
        "after",
        "allow_breaking",
        "allow_destructive",
        "allow_drift",
        "allow_empty",
        "app",
        "as_of",
        "check",
        "config",
        "dirs",
        "dry_run",
        "dsn",
        "force",
        "from_alembic",
        "from_django",
        "from_empty",
        "ignores",
        "json_output",
        "no_rename",
        "offline",
        "package",
        "pool_mode",
        "prepared_statements",
        "project_dir",
        "rename_tables",
        "renames",
        "render_initial",
        "revs",
        "schemas_raw",
        "sql",
        "target",
        "through",
        "title",
        "var_name",
        "version_table",
        "version_table_schema",
        "write_probe",
    )

    def __init__(self) -> None:
        self.app: str | None = None
        self.dsn: str | None = None
        self.config: str = "pyproject.toml"
        self.pool_mode: str | None = None
        self.json_output: bool = False
        self.prepared_statements: bool = True
        self.schemas_raw: list[str] = []
        self.ignores: list[str] = []
        self.dirs: list[str] = []
        self.revs: list[str] = []
        self.renames: list[str] = []
        self.rename_tables: list[str] = []
        self.from_alembic: str | bool = False
        self.from_django: bool = False
        self.write_probe: bool = False
        self.allow_destructive: bool = False
        self.allow_breaking: bool = False
        self.allow_drift: bool = False
        self.offline: bool = False
        self.render_initial: bool = False
        self.from_empty: bool = False
        self.allow_empty: bool = False
        self.no_rename: bool = False
        self.dry_run: bool = False
        self.check: bool = False
        self.sql: bool = False
        self.force: bool = False
        self.target: str | None = None
        self.package: str | None = None
        self.project_dir: str | None = None
        self.title: str | None = None
        self.as_of: str | None = None
        self.version_table: str | None = None
        self.version_table_schema: str | None = None
        self.var_name: str | None = None
        self.after: str | None = None
        self.through: str | None = None


_BOOL_FLAGS: dict[str, str] = {
    "--json": "json_output",
    "--from-django": "from_django",
    "--write-probe": "write_probe",
    "--allow-destructive": "allow_destructive",
    "--allow-breaking": "allow_breaking",
    "--allow-drift": "allow_drift",
    "--offline": "offline",
    "--render-initial": "render_initial",
    "--from-empty": "from_empty",
    "--allow-empty": "allow_empty",
    "--no-rename": "no_rename",
    "--dry-run": "dry_run",
    "--check": "check",
    "--sql": "sql",
    "--force": "force",
}
_STR_FLAGS: dict[str, str] = {
    "--app": "app",
    "--dsn": "dsn",
    "--config": "config",
    "--pool-mode": "pool_mode",
    "--target": "target",
    "--to": "target",
    "--package": "package",
    "--project-dir": "project_dir",
    "--title": "title",
    "--as-of": "as_of",
    "--version-table": "version_table",
    "--version-table-schema": "version_table_schema",
    "--var-name": "var_name",
    "--after": "after",
    "--through": "through",
}
_LIST_FLAGS: dict[str, str] = {
    "--schema": "schemas_raw",
    "--ignore-table": "ignores",
    "--dir": "dirs",
    "--rev": "revs",
    "--rename": "renames",
    "--rename-table": "rename_tables",
}


def _split_schemas(raw_items: Sequence[str]) -> tuple[str, ...]:
    seen: list[str] = []
    for raw in raw_items:
        for part in raw.split(","):
            clean = part.strip()
            if clean and clean not in seen:
                seen.append(clean)
    return tuple(seen)


def _consume_value(args: list[str], idx: int, flag: str, eq_val: str | None) -> tuple[str, int]:
    if eq_val is not None:
        return eq_val, idx + 1
    if idx + 1 >= len(args):
        raise ValueError(f"Option {flag} requires a value")
    return args[idx + 1], idx + 2


def _parse_from_alembic(args: list[str], idx: int, eq_val: str | None) -> tuple[str | bool, int]:
    if eq_val is not None:
        return eq_val, idx + 1
    if idx + 1 < len(args) and not args[idx + 1].startswith("-"):
        return args[idx + 1], idx + 2
    return True, idx + 1


def _parse_flags(args: list[str]) -> tuple[_RawFlags, CommonOptions]:
    fl = _RawFlags()
    list_targets: dict[str, list[str]] = {
        "--schema": fl.schemas_raw,
        "--ignore-table": fl.ignores,
        "--dir": fl.dirs,
        "--rev": fl.revs,
        "--rename": fl.renames,
        "--rename-table": fl.rename_tables,
    }
    i = 0
    n = len(args)
    while i < n:
        raw = args[i]
        tok, eq_val = raw.split("=", 1) if (raw.startswith("--") and "=" in raw) else (raw, None)
        if tok == "--no-prepared-statements":
            fl.prepared_statements = False
            i += 1
        elif tok == "--from-alembic":
            fl.from_alembic, i = _parse_from_alembic(args, i, eq_val)
        elif (b_attr := _BOOL_FLAGS.get(tok)) is not None:
            setattr(fl, b_attr, True)
            i += 1
        elif (s_attr := _STR_FLAGS.get(tok)) is not None:
            val, i = _consume_value(args, i, tok, eq_val)
            setattr(fl, s_attr, val)
        elif (target_list := list_targets.get(tok)) is not None:
            val, i = _consume_value(args, i, tok, eq_val)
            target_list.append(val)
        else:
            raise ValueError(f"Unknown CLI option: {tok}")

    schemas = _split_schemas(fl.schemas_raw)
    common = CommonOptions(
        app=fl.app,
        dsn=fl.dsn,
        config=fl.config,
        schema=schemas[0] if len(schemas) == 1 else None,
        schemas=schemas,
        pool_mode=fl.pool_mode,
        ignore_tables=frozenset(fl.ignores),
        json_output=fl.json_output,
        prepared_statements=fl.prepared_statements,
    )
    return fl, common


def parse_cli_args(argv: Sequence[str] | None = None) -> ParsedCli | None:
    """Parse CLI arguments into a typed `ParsedCli` (or None when `--help` is requested)."""
    args = list(argv or ())
    if not args or args[0] in ("-h", "--help"):
        return None
    head = args[0]
    rest = args[1:]
    if head in ("migration", "skills"):
        if not rest or rest[0] in ("-h", "--help") or "-h" in rest[1:] or "--help" in rest[1:]:
            return None
        fl, common = _parse_flags(rest[1:])
        return _build_nested_cmd(head, rest[0], fl, common)
    if "-h" in rest or "--help" in rest:
        return None
    fl, common = _parse_flags(rest)
    return _build_top_cmd(head, fl, common)


def _build_state_cmd(head: str, fl: _RawFlags) -> CliCommand:
    if head == "status":
        return StatusCmd()
    if head == "drift":
        return DriftCmd()
    if head == "baseline":
        return BaselineCmd(title=fl.title or "baseline", as_of=fl.as_of)
    if head == "adopt":
        return AdoptCmd(
            from_alembic=fl.from_alembic,
            from_django=fl.from_django,
            version_table=fl.version_table,
            version_table_schema=fl.version_table_schema,
            title=fl.title,
            render_initial=fl.render_initial,
            out_dir=fl.dirs[0] if fl.dirs else None,
        )
    raise ValueError(f"Unknown command: {head}")


def _build_top_cmd(head: str, fl: _RawFlags, common: CommonOptions) -> ParsedCli:
    online = not fl.offline
    cmd: CliCommand
    if head == "init":
        cmd = InitCmd(package=fl.package or "app", project_dir=fl.project_dir or ".")
    elif head == "doctor":
        cmd = DoctorCmd(write_probe=fl.write_probe)
    elif head == "plan":
        cmd = PlanCmd(title=fl.title or "migration", online=online, sql=fl.sql, check=fl.check)
    elif head == "sync":
        cmd = SyncCmd(
            title=fl.title or "sync",
            online=online,
            allow_destructive=fl.allow_destructive,
            allow_breaking=fl.allow_breaking,
            allow_drift=fl.allow_drift,
        )
    else:
        cmd = _build_state_cmd(head, fl)
    return ParsedCli(cmd=cmd, common=common)


def _build_migration_cmd(sub: str, fl: _RawFlags) -> CliCommand:
    online = not fl.offline
    first_dir = fl.dirs[0] if fl.dirs else None
    if sub == "new":
        return NewCmd(title=fl.title or "migration", out_dir=first_dir)
    if sub == "render":
        return RenderCmd(
            title=fl.title or "migration",
            var_name=fl.var_name,
            out_dir=first_dir,
            from_empty=fl.from_empty,
            offline=fl.offline,
            online=online,
            allow_empty=fl.allow_empty,
            no_rename=fl.no_rename,
            renames=tuple(fl.renames),
            rename_tables=tuple(fl.rename_tables),
        )
    if sub == "upgrade":
        return UpgradeCmd(
            migrations_dir=first_dir,
            target_version=fl.target,
            dry_run=fl.dry_run,
            check=fl.check,
            sql=fl.sql,
            online=online,
            allow_destructive=fl.allow_destructive,
            allow_breaking=fl.allow_breaking,
        )
    if sub == "history":
        return HistoryCmd()
    if sub == "rebase":
        return RebaseCmd(
            after=fl.after, migrations_dir=first_dir or "migrations", versions=tuple(fl.revs)
        )
    if sub == "squash":
        if not fl.through:
            raise ValueError("migration squash requires --through <version>")
        return SquashCmd(
            through=fl.through,
            title=fl.title or "squashed",
            migrations_dir=first_dir or "migrations",
            force=fl.force,
        )
    raise ValueError(f"Unknown migration subcommand: {sub}")


def _build_nested_cmd(head: str, sub: str, fl: _RawFlags, common: CommonOptions) -> ParsedCli:
    if head == "skills" and sub == "install":
        return ParsedCli(
            cmd=SkillsInstallCmd(dirs=tuple(fl.dirs), check=fl.check),
            common=common,
        )
    if head == "migration":
        return ParsedCli(cmd=_build_migration_cmd(sub, fl), common=common)
    raise ValueError(f"Unknown subcommand: {head} {sub}")
