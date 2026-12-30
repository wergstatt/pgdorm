"""Async CLI runner (`run_cli`) and synchronous `pgdorm` entry point (`main`)."""

import asyncio
import importlib
import json
import os
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

from pgdorm.migrate._catalog import MigrationError, MigrationPlan, snapshot_from_tables
from pgdorm.migrate._cli._format import format_pg_error, format_plan_hazards
from pgdorm.migrate._cli._init import scaffold_project
from pgdorm.migrate._cli._online import (
    connect_pool,
    dispatch_online_cmd,
    fetch_applied_versions,
    load_squash_online_state,
    run_doctor_cmd,
    run_verify_cmd,
    write_migration_file,
)
from pgdorm.migrate._cli._skills import install_skills
from pgdorm.migrate._cli._types import (
    CliCommand,
    CommonOptions,
    DoctorCmd,
    InitCmd,
    NewCmd,
    RebaseCmd,
    RenderCmd,
    SkillsInstallCmd,
    SqlCovExportCmd,
    SquashCmd,
    VerifyCmd,
)
from pgdorm.migrate._exec import MigrationApp
from pgdorm.migrate._plan import (
    Migration,
    PlanOp,
    RebaseResult,
    SquashModelContext,
    compile_plan,
    diff_snapshots_with_renames,
    format_rename_hints,
    new_migration_version,
    rebase_migration_files,
    render_python_migration,
    replay_migrations_to_snapshot,
    squash_migration_files,
    verify_ops_reach_target,
)
from pgdorm.runtime import PostgresError, SqlCoverageReport


def _load_toml_config(config_path: Path) -> dict[str, object]:
    if not config_path.is_file():
        return {}
    data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return {}
    pgdorm_cfg = tool.get("pgdorm")
    return dict(pgdorm_cfg) if isinstance(pgdorm_cfg, dict) else {}


def _effective_schemas(app: MigrationApp, common: CommonOptions) -> tuple[str, ...]:
    if common.schemas:
        return common.schemas
    if common.schema:
        return (common.schema,)
    return app.schemas


def _import_migration_app(target: str) -> MigrationApp:
    if ":" not in target:
        raise ValueError(f"Invalid app target {target!r}: expected 'module.path:attr'")
    mod_path, attr_name = target.split(":", 1)
    cwd = str(Path.cwd().resolve())
    if cwd in sys.path:
        sys.path.remove(cwd)
    sys.path.insert(0, cwd)
    mod = importlib.import_module(mod_path)
    mod_ns = vars(mod)
    if attr_name not in mod_ns:
        raise AttributeError(f"Module {mod_path!r} has no attribute {attr_name!r}")
    obj = mod_ns[attr_name]
    if not isinstance(obj, MigrationApp):
        raise TypeError(
            f"App target {target!r} resolved to {type(obj).__name__}, expected MigrationApp"
        )
    return obj


def _resolve_app(common: CommonOptions, cfg: dict[str, object]) -> MigrationApp:
    target = common.app or cfg.get("app")
    if not target or not isinstance(target, str):
        raise MigrationError("no app configured (pass --app module:attr or set [tool.pgdorm].app)")
    return _import_migration_app(target)


def _resolve_dsn(common: CommonOptions, cfg: dict[str, object]) -> str:
    dsn = common.dsn or os.environ.get("DATABASE_URL") or cfg.get("dsn")
    if not dsn or not isinstance(dsn, str):
        raise MigrationError("no DSN configured (pass --dsn or set DATABASE_URL)")
    return dsn


def _configured_dsn(common: CommonOptions, cfg: dict[str, object]) -> str | None:
    raw = common.dsn or os.environ.get("DATABASE_URL") or cfg.get("dsn")
    return raw if isinstance(raw, str) and raw else None


def _resolve_render_migrations(app: MigrationApp, cmd: RenderCmd) -> tuple[Migration, ...]:
    if cmd.out_dir is not None and cmd.out_dir.is_dir():
        dir_migs = app.resolve_migrations(cmd.out_dir)
        return dir_migs or app.migrations
    return app.resolve_migrations()


def _check_offline_rename_hints(
    cmd: RenderCmd,
    migs: Sequence[Migration] | None,
    plan_ops: Sequence[PlanOp],
    prim: str,
) -> str | None:
    if cmd.from_empty or cmd.no_rename or cmd.renames or cmd.rename_tables or not migs:
        return None
    cur_snap = replay_migrations_to_snapshot(migs, schema=prim)
    return format_rename_hints(plan_ops, current=cur_snap)


