"""Migration round-trip test helper: upgrade -> drift/plan clean -> rollback -> re-upgrade."""

from pgdorm.migrate._exec._batch import MigrationPolicy
from pgdorm.migrate._exec._rollback import RollbackOptions, rollback_schema
from pgdorm.migrate._exec._runner import check_drift, plan_migration, upgrade_schema
from pgdorm.migrate._plan import MigrationApp, discover_migrations
from pgdorm.runtime import Pool


def _app_table_source(app: MigrationApp) -> MigrationPolicy:
    return MigrationPolicy(
        schemas=tuple(app.schemas),
        online=app.online,
        lock_policy=app.lock_policy,
        ignore_tables=app.ignore_tables,
        manage_objects=True if app.registry is not None else None,
        views=app.views,
        routines=app.routines,
    )


async def _assert_head_clean(pool: Pool, app: MigrationApp, policy: MigrationPolicy) -> None:
    target = app.registry if app.registry is not None else app.tables
    drift = await check_drift(
        pool,
        schema=app.schema,
        schemas=tuple(app.schemas),
        tables=target,
        ignore_tables=app.ignore_tables,
    )
    if not drift.in_sync:
        raise AssertionError(f"Expected clean drift at migration head, found: {drift}")
    plan = await plan_migration(pool, target, schema=app.schema, title="roundtrip", policy=policy)
    if not plan.is_empty:
        kinds = [op.op_kind for op in plan.ops]
        raise AssertionError(
            f"Expected empty plan after applying migrations, found {len(kinds)} op(s): {kinds}"
        )


async def assert_migration_roundtrip(
    pool: Pool,
    app: MigrationApp,
    *,
    allow_destructive: bool = True,
    allow_breaking: bool = True,
) -> None:
    """Assert `app` upgrades cleanly, rolls back completely, and re-upgrades with zero drift."""
    migrations = app.migrations or (
        discover_migrations(app.migrations_path) if app.migrations_path.is_dir() else ()
    )
    policy = _app_table_source(app)
    target = app.registry if app.registry is not None else app.tables

    applied = await upgrade_schema(
        pool,
        migrations,
        schema=app.schema,
        tables=target,
        allow_destructive=allow_destructive,
        allow_breaking=allow_breaking,
        policy=policy,
    )
    await _assert_head_clean(pool, app, policy)

    if applied:
        await rollback_schema(
            pool,
            steps=len(applied),
            schema=app.schema,
            migrations=migrations,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            options=RollbackOptions(
                tables=app.tables,
                schemas=tuple(app.schemas),
                online=app.online,
                ignore_tables=app.ignore_tables,
                lock_policy=app.lock_policy,
            ),
        )
        await upgrade_schema(
            pool,
            migrations,
            schema=app.schema,
            tables=target,
            allow_destructive=allow_destructive,
            allow_breaking=allow_breaking,
            policy=policy,
        )
        await _assert_head_clean(pool, app, policy)
