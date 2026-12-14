import asyncio
import json
import os
import sys
from collections.abc import Sequence
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._catalog import MigrationError
from pgdorm.migrate._cli._commands import (
    run_app_command,
    run_init_command,
    run_new_command,
)
from pgdorm.migrate._cli._config import import_migration_app, load_pyproject_config
from pgdorm.migrate._cli._format import format_pg_error
from pgdorm.migrate._cli._types import (
    AppCmd,
    AppContext,
    CliCmd,
    CmdResult,
    CommonOptions,
    DoctorCmd,
    InitCmd,
    NewCmd,
    PyprojectConfig,
    StandaloneCmd,
)
from pgdorm.migrate._plan import MigrationApp
from pgdorm.runtime import Pool, doctor
lazy from pgdorm.migrate._cli._parser import parse_cli_args


def _effective_ignore_tables(
    app: MigrationApp, common: CommonOptions, cfg: PyprojectConfig
) -> frozenset[str]:
    return app.ignore_tables | frozenset(cfg.ignore_tables) | frozenset(common.ignore_tables)


def _effective_schemas(app: MigrationApp, common: CommonOptions) -> tuple[str, ...]:
    if len(common.schemas) > 1:  # pragma: no cover - explicit multi-schema CLI override
        return common.schemas
    return tuple(app.schemas)


def _resolve_dsn(common: CommonOptions, cfg: PyprojectConfig) -> str | None:
    if raw := (common.dsn or os.environ.get("DATABASE_URL") or cfg.dsn):
        return raw
    print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
    return None


async def _run_doctor(common: CommonOptions, cmd: DoctorCmd, dsn: str) -> int:
    async with await Pool.connect(
        dsn,
        max_size=2,
        search_path=common.schema,
        pool_mode=common.pool_mode,
        prepared_statements=cmd.prepared_statements,
    ) as pool:
        report = await doctor(pool, write_probe=cmd.write_probe)
    print(json.dumps(report.to_dict(), indent=2) if common.as_json else report.format_text())
    return 0 if report.ok else 1


async def _run_standalone(common: CommonOptions, cmd: StandaloneCmd, dsn: str) -> int:
    match cmd:
        case DoctorCmd():
            return await _run_doctor(common, cmd, dsn)
        case _:
            assert_never(cmd)


def _emit_result(res: CmdResult) -> int:
    if res.trailing_newline:
        if res.output:  # pragma: no branch - formatted text/JSON output
            print(res.output)
    else:
        print(res.output, end="")
    return res.exit_code


async def _run_online_app(
    app: MigrationApp,
    common: CommonOptions,
    cfg: PyprojectConfig,
    cmd: AppCmd,
    dsn: str,
) -> int:
    target_schema = common.schema or app.schema
    async with await Pool.connect(
        dsn, max_size=2, search_path=target_schema, pool_mode=common.pool_mode
    ) as pool:
        ctx = AppContext(
            pool=pool,
            app=app,
            schema=target_schema,
            schemas=_effective_schemas(app, common),
            ignore_tables=_effective_ignore_tables(app, common, cfg),
            as_json=common.as_json,
            migrations_dir=common.migrations_dir or app.migrations_path,
            explicit_migrations_dir=common.migrations_dir is not None,
        )
        try:
            return _emit_result(await run_app_command(ctx, cmd))
        except MigrationError as exc:
            print(f"MigrationError: {exc}", file=sys.stderr)
            return 1
        except PostgresError as exc:
            print(format_pg_error(exc), file=sys.stderr)
            return 1


async def _dispatch(common: CommonOptions, cmd: CliCmd) -> int:
    if isinstance(cmd, NewCmd):
        return _emit_result(run_new_command(cmd))
    if isinstance(cmd, InitCmd):
        return _emit_result(run_init_command(cmd))
    cfg = load_pyproject_config(common.config)
    if isinstance(cmd, DoctorCmd):
        dsn = _resolve_dsn(common, cfg)
        return 1 if dsn is None else await _run_standalone(common, cmd, dsn)

    if not (app_target := common.app or cfg.app):
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    dsn = _resolve_dsn(common, cfg)
    return (
        1
        if dsn is None
        else await _run_online_app(
            import_migration_app(str(app_target)),
            common,
            cfg,
            cmd,
            dsn,
        )
    )


async def run_cli(argv: Sequence[str]) -> int:
    try:
        parsed = parse_cli_args(list(argv))
    except ModuleNotFoundError as exc:  # pragma: no cover - verified without [cli] in wheel smoke
        if exc.name == "cyclopts":
            print(
                "Error: the `pgdorm` CLI requires the optional 'cli' extra.\n"
                'Install it with: uv add "pgdorm[cli]" (or pip install "pgdorm[cli]").',
                file=sys.stderr,
            )
            return 1
        raise
    if parsed is None:
        return 0
    return await _dispatch(parsed.common, parsed.cmd)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    return asyncio.run(run_cli(list(argv) if argv is not None else sys.argv[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
