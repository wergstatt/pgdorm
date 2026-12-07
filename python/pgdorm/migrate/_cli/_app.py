import asyncio
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import assert_never

from pgdorm._pgdorm import PostgresError
from pgdorm.migrate._assimilate import (
    AdoptionMap,
    SuggestOptions,
    analyze_onboarding,
    audit_schema,
    format_pg_error,
    introspect_catalog_extras,
    scaffold_from_db,
    suggest_adoption_with_options,
)
from pgdorm.migrate._catalog import MigrationError, introspect_schema, introspect_schemas
from pgdorm.migrate._cli._commands import run_app_command, run_init_command, run_new_command
from pgdorm.migrate._cli._config import import_migration_app, load_pyproject_config
from pgdorm.migrate._cli._format import format_plan
from pgdorm.migrate._cli._offline import format_rename_hints, plan_offline
from pgdorm.migrate._cli._types import (
    AppCmd,
    AppContext,
    AuditSchemaCmd,
    CliCmd,
    CmdResult,
    CommonOptions,
    DoctorCmd,
    InitCmd,
    NewCmd,
    PlanCmd,
    PyprojectConfig,
    RenderCmd,
    ScaffoldCmd,
    StandaloneCmd,
)
from pgdorm.migrate._plan import MigrationApp, render_python_migration
from pgdorm.runtime import Pool, doctor
lazy from pgdorm.migrate._cli._parser import parse_cli_args


def _effective_ignore_tables(
    app: MigrationApp, common: CommonOptions, cfg: PyprojectConfig
) -> frozenset[str]:
    return app.ignore_tables | frozenset(cfg.ignore_tables) | frozenset(common.ignore_tables)


def _effective_schemas(app: MigrationApp, common: CommonOptions) -> tuple[str, ...] | None:
    if len(common.schemas) > 1:  # pragma: no cover - explicit multi-schema CLI override
        return common.schemas
    if len(common.schemas) == 1:
        only = common.schemas[0]
        table_schemas = {t.__pg_schema__ or only for t in app.tables}
        if table_schemas <= {only} and app.schemas is None:  # pragma: no cover - single-schema app
            return common.schemas
        return tuple(app.schemas) if app.schemas is not None else None
    return tuple(app.schemas) if app.schemas is not None else None


def _resolve_dsn(common: CommonOptions, cfg: PyprojectConfig) -> str | None:
    raw = common.dsn or os.environ.get("DATABASE_URL") or cfg.dsn
    if not raw:
        print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
        return None
    return raw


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
            schemas=common.schemas or None,
            ignore_tables=frozenset(common.ignore_tables),
            include_definitions=cmd.include_definitions,
        )
    if common.as_json:
        print(json.dumps(rep.to_dict(include_definitions=cmd.include_definitions), indent=2))
    else:
        print(rep.format_text())
    return 0 if rep.migratable else 3


def resolve_scaffold_out_path(out: Path, *, is_dir: bool = False) -> Path:
    if is_dir or out.is_dir():
        out.mkdir(parents=True, exist_ok=True)
        return out / "models.py"
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def module_hint_for_path(out_path: Path) -> str:
    try:
        rel = out_path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        rel = Path(out_path.name)
    return ".".join(rel.with_suffix("").parts) or out_path.stem


async def _build_strip_prefix_adoption(
    pool: Pool,
    target_schema: str,
    common: CommonOptions,
    cmd: ScaffoldCmd,
) -> AdoptionMap:
    managed = tuple(dict.fromkeys(common.schemas)) if common.schemas else (target_schema,)
    live = (
        await introspect_schemas(pool, managed, default_schema=target_schema)
        if len(managed) > 1
        else await introspect_schema(pool, managed[0])
    )
    extras = await introspect_catalog_extras(pool, target_schema, include_definitions=True)
    ignore = frozenset(common.ignore_tables)
    report = analyze_onboarding(live, extras, ignore_tables=ignore)
    return suggest_adoption_with_options(
        live,
        SuggestOptions(
            candidates=report.type_table_candidates,
            type_tables=frozenset(cmd.type_tables),
            ignore_tables=ignore,
            enum_types=extras.pg_enums if cmd.assimilate_enums else frozendict(),
            mode=cmd.mode,
            modernize=cmd.modernize,
            surrogate_pk=cmd.surrogate_pk,
            strip_prefixes=cmd.strip_prefixes,
        ),
    )


