import asyncio
import json
import os
import sys
from collections.abc import Sequence
from typing import assert_never

from pgdorm.migrate._assimilate import audit_schema, scaffold_from_db
from pgdorm.migrate._catalog import MigrationError
from pgdorm.migrate._cli._commands import run_app_command
from pgdorm.migrate._cli._parser import (
    import_migration_app,
    load_pyproject_config,
    parse_cli_args,
)
from pgdorm.migrate._cli._types import (
    AppContext,
    AuditSchemaCmd,
    CliCmd,
    CommonOptions,
    DoctorCmd,
    ScaffoldCmd,
    StandaloneCmd,
)
from pgdorm.migrate._plan import MigrationApp
from pgdorm.model import JsonObject
from pgdorm.runtime import Pool, doctor


def _effective_ignore_tables(
    app: MigrationApp, common: CommonOptions, cfg: JsonObject
) -> frozenset[str]:
    cfg_raw = cfg.get("ignore_tables", ())
    cfg_items = (
        tuple(str(x) for x in cfg_raw)
        if isinstance(cfg_raw, Sequence) and not isinstance(cfg_raw, (str, bytes))
        else ()
    )
    return app.ignore_tables | frozenset(cfg_items) | frozenset(common.ignore_tables)


def _resolve_dsn(common: CommonOptions, cfg: JsonObject) -> str | None:
    raw = common.dsn or os.environ.get("DATABASE_URL") or cfg.get("dsn")
    if not raw:
        print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
        return None
    return str(raw)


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


async def _run_audit_schema(common: CommonOptions, cmd: AuditSchemaCmd, dsn: str) -> int:
    target_schema = common.schema or "public"
    async with await Pool.connect(
        dsn, max_size=2, search_path=target_schema, pool_mode=common.pool_mode
    ) as pool:
        rep = await audit_schema(
            pool,
            schema=target_schema,
            ignore_tables=frozenset(common.ignore_tables),
            include_definitions=cmd.include_definitions,
        )
    if common.as_json:
        print(json.dumps(rep.to_dict(include_definitions=cmd.include_definitions), indent=2))
    else:
        print(rep.format_text())
    return 0 if rep.migratable else 3


async def _run_scaffold(common: CommonOptions, cmd: ScaffoldCmd, dsn: str) -> int:
    target_schema = common.schema or "public"
    async with await Pool.connect(
        dsn, max_size=2, search_path=target_schema, pool_mode=common.pool_mode
    ) as pool:
        scaf = await scaffold_from_db(
            pool,
            schema=target_schema,
            type_tables=frozenset(cmd.type_tables),
            ignore_tables=frozenset(common.ignore_tables),
            mode=cmd.mode,
            modernize=cmd.modernize,
            surrogate_pk=cmd.surrogate_pk,
        )
    if cmd.out is not None:
        cmd.out.write_text(scaf.code, encoding="utf-8")
        print(f"Wrote {len(scaf.table_names)} table(s) to {cmd.out}")
    elif common.as_json:
        payload = {
            "table_names": list(scaf.table_names),
            "warnings": list(scaf.warnings),
            "code": scaf.code,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(scaf.code, end="")
    for w in scaf.warnings:
        print(f"Warning: {w}", file=sys.stderr)
    return 0


async def _run_standalone(common: CommonOptions, cmd: StandaloneCmd, dsn: str) -> int:
    match cmd:
        case DoctorCmd():
            return await _run_doctor(common, cmd, dsn)
        case AuditSchemaCmd():
            return await _run_audit_schema(common, cmd, dsn)
        case ScaffoldCmd():
            return await _run_scaffold(common, cmd, dsn)
        case _:
            assert_never(cmd)


async def _dispatch(common: CommonOptions, cmd: CliCmd) -> int:
    cfg = load_pyproject_config(common.config)
    if isinstance(cmd, (DoctorCmd, AuditSchemaCmd, ScaffoldCmd)):
        dsn = _resolve_dsn(common, cfg)
        return 1 if dsn is None else await _run_standalone(common, cmd, dsn)

    app_target = common.app or cfg.get("app")
    if not app_target:
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    dsn = _resolve_dsn(common, cfg)
    if dsn is None:
        return 1

    app = import_migration_app(str(app_target))
    target_schema = common.schema or app.schema
    async with await Pool.connect(
        dsn, max_size=2, search_path=target_schema, pool_mode=common.pool_mode
    ) as pool:
        ctx = AppContext(
            pool=pool,
            app=app,
            schema=target_schema,
            ignore_tables=_effective_ignore_tables(app, common, cfg),
            as_json=common.as_json,
        )
        try:
            res = await run_app_command(ctx, cmd)
            if res.trailing_newline:
                if res.output:  # pragma: no branch - formatted text/JSON output
                    print(res.output)
            else:
                print(res.output, end="")
            return res.exit_code
        except MigrationError as exc:
            print(f"MigrationError: {exc}", file=sys.stderr)
            return 1


async def run_cli(argv: Sequence[str]) -> int:
    common, cmd = parse_cli_args(list(argv))
    return await _dispatch(common, cmd)


def main(argv: Sequence[str] | None = None) -> int:  # pragma: no cover - console entrypoint
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
