import pgdorm as pg
import pgdorm.migrate as pgm
from tests.integration.migrations.schema import Account, AccountV2, Order, OrderStatusType


async def _backfill_nickname(tx: pg.Transaction) -> None:
    await tx.execute(pg.update(AccountV2).set(nickname="member").where(AccountV2.account_id > 0))


SAMPLE_MIGRATION = pgm.Migration(
    version="0001",
    name="sample_ops",
    ops=(
        pgm.add_column(AccountV2.nickname),
        pgm.set_not_null(Account.full_name),
        pgm.drop_not_null(Account.full_name),
        pgm.rename_column(Account, old="full_name", new="display_name"),
        pgm.create_index(Order, Order.account_id, Order.amount),
        pgm.add_unique(Account, Account.email),
        pgm.add_check(Order, name="chk_amt", expr_sql="amount >= 0"),
        pgm.sync_type_table(OrderStatusType),
        pgm.analyze_table(Account),
        pgm.RunPython(name="backfill_nickname", fn=_backfill_nickname),
    ),
)


async def check_functional_dop_types(pool: pg.Pool, ro: pg.ReadPool) -> None:
    app = pgm.MigrationApp(
        tables=(OrderStatusType, Account, Order),
        migrations=(SAMPLE_MIGRATION,),
    )
    snap: pgm.SchemaSnapshot = await pgm.introspect_schema(pool, "public")
    report: pgm.DriftReport = await pgm.check_drift(pool, tables=app.tables)
    plan: pgm.MigrationPlan = await pgm.plan_migration(pool, app.tables)
    rendered: str = pgm.render_python_migration(plan)
    synced: pgm.MigrationRecord | None = await pgm.sync_schema(pool, app.tables)
    applied: list[pgm.MigrationRecord] = await pgm.upgrade_schema(pool, app.migrations)
    hist: list[pgm.MigrationRecord] = await pgm.migration_history(pool)
    steps: list[pgm.MigrationStepRecord] = await pgm.migration_steps(pool)
    events: list[pgm.MigrationEventRecord] = await pgm.migration_events(pool)
    audit: list[pgm.CliInvocationRecord] = await pgm.cli_audit_log(pool)
    links: list[pgm.CliInvocationMigration] = await ro.all(pg.select(pgm.CliInvocationMigration))

    # Read-only pg_catalog ORM queries & typed pg.func() work cleanly on ReadPool too!
    namespaces: list[pgm.PgNamespace] = await ro.all(pg.select(pgm.PgNamespace))
    classes: list[pgm.PgClass] = await ro.all(pg.select(pgm.PgClass).join(pgm.PgNamespace))
    defs = await ro.all(
        pg.select(pgm.PgAttrdef).columns(
            pgm.PgAttrdef.adrelid,
            pg.func("pg_catalog.pg_get_expr", pgm.PgAttrdef.adbin, pgm.PgAttrdef.adrelid),
        )
    )
    async with pool.transaction() as tx:
        await tx.advisory_xact_lock("pgdorm:typecheck")
    _ = (
        snap,
        report,
        rendered,
        synced,
        applied,
        hist,
        steps,
        events,
        audit,
        links,
        namespaces,
        classes,
        defs,
    )