async def _run_scaffold(common: CommonOptions, cmd: ScaffoldCmd, dsn: str) -> int:
    target_schema = common.schema or "public"
    async with await Pool.connect(
        dsn, max_size=2, search_path=target_schema, pool_mode=common.pool_mode
    ) as pool:
        adoption = (
            await _build_strip_prefix_adoption(pool, target_schema, common, cmd)
            if cmd.strip_prefixes
            else None
        )
        scaf = await scaffold_from_db(
            pool,
            schema=target_schema,
            schemas=common.schemas or None,
            adoption=adoption,
            type_tables=frozenset(cmd.type_tables),
            ignore_tables=frozenset(common.ignore_tables),
            mode=cmd.mode,
            assimilate_enums=cmd.assimilate_enums,
            modernize=cmd.modernize,
            surrogate_pk=cmd.surrogate_pk,
            migrations_dir=common.migrations_dir,
        )
    if cmd.out is not None:
        if not cmd.out_is_dir and not cmd.out.is_dir() and cmd.out.suffix != ".py":
            print(
                f"Note: {cmd.out} has no '.py' suffix; writing Python module there anyway "
                f"(pass a trailing '/' or existing directory to write '{cmd.out}/models.py').",
                file=sys.stderr,
            )
        out_path = resolve_scaffold_out_path(cmd.out, is_dir=cmd.out_is_dir)
        out_path.write_text(scaf.code, encoding="utf-8")
        print(f"Wrote {len(scaf.table_names)} table(s) to {out_path}")
        print(f"Next: pgdorm adopt plan --app {module_hint_for_path(out_path)}:APP")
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


def _emit_result(res: CmdResult) -> int:
    if res.stderr:
        print(res.stderr, file=sys.stderr)
    if res.trailing_newline:
        if res.output:  # pragma: no branch - formatted text/JSON output
            print(res.output)
    else:
        print(res.output, end="")
    return res.exit_code


def _run_offline_app(
    app: MigrationApp,
    common: CommonOptions,
    cfg: PyprojectConfig,
    cmd: PlanCmd | RenderCmd,
) -> int:
    target_schema = common.schema or app.schema
    ignore_tables = _effective_ignore_tables(app, common, cfg)
    if isinstance(cmd, PlanCmd):
        plan = plan_offline(app, schema=target_schema, title=cmd.title, ignore_tables=ignore_tables)
        out = format_plan(plan, as_json=common.as_json)
        if not common.as_json:
            out += format_rename_hints(plan.ops)
        return _emit_result(CmdResult(output=out))
    plan = plan_offline(
        app,
        schema=target_schema,
        title=cmd.title,
        ignore_tables=ignore_tables,
        renames=cmd.renames,
        rename_tables=cmd.rename_tables,
    )
    rendered = render_python_migration(plan, var_name=cmd.var_name)
    if cmd.out_dir is not None:
        cmd.out_dir.mkdir(parents=True, exist_ok=True)
        out_path = cmd.out_dir / f"{plan.slug}.py"
        out_path.write_text(rendered, encoding="utf-8")
        return _emit_result(CmdResult(output=f"Wrote {out_path}{format_rename_hints(plan.ops)}"))
    return _emit_result(CmdResult(output=rendered, trailing_newline=False))


async def _run_online_app(
    app: MigrationApp,
    common: CommonOptions,
    cfg: PyprojectConfig,
    cmd: AppCmd,
    dsn: str,
    *,
    app_target: str,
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
            app_target=app_target,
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
    if isinstance(cmd, (DoctorCmd, AuditSchemaCmd, ScaffoldCmd)):
        dsn = _resolve_dsn(common, cfg)
        return 1 if dsn is None else await _run_standalone(common, cmd, dsn)

    app_target = common.app or cfg.app
    if not app_target:
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    if isinstance(cmd, (PlanCmd, RenderCmd)) and cmd.offline:
        return _run_offline_app(import_migration_app(str(app_target)), common, cfg, cmd)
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
            app_target=str(app_target),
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
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    return asyncio.run(run_cli(raw_argv))


if __name__ == "__main__":
    raise SystemExit(main())
