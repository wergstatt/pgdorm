import asyncio
import json
import os
import re
import sys
from collections.abc import Awaitable, Sequence
from pathlib import Path

from pgdorm._pgdorm import PostgresError
from pgdorm.enums import CheckStatus
from pgdorm.migrate._catalog import MigrationError
from pgdorm.migrate._cli._commands import (
    build_squash_model_context,
    canonicalize_for_pool,
    run_app_command,
    run_init_command,
    run_new_command,
    run_rebase_command,
    run_render_offline,
    run_squash_command,
)
from pgdorm.migrate._cli._commands_skills import run_skills_install_command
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
    RebaseCmd,
    RenderCmd,
    SkillsInstallCmd,
    SquashCmd,
)
from pgdorm.migrate._exec import (
    MigrationApp,
    MigrationMode,
    MigrationStatus,
    migration_history,
)
from pgdorm.runtime import DoctorCheck, DoctorReport, Pool, doctor

_PG_VER_RE = re.compile(r"PostgreSQL (\d+\.\d+(?:\.\d+)?) \(server_version_num=(\d+)\)")


def _effective_ignore_tables(
    app: MigrationApp, common: CommonOptions, cfg: PyprojectConfig
) -> frozenset[str]:
    return app.ignore_tables | frozenset(cfg.ignore_tables) | frozenset(common.ignore_tables)


def _effective_schemas(app: MigrationApp, common: CommonOptions) -> tuple[str, ...]:
    if common.schemas:
        return common.schemas
    return tuple(app.schemas)


def _optional_dsn(common: CommonOptions, cfg: PyprojectConfig) -> str | None:
    return common.dsn or os.environ.get("DATABASE_URL") or cfg.dsn


def _resolve_dsn(common: CommonOptions, cfg: PyprojectConfig) -> str | None:
    if raw := _optional_dsn(common, cfg):
        return raw
    print("Error: no DSN configured. Pass --dsn or set DATABASE_URL.", file=sys.stderr)
    return None


def _doctor_connect_failure(common: CommonOptions, exc: Exception) -> DoctorReport:
    detail = str(exc)
    ver_match = _PG_VER_RE.search(detail)
    if ver_match is not None:
        server_version = ver_match.group(1)
        server_version_num = int(ver_match.group(2))
        check_name = "server_version"
        remediation = (
            "Upgrade to PostgreSQL 18+ or start a local container: "
            "docker run --rm -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:19-alpine"
        )
    else:
        server_version = "unknown"
        server_version_num = 0
        check_name = "connection"
        remediation = (
            "Verify the DSN, network reachability, TLS/auth settings, "
            "and that PostgreSQL is accepting connections."
        )
    return DoctorReport(
        server_version=server_version,
        server_version_num=server_version_num,
        pool_mode=common.pool_mode,
        tls_active=False,
        channel_binding=False,
        checks=(
            DoctorCheck(
                name=check_name,
                status=CheckStatus.FAIL,
                detail=detail,
                remediation=remediation,
            ),
        ),
        recommended_connect_snippet='pool = await pg.Pool.connect("postgresql://...")',
    )


async def _run_doctor(common: CommonOptions, cmd: DoctorCmd, dsn: str) -> int:
    try:
        async with await Pool.connect(
            dsn,
            max_size=2,
            search_path=common.schema,
            pool_mode=common.pool_mode,
            prepared_statements=common.prepared_statements,
        ) as pool:
            report = await doctor(pool, write_probe=cmd.write_probe)
    except (PostgresError, TimeoutError, OSError, RuntimeError) as exc:
        report = _doctor_connect_failure(common, exc)
    print(json.dumps(report.to_dict(), indent=2) if common.as_json else report.format_text())
    return 0 if report.ok else 1


def _emit_result(res: CmdResult) -> int:
    if res.trailing_newline:
        if res.output:  # pragma: no branch - formatted text/JSON output
            print(res.output)
    else:
        print(res.output, end="")
    return res.exit_code