def _plan_offline_render(
    app: MigrationApp,
    cmd: RenderCmd,
    migs: tuple[Migration, ...] | None,
    prim: str,
) -> MigrationPlan:
    if cmd.rename_tables and not cmd.from_empty and migs:
        current = replay_migrations_to_snapshot(migs, schema=prim)
        desired = snapshot_from_tables(
            *app.tables,
            schema=prim,
            schemas=app.schemas,
            roles=app.role_grants,
            grants=app.grants,
            extensions=app.extensions,
        )
        ops = diff_snapshots_with_renames(
            current,
            desired,
            renames=cmd.renames,
            rename_tables=cmd.rename_tables,
        )
        verify_ops_reach_target(current, desired, ops)
        return compile_plan(
            ops,
            schema=prim,
            title=cmd.title,
            online=cmd.online,
            current_snapshot=None,
            target_snapshot=None,
            schemas=app.schemas,
        )
    return app.plan_offline(
        title=cmd.title,
        schema=prim,
        migrations=migs,
        from_empty=cmd.from_empty or (cmd.offline and not migs),
        online=cmd.online,
        renames=cmd.renames,
        rename_tables=cmd.rename_tables,
    )


async def _handle_render_offline(
    cmd: RenderCmd, common: CommonOptions, cfg: dict[str, object]
) -> int:
    app = _resolve_app(common, cfg)
    schemas = _effective_schemas(app, common)
    prim = schemas[0] if schemas else app.schema
    target_dir = None if cmd.stdout else (cmd.out_dir or app.migrations_dir)
    out_is_dir = await asyncio.to_thread(cmd.out_dir.is_dir) if cmd.out_dir is not None else False
    migs = (
        None
        if cmd.from_empty
        else (
            app.resolve_migrations(cmd.out_dir) or app.migrations
            if out_is_dir
            else app.resolve_migrations()
        )
    )
    plan = _plan_offline_render(app, cmd, migs, prim)
    if target_dir is not None and plan.is_empty and not cmd.allow_empty:
        print("No schema changes detected (pass --allow-empty to write an empty migration).")
        return 0
    if hints := _check_offline_rename_hints(cmd, migs, plan.ops, prim):
        print(
            f"{hints}\nPass --rename / --rename-table to preserve data, or --no-rename to proceed.",
            file=sys.stderr,
        )
        return 2
    if hazards_text := format_plan_hazards(plan):
        print(hazards_text, file=sys.stderr)
    rendered = render_python_migration(plan, var_name=cmd.var_name)
    if target_dir is not None:
        out_file = await asyncio.to_thread(write_migration_file, target_dir, plan.slug, rendered)
        print(f"Wrote {out_file}")
    else:
        print(rendered, end="")
    return 0


async def _handle_render_dispatch(
    cmd: RenderCmd, common: CommonOptions, cfg: dict[str, object]
) -> int | None:
    has_dsn = _configured_dsn(common, cfg) is not None
    if cmd.offline or (cmd.from_empty and not has_dsn):
        return await _handle_render_offline(cmd, common, cfg)
    if has_dsn:
        return None
    app = _resolve_app(common, cfg)
    migs = _resolve_render_migrations(app, cmd)
    if migs:
        return await _handle_render_offline(cmd, common, cfg)
    raise MigrationError(
        "No DSN configured and no existing migrations found; pass --dsn, --offline, or --from-empty"
    )


_NEW_MIGRATION_STUB = '''\
"""Migration {slug}."""

import pgdorm as pgd
import pgdorm.migrate as pgdm


# async def backfill(tx: pgd.Transaction) -> None:
#     """Idempotent data migration step."""
#     ...


MIGRATION = pgdm.Migration(
    version={version!r},
    title={title!r},
    ops=(
        # pgdm.RunPython(name="backfill", fn=backfill),
    ),
)
'''


async def _handle_new(cmd: NewCmd) -> int:
    plan = compile_plan((), schema="public", version=new_migration_version(), title=cmd.title)
    rendered = _NEW_MIGRATION_STUB.format(slug=plan.slug, version=plan.version, title=plan.title)
    if cmd.out_dir is not None:
        out_file = await asyncio.to_thread(write_migration_file, cmd.out_dir, plan.slug, rendered)
        print(f"Wrote {out_file}")
    else:
        print(rendered, end="")
    return 0


async def _handle_init(cmd: InitCmd) -> int:
    written = await asyncio.to_thread(scaffold_project, cmd.package, cmd.project_dir)
    if not written:
        print(f"Nothing to create for '{cmd.package}' — all project files already exist.")
    else:
        print(
            f"Initialized pgdorm project '{cmd.package}' ({len(written)} files written).\n"
            "Install dev dependencies: pgdorm[testing], pytest, pytest-asyncio."
        )
    return 0


