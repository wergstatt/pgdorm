import pgdorm as pgd
import pgdorm.migrate as pgdm
import pgdorm.migrate._catalog as pgm_catalog
from pgdorm import typing as pgt
from tests.integration.migrations.schema import Account, AccountV2, Order, OrderStatusType


async def _backfill_nickname(tx: pgd.Transaction) -> None:
    await tx.execute(pgd.update(AccountV2).set(nickname="member").where(AccountV2.account_id > 0))


SAMPLE_MIGRATION = pgdm.Migration(
    version="20261203_aaaaaa",
    title="sample_ops",
    ops=(
        pgdm.AddColumn(
            table="account",
            column=pgdm.ColumnSnapshot(name="nickname", pg_type="text", nullable=True),
        ),
        pgdm.SetNotNull(table="account", column="full_name"),
        pgdm.DropNotNull(table="account", column="full_name"),
        pgdm.RenameColumn(table="account", old_name="full_name", new_name="display_name"),
        pgdm.CreateIndex(
            table="order",
            index=pgdm.IndexSnapshot(name="ix_order_acct_amt", columns=("account_id", "amount")),
        ),
        pgdm.AddUnique(
            table="account",
            unique=pgdm.UniqueSnapshot(name="uq_account_email", columns=("email",)),
        ),
        pgdm.AddCheck(
            table="order",
            check=pgdm.CheckSnapshot(name="chk_amt", expr_sql="amount >= 0"),
        ),
        pgdm.SyncTypeTable(
            table="order_status_type",
            pk_column="order_status_type_id",
            pk_pg_type="integer",
            seeds=(("1", "pending"), ("2", "paid")),
        ),
        pgdm.AnalyzeTable(table="account"),
        pgdm.RunPython(name="backfill_nickname", fn=_backfill_nickname),
    ),
)


async def check_functional_dop_types(pool: pgd.Pool, ro: pgt.ReadPool) -> None:
    app = pgdm.MigrationApp(
        schemas=("public",),
        tables=(OrderStatusType, Account, Order),
        migrations=(SAMPLE_MIGRATION,),
    )
    snap: pgdm.SchemaSnapshot = await pgdm.introspect_schema(pool, "public")
    report: pgt.DriftReport = await pgdm.check_drift(pool, tables=app.tables)
    plan: pgt.MigrationPlan = await pgdm.plan_migration(pool, app.tables)
    rendered: str = pgdm.render_python_migration(plan)
    synced: pgdm.MigrationRecord | None = await pgdm.sync_schema(pool, app.tables, title="sync")
    applied: list[pgdm.MigrationRecord] = await pgdm.upgrade_schema(pool, app.migrations)
    hist: list[pgdm.MigrationRecord] = await pgdm.migration_history(pool)
    steps: list[pgdm.MigrationStepRecord] = await pgdm.migration_steps(pool)
    events: list[pgdm.MigrationEventRecord] = await pgdm.migration_events(pool)

    # Read-only pg_catalog ORM queries & typed pg.func() work cleanly on ReadPool too!
    namespaces: list[pgdm.PgNamespace] = await ro.all(pgd.select(pgdm.PgNamespace))
    classes: list[pgdm.PgClass] = await ro.all(pgd.select(pgdm.PgClass).join(pgdm.PgNamespace))
    defs = await ro.all(
        pgd.select(pgm_catalog.PgAttrdef).columns(
            pgm_catalog.PgAttrdef.adrelid,
            pgd.func(
                "pg_catalog.pg_get_expr", pgm_catalog.PgAttrdef.adbin, pgm_catalog.PgAttrdef.adrelid
            ),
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
        namespaces,
        classes,
        defs,
    )