async def _run_handled(coro: Awaitable[int]) -> int:
    try:
        return await coro
    except MigrationError as exc:
        print(f"MigrationError: {exc}", file=sys.stderr)
        return 1
    except PostgresError as exc:  # pragma: no cover - surfaced PG failure
        print(format_pg_error(exc), file=sys.stderr)
        return 1


def _connect_cli_pool(dsn: str, target_schema: str, common: CommonOptions) -> Awaitable[Pool]:
    return Pool.connect(
        dsn,
        max_size=2,
        search_path=target_schema,
        pool_mode=common.pool_mode,
        prepared_statements=common.prepared_statements,
    )


async def _exec_app_cmd(ctx: AppContext, cmd: AppCmd) -> int:
    return _emit_result(await run_app_command(ctx, cmd))


async def _run_online_app(
    app: MigrationApp,
    common: CommonOptions,
    cfg: PyprojectConfig,
    cmd: AppCmd,
    dsn: str,
) -> int:
    target_schema = common.schema or app.schema
    async with await _connect_cli_pool(dsn, target_schema, common) as pool:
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
        return await _run_handled(_exec_app_cmd(ctx, cmd))


def _has_committed_migrations(app: MigrationApp, migrations_dir: Path | None) -> bool:
    if migrations_dir is not None:
        return migrations_dir.is_dir() and any(
            not p.name.startswith("_") for p in migrations_dir.glob("*.py")
        )
    if app.migrations:
        return True
    p = app.migrations_path
    return p.is_dir() and any(not f.name.startswith("_") for f in p.glob("*.py"))


def _exec_render_offline(
    app: MigrationApp,
    common: CommonOptions,
    cmd: RenderCmd,
) -> int:
    try:
        return _emit_result(
            run_render_offline(
                app,
                target_schema=common.schema or app.schema,
                managed=_effective_schemas(app, common),
                cmd=cmd,
                migrations_dir=common.migrations_dir,
            )
        )
    except MigrationError as exc:
        print(f"MigrationError: {exc}", file=sys.stderr)
        return 1


async def _run_render(
    app: MigrationApp,
    common: CommonOptions,
    cfg: PyprojectConfig,
    cmd: RenderCmd,
) -> int:
    if cmd.offline:
        return _exec_render_offline(app, common, cmd)
    if (dsn := _optional_dsn(common, cfg)) is not None:
        return await _run_online_app(app, common, cfg, cmd, dsn)
    if cmd.from_empty or _has_committed_migrations(app, common.migrations_dir):
        return _exec_render_offline(app, common, cmd)
    print(
        "Error: no database DSN configured and no committed migrations found. "
        "Pass --dsn / DATABASE_URL for live PostgreSQL diffing, --from-empty for an "
        "initial offline migration, or --offline to replay committed migrations.",
        file=sys.stderr,
    )
    return 1


def _optional_app(common: CommonOptions, cfg: PyprojectConfig) -> MigrationApp | None:
    if app_target := (common.app or cfg.app):
        return import_migration_app(str(app_target))
    return None


def _resolve_migrations_dir(common: CommonOptions, app: MigrationApp | None) -> Path:
    if common.migrations_dir is not None:
        return common.migrations_dir
    return app.migrations_path if app is not None else Path("migrations")


async def _rebase_impl(common: CommonOptions, cfg: PyprojectConfig, cmd: RebaseCmd) -> int:
    app = _optional_app(common, cfg)
    migrations_dir = _resolve_migrations_dir(common, app)
    if cmd.after is not None:
        return _emit_result(
            run_rebase_command(migrations_dir, cmd, after_version=cmd.after, as_json=common.as_json)
        )
    dsn = _resolve_dsn(common, cfg)
    if dsn is None:
        return 1
    target_schema = common.schema or (app.schema if app is not None else "public")
    async with await _connect_cli_pool(dsn, target_schema, common) as pool:
        hist = await migration_history(pool, schema=target_schema)
    applied = [r for r in hist if r.migration_status_type_id is MigrationStatus.APPLIED]
    if not applied:
        if common.as_json:
            print(json.dumps({"after_version": None, "rebased": [], "warnings": []}, indent=2))
        else:
            print(f"No applied migrations in schema {target_schema!r}; nothing to rebase.")
        return 0
    return _emit_result(
        run_rebase_command(
            migrations_dir,
            cmd,
            after_version=applied[-1].version,
            applied_versions=frozenset(r.version for r in applied),
            as_json=common.as_json,
        )
    )