def _render_sql_cov_format(report: SqlCoverageReport, fmt: str, *, base_dir: Path | None) -> str:
    clean = fmt.strip().lower()
    if clean == "manifest":
        return report.to_manifest(base_dir=base_dir)
    if clean == "lcov":
        return report.to_lcov(base_dir=base_dir)
    if clean == "cobertura":
        return report.to_cobertura(base_dir=base_dir)
    if clean == "codequality":
        return report.to_codequality(base_dir=base_dir)
    if clean == "probes":
        return report.to_probes_sql(base_dir=base_dir)
    if clean == "term":
        return report.format_term(base_dir=base_dir) + "\n"
    raise MigrationError(
        f"Unsupported sql-cov export format {fmt!r}; expected one of: "
        "manifest, lcov, cobertura, codequality, probes, term."
    )


async def _handle_sql_cov_export(cmd: SqlCovExportCmd) -> int:
    src = cmd.input_path
    try:
        raw_text = await asyncio.to_thread(src.read_text, encoding="utf-8")
    except OSError as exc:
        raise MigrationError(f"Failed to read SQL coverage file '{src}': {exc}") from exc
    try:
        report = SqlCoverageReport.from_json(raw_text)
    except (ValueError, TypeError) as exc:
        raise MigrationError(f"Invalid SQL coverage report '{src}': {exc}") from exc
    rendered = _render_sql_cov_format(report, cmd.fmt, base_dir=cmd.base_dir)
    if cmd.out_path is not None:
        out_file = cmd.out_path
        await asyncio.to_thread(out_file.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(out_file.write_text, rendered, encoding="utf-8")
        print(f"Wrote {out_file}")
    else:
        print(rendered, end="")
    return 0


async def _cmd_offline(
    cmd: CliCommand, common: CommonOptions, cfg: dict[str, object]
) -> int | None:
    rc: int | None = None
    match cmd:
        case InitCmd():
            rc = await _handle_init(cmd)
        case SkillsInstallCmd():
            rc, out = await asyncio.to_thread(
                install_skills,
                dirs=list(cmd.dirs),
                check=cmd.check,
                as_json=common.json_output,
            )
            print(out)
        case SqlCovExportCmd():
            rc = await _handle_sql_cov_export(cmd)
        case NewCmd():
            rc = await _handle_new(cmd)
        case RenderCmd():
            rc = await _handle_render_dispatch(cmd, common, cfg)
        case RebaseCmd():
            rc = await _handle_rebase(cmd, common, cfg)
        case SquashCmd():
            rc = await _handle_squash(cmd, common, cfg)
    return rc


async def _handle_squash(cmd: SquashCmd, common: CommonOptions, cfg: dict[str, object]) -> int:
    has_app = bool(common.app or cfg.get("app"))
    app = _resolve_app(common, cfg) if has_app else None
    sch = common.schema or (app.schema if app else "public")
    dsn = _configured_dsn(common, cfg)
    applied_ver: frozenset[str] = frozenset()
    sq_ctx: SquashModelContext | None = None
    if dsn is not None:
        applied_ver, sq_ctx = await load_squash_online_state(dsn, common, app, sch)
    elif app is not None and app.tables:
        desired = snapshot_from_tables(
            *app.tables,
            schema=sch,
            schemas=app.schemas,
            roles=app.role_grants,
            grants=app.grants,
            extensions=app.extensions,
        )
        sq_ctx = SquashModelContext(desired_snapshot=desired, schema=sch)
    try:
        res = await asyncio.to_thread(
            squash_migration_files,
            cmd.migrations_dir,
            through=cmd.through,
            title=cmd.title,
            schema=sch,
            applied_versioned=applied_ver,
            force=cmd.force,
            model_ctx=sq_ctx,
        )
    except ValueError as exc:
        raise MigrationError(str(exc)) from exc
    mode_label = "model-diff" if res.used_model_diff else "concatenated"
    if common.json_output:
        print(
            json.dumps(
                {
                    "squashed_version": res.squashed_version,
                    "output_path": str(res.output_path),
                    "squashed_versions": list(res.squashed_versions),
                    "removed_paths": [str(p) for p in res.removed_paths],
                    "used_model_diff": res.used_model_diff,
                },
                indent=2,
            )
        )
    else:
        n_sq = len(res.squashed_versions)
        print(f"Squashed {n_sq} migration(s) ({mode_label}) -> {res.output_path}")
    return 0


def _print_rebase_result(res: RebaseResult, *, after: str, as_json: bool) -> None:
    if as_json:
        print(
            json.dumps(
                {
                    "after_version": after,
                    "rebased": [
                        {"old_version": r.old_version, "new_version": r.new_version}
                        for r in res.rebased
                    ],
                    "warnings": list(res.warnings),
                },
                indent=2,
            )
        )
        return
    if not res.rebased:
        print("No migrations needed rebasing.")
    for item in res.rebased:
        print(f"Rebased {item.old_version} -> {item.new_version} ({item.new_path.name})")
    for warn in res.warnings:
        print(f"WARNING: {warn}")


def _resolve_rebase_target_dir(
    cmd: RebaseCmd, common: CommonOptions, cfg: dict[str, object]
) -> tuple[MigrationApp | None, Path]:
    has_app = bool(common.app or cfg.get("app"))
    app = (
        _resolve_app(common, cfg)
        if has_app and (cmd.after is None or cmd.migrations_dir is None)
        else None
    )
    app_dir = app.migrations_dir if app is not None else None
    return app, cmd.migrations_dir or app_dir or Path("migrations")


async def _handle_rebase(cmd: RebaseCmd, common: CommonOptions, cfg: dict[str, object]) -> int:
    app, mig_dir = _resolve_rebase_target_dir(cmd, common, cfg)
    after = cmd.after
    applied_vers: frozenset[str] = frozenset()
    if after is None:
        dsn = _resolve_dsn(common, cfg)
        sch = common.schema or (app.schema if app else "public")
        applied_list = await fetch_applied_versions(dsn, common, sch)
        if not applied_list:
            out = (
                json.dumps({"after_version": None, "rebased": [], "warnings": []}, indent=2)
                if common.json_output
                else "No applied migrations found; nothing to rebase."
            )
            print(out)
            return 0
        applied_vers = frozenset(applied_list)
        after = max(applied_list)
    try:
        res = await asyncio.to_thread(
            rebase_migration_files,
            mig_dir,
            after_version=after,
            applied_versions=applied_vers,
            targets=cmd.versions or None,
        )
    except ValueError as exc:
        raise MigrationError(str(exc)) from exc
    _print_rebase_result(res, after=after, as_json=common.json_output)
    return 0


async def _cmd_online(cmd: CliCommand, common: CommonOptions, cfg: dict[str, object]) -> int:
    if isinstance(cmd, DoctorCmd):
        return await run_doctor_cmd(cmd, common, _resolve_dsn(common, cfg))
    if isinstance(cmd, VerifyCmd):
        sch = common.schema or (common.schemas[0] if common.schemas else None)
        if sch is None and (common.app or cfg.get("app")):
            sch = _resolve_app(common, cfg).schema
        return await run_verify_cmd(cmd, common, _resolve_dsn(common, cfg), schema=sch)
    app = _resolve_app(common, cfg)
    dsn = _resolve_dsn(common, cfg)
    schemas = _effective_schemas(app, common)
    prim = schemas[0] if schemas else app.schema
    pool = await connect_pool(dsn, common, schema=prim)
    try:
        return await dispatch_online_cmd(cmd, app, pool, common, prim, schemas)
    finally:
        await pool.close()


async def _dispatch_parsed(cmd: CliCommand, common: CommonOptions, cfg: dict[str, object]) -> int:
    try:
        offline_rc = await _cmd_offline(cmd, common, cfg)
        if offline_rc is not None:
            return offline_rc
        return await _cmd_online(cmd, common, cfg)
    except MigrationError as exc:
        print(f"Error: MigrationError: {exc}", file=sys.stderr)
        return 1
    except PostgresError as exc:
        print(format_pg_error(exc), file=sys.stderr)
        return 1


async def run_cli(argv: Sequence[str] | None = None) -> int:
    """Async entrypoint for the `pgdorm` CLI, returning a POSIX exit code."""
    from pgdorm.migrate._cli._typer_app import parse_with_typer  # noqa: PLC0415

    raw_args = list(argv) if argv is not None else sys.argv[1:]
    parsed, exit_code = parse_with_typer(raw_args)
    if parsed is None:
        return exit_code
    cfg = await asyncio.to_thread(_load_toml_config, parsed.common.config)
    return await _dispatch_parsed(parsed.cmd, parsed.common, cfg)


def main(argv: Sequence[str] | None = None) -> int:
    """Console script entry point (`pgdorm`), returning a POSIX exit code."""
    return asyncio.run(run_cli(argv))