async def _squash_impl(common: CommonOptions, cfg: PyprojectConfig, cmd: SquashCmd) -> int:
    app = _optional_app(common, cfg)
    migrations_dir = _resolve_migrations_dir(common, app)
    target_schema = common.schema or (app.schema if app is not None else "public")
    managed = _effective_schemas(app, common) if app is not None else (target_schema,)
    applied_versioned: frozenset[str] = frozenset()
    model_ctx = (
        build_squash_model_context(app, target_schema=target_schema, managed=managed)
        if app is not None
        else None
    )
    if (dsn := _optional_dsn(common, cfg)) is not None:
        async with await _connect_cli_pool(dsn, target_schema, common) as pool:
            hist = await migration_history(pool, schema=target_schema)
            applied_versioned = frozenset(
                r.version
                for r in hist
                if r.migration_status_type_id is MigrationStatus.APPLIED
                and r.migration_mode_type_id is MigrationMode.VERSIONED
            )
            if app is not None and model_ctx is not None and model_ctx.desired_snapshot is not None:
                canon = await canonicalize_for_pool(pool, model_ctx.desired_snapshot)
                model_ctx = build_squash_model_context(
                    app,
                    target_schema=target_schema,
                    managed=managed,
                    canonical_desired=canon,
                )
    return _emit_result(
        run_squash_command(
            migrations_dir,
            cmd,
            model_ctx=model_ctx,
            applied_versioned=applied_versioned,
            as_json=common.as_json,
        )
    )


async def _dispatch_app(common: CommonOptions, cfg: PyprojectConfig, cmd: AppCmd) -> int:
    if not (app_target := common.app or cfg.app):
        print(
            "Error: no app configured. Pass --app module:attr or set "
            "[tool.pgdorm].app in pyproject.toml.",
            file=sys.stderr,
        )
        return 1
    if isinstance(cmd, RenderCmd):
        return await _run_render(import_migration_app(str(app_target)), common, cfg, cmd)
    dsn = _resolve_dsn(common, cfg)
    return (
        1
        if dsn is None
        else await _run_online_app(import_migration_app(str(app_target)), common, cfg, cmd, dsn)
    )


def _dispatch_local(common: CommonOptions, cmd: NewCmd | InitCmd | SkillsInstallCmd) -> CmdResult:
    if isinstance(cmd, NewCmd):
        return run_new_command(cmd)
    if isinstance(cmd, InitCmd):
        return run_init_command(cmd)
    return run_skills_install_command(cmd, as_json=common.as_json)


async def _dispatch(common: CommonOptions, cmd: CliCmd) -> int:
    if isinstance(cmd, (NewCmd, InitCmd, SkillsInstallCmd)):
        return _emit_result(_dispatch_local(common, cmd))
    cfg = load_pyproject_config(common.config)
    if isinstance(cmd, DoctorCmd):
        dsn = _resolve_dsn(common, cfg)
        return 1 if dsn is None else await _run_doctor(common, cmd, dsn)
    if isinstance(cmd, RebaseCmd):
        return await _run_handled(_rebase_impl(common, cfg, cmd))
    if isinstance(cmd, SquashCmd):
        return await _run_handled(_squash_impl(common, cfg, cmd))
    return await _dispatch_app(common, cfg, cmd)


async def run_cli(argv: Sequence[str]) -> int:
    try:
        from pgdorm.migrate._cli._parser import (  # noqa: PLC0415 — optional [cli] extra
            parse_cli_args,
        )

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
