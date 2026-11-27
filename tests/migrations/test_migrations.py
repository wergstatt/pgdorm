import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import pytest

import pgdorm as pg
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    normalize_sql_for_docs,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.migrations.schema import (
    Account,
    AccountV2,
    AuditLog,
    Order,
    OrderStatus,
    OrderStatusType,
    OrderStatusTypeV2,
    OrderV2,
    RoomBooking,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# Scenarios 1 & 2: Zero-file sync_schema(), 0-op idempotency, online v1->v2
# ---------------------------------------------------------------------------


async def test_sync_lifecycle_idempotency_and_online_v2_evolution(
    pg_db: TestDB,
    pg_snapshot: Any,
    request: pytest.FixtureRequest,
) -> None:
    v1_tables = (OrderStatusType, Account, Order, RoomBooking)

    plan_v1 = await pg.plan_migration(pg_db, v1_tables, name="initial", version="0001_initial")
    assert not plan_v1.is_empty
    assert not plan_v1.hazards

    rec1 = await pg.sync_schema(pg_db, v1_tables, name="initial", version="0001_initial")
    assert isinstance(rec1, pg.MigrationRecord)
    assert rec1.migration_status_id is pg.MigrationStatusEnum.APPLIED
    assert rec1.migration_mode_id is pg.MigrationModeEnum.SYNC

    # Golden rule of diffing: immediate re-plan after sync must yield 0 ops!
    replan = await pg.plan_migration(pg_db, v1_tables)
    assert replan.ops == ()
    assert await pg.sync_schema(pg_db, v1_tables) is None
    assert (await pg.check_drift(pg_db, tables=v1_tables)).in_sync

    # Verify normalized `_pgdorm` ORM models return real slotted pg.Table rows directly!
    steps_v1 = await pg.migration_steps(pg_db, migration_id=rec1.migration_id)
    events_v1 = await pg.migration_events(pg_db, migration_id=rec1.migration_id)
    assert len(steps_v1) == len(plan_v1.steps)
    assert all(isinstance(s, pg.MigrationStepRecord) for s in steps_v1)
    assert all(s.migration_status_id is pg.MigrationStatusEnum.APPLIED for s in steps_v1)
    assert all(isinstance(e, pg.MigrationEventRecord) for e in events_v1)
    assert events_v1[0].migration_event_type_id is pg.MigrationEventTypeEnum.START
    assert events_v1[-1].migration_event_type_id is pg.MigrationEventTypeEnum.COMPLETE

    # Direct ORM JOIN across `_pgdorm` tables works out of the box!
    joined = await pg_db.all(
        pg.select(pg.MigrationStepRecord)
        .columns(pg.MigrationStepRecord.op_kind, pg.LockModeType.code, pg.HazardLevelType.code)
        .join(pg.LockModeType)
        .join(pg.HazardLevelType)
        .where(pg.MigrationStepRecord.migration_id == rec1.migration_id)
    )
    assert len(joined) == len(plan_v1.steps)

    # Self-hosted `_pgdorm` schema is itself 0-op idempotent & introspects in 2 pipelined RTTs!
    await pg.ensure_pgdorm_schema(pg_db)
    async with pg_db.trace() as tr_introspect:
        pgdorm_live = await pg.introspect_schema(
            pg_db,
            pg.PGDORM_SCHEMA,
            type_tables=tuple(t for t in pg.PGDORM_LEDGER_TABLES if t.__pg_is_type_table__),
        )
    assert tr_introspect.rtts == 2
    pgdorm_desired = pg.snapshot_from_tables(*pg.PGDORM_LEDGER_TABLES, schema=pg.PGDORM_SCHEMA)
    # Ignore the 4 custom partial unique indexes on `_pgdorm.migration` when verifying table diff.
    self_ops = [
        op
        for op in pg.diff_snapshots(pgdorm_live, pgdorm_desired)
        if not (isinstance(op, pg.DropIndex) and op.name.startswith("_pgdorm_mig_"))
    ]
    assert self_ops == []

    # Seed v1 rows to prove additive online evolution preserves data.
    acc = await pg_db.one(
        pg.insert(Account)
        .values(Account(email="ada@example.com", full_name="Ada"))
        .returning(Account)
    )
    await pg_db.execute(
        pg.insert(Order).values(
            Order(
                account_id=acc.account_id,
                order_status_id=OrderStatus.OPEN,
                amount=Decimal("50.00"),
            )
        )
    )

    # Evolve v1 -> v2 online!
    v2_tables = (OrderStatusTypeV2, AccountV2, OrderV2, AuditLog, RoomBooking)
    plan_v2 = await pg.plan_migration(pg_db, v2_tables, name="v2_online", version="0002_v2_online")
    assert not plan_v2.has_destructive
    assert not plan_v2.has_breaking

    v2_sqls = [normalize_sql_for_docs(s.sql) for s in plan_v2.steps if s.sql]
    assert v2_sqls == pg_snapshot(name="v2_online_sql")

    uniq_idx = [s for s in plan_v2.steps if s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql]
    uniq_attach = [s for s in plan_v2.steps if s.sql and "UNIQUE USING INDEX" in s.sql]
    assert len(uniq_idx) == 1 and not uniq_idx[0].transactional
    assert len(uniq_attach) == 1 and uniq_attach[0].transactional

    chk_add = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "CHECK (" in s.sql and "NOT VALID" in s.sql
    ]
    chk_val = [
        i
        for i, s in enumerate(plan_v2.steps)
        if s.sql and "VALIDATE CONSTRAINT" in s.sql and "chk_order_amount_nonneg" in s.sql
    ]
    assert len(chk_add) == 1 and len(chk_val) == 1
    assert chk_val[0] > chk_add[0]
    assert plan_v2.steps[chk_val[0]].separate_tx is True

    rec2 = await pg.sync_schema(pg_db, v2_tables, name="v2_online", version="0002_v2_online")
    assert rec2 is not None
    assert rec2.parent_version == "0001_initial"
    assert (await pg.plan_migration(pg_db, v2_tables)).ops == ()
    assert (await pg.check_drift(pg_db, tables=v2_tables)).in_sync

    statuses = await pg_db.all(
        pg.select(OrderStatusTypeV2).order_by(OrderStatusTypeV2.order_status_id.asc())
    )
    assert [s.code for s in statuses] == ["draft", "open", "shipped"]

    acc_v2 = await pg_db.one(pg.select(AccountV2).where(AccountV2.account_id == acc.account_id))
    assert acc_v2.updated_at is not None
    assert acc_v2.nickname is None

    stmt = pg.select(OrderV2).join(AccountV2).order_by(OrderV2.customer_order_id.asc())
    async with pg_db.trace() as tr:
        await pg_db.all(stmt)
    plan_explain = await pg_db.explain(stmt, disable_seqscan=True)
    readme, svg = render_scenario_readme(
        title="PostgreSQL 18+ Self-Hosted `_pgdorm` Migrations",
        overview=(
            "Pure-Python, functional data-oriented migration engine self-hosted in `_pgdorm` "
            "using top-level `pg.Table`/`pg.TypeTable` models, read-only `pg_catalog` ORM models, "
            "1-RTT PG 18 catalog introspection, 3-way drift detection, PG 18 online "
            "`NOT NULL NOT VALID` / `CONCURRENTLY` DDL, and a zero-dependency stdlib CLI."
        ),
        tables=[OrderStatusTypeV2, AccountV2, OrderV2, AuditLog, RoomBooking],
        records=[
            SpecRecord(
                test_name="v2 Joined Query After Online Migration",
                sql=pg_db.compile(stmt).sql,
                rtts=tr.rtts,
                plan_summary=plan_explain.summary(),
            )
        ],
        test_file="test_migrations.py",
    )
    write_or_check_readme(
        Path(__file__).with_name("README.md"),
        readme,
        svg_content=svg,
        update=bool(request.config.getoption("--update-readmes")),
        check=bool(request.config.getoption("--check-readmes")),
    )


# ---------------------------------------------------------------------------
# Read-only `pg_catalog` ORM models (System tables as first-class pg.Table)
# ---------------------------------------------------------------------------


async def test_readonly_pg_catalog_system_tables_as_orm_models(pg_db: TestDB) -> None:
    await pg.sync_schema(pg_db, (OrderStatusType, Account, Order), version="0001")

    # Query `pg_catalog.pg_namespace` directly via ReadPool -> hydrated slotted PgNamespace!
    ro = pg_db.read_only()
    ns = await ro.one(pg.select(pg.PgNamespace).where(pg.PgNamespace.nspname == pg_db.schema))
    assert isinstance(ns, pg.PgNamespace)
    assert ns.nspname == pg_db.schema
    assert ns.oid > 0

    # ORM JOIN across `pg_class` -> `pg_namespace` (using declared FK, zero raw SQL!).
    rel_rows = await ro.all(
        pg.select(pg.PgClass)
        .join(pg.PgNamespace)
        .where((pg.PgNamespace.nspname == pg_db.schema) & (pg.PgClass.relkind == "r"))
        .order_by(pg.PgClass.relname.asc())
    )
    assert [r.relname for r in rel_rows] == ["account", "customer_order", "order_status"]

    # Query PG 18 `pg_constraint` (`contype = 'n'` NOT NULL) & `pg_index` directly!
    nn_rows = await ro.all(
        pg.select(pg.PgConstraint)
        .join(pg.PgClass)
        .where(
            (pg.PgClass.relnamespace == ns.oid)
            & (pg.PgClass.relname == "account")
            & (pg.PgConstraint.contype == "n")
        )
    )
    assert len(nn_rows) >= 4
    assert all(c.convalidated for c in nn_rows)

    # `read_only=True` tables reject both DML mutations AND DDL generation loudly!
    with pytest.raises(pg.UnsafeDmlError):
        pg.insert(pg.PgClass)
    with pytest.raises(pg.UnsafeDmlError):
        pg.update(pg.PgNamespace)
    with pytest.raises(pg.UnsafeDmlError):
        pg.delete(pg.PgConstraint)
    with pytest.raises(pg.SchemaLintError):
        await pg_db.create_all(pg.PgNamespace)

    # Passing read_only=True tables to snapshot_from_tables safely ignores them.
    snap = pg.snapshot_from_tables(Account, pg.PgClass, pg.PgNamespace, schema=pg_db.schema)
    assert list(snap.tables) == ["account"]


# ---------------------------------------------------------------------------
# Scenarios 3 & 4: PG 18 Online NOT NULL (contype='n') + separate-tx boundary
# ---------------------------------------------------------------------------


async def test_pg18_online_not_null_and_separate_tx_boundary(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    class ProfileV1(pg.Table, name="profile"):
        profile_id: pg.Col[int] = pg.pk(default=pg.identity())
        bio: pg.Col[str | None] = pg.col(default=None)

    class ProfileV2(pg.Table, name="profile"):
        profile_id: pg.Col[int] = pg.pk(default=pg.identity())
        bio: pg.Col[str]

    await pg.sync_schema(pg_db, (ProfileV1,), version="0001")
    await pg_db.execute(pg.insert(ProfileV1).values(ProfileV1(bio="hello")))

    plan = await pg.plan_migration(pg_db, (ProfileV2,), version="0002", name="bio_not_null")
    assert len(plan.steps) == 2
    assert "ADD CONSTRAINT" in (plan.steps[0].sql or "")
    assert "NOT NULL" in (plan.steps[0].sql or "")
    assert "NOT VALID" in (plan.steps[0].sql or "")
    assert plan.steps[0].lock_mode is pg.LockMode.ACCESS_EXCLUSIVE
    assert "VALIDATE CONSTRAINT" in (plan.steps[1].sql or "")
    assert plan.steps[1].separate_tx is True
    assert plan.steps[1].lock_mode is pg.LockMode.SHARE_UPDATE_EXCLUSIVE
    assert [normalize_sql_for_docs(s.sql or "") for s in plan.steps] == pg_snapshot(
        name="pg18_online_not_null"
    )

    await pg.sync_schema(pg_db, (ProfileV2,), version="0002", name="bio_not_null")

    # Verify PG 18 catalog via our read-only `PgConstraint` ORM model!
    ns = await pg_db.one(pg.select(pg.PgNamespace).where(pg.PgNamespace.nspname == pg_db.schema))
    nn = await pg_db.one(
        pg.select(pg.PgConstraint)
        .join(pg.PgClass)
        .where(
            (pg.PgClass.relnamespace == ns.oid)
            & (pg.PgClass.relname == "profile")
            & (pg.PgConstraint.contype == "n")
            & (pg.PgConstraint.conname == "profile_bio_not_null")
        )
    )
    assert nn.convalidated is True
    assert (await pg.plan_migration(pg_db, (ProfileV2,))).ops == ()


# ---------------------------------------------------------------------------
# Scenarios 5 & 6: Invalid CONCURRENTLY index & unvalidated constraint recovery
# ---------------------------------------------------------------------------


async def test_invalid_concurrent_index_and_unvalidated_constraint_recovery(
    pg_db: TestDB,
) -> None:
    class Tag(pg.Table, name="tag"):
        tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str]
        label: pg.Col[str | None] = pg.col(default=None)

    await pg.sync_schema(pg_db, (Tag,), version="0001")
    await pg_db.execute(
        pg.insert_many(Tag, [Tag(slug="dup", label="a"), Tag(slug="dup", label="b")])
    )
    broken_idx_plan = pg.compile_plan(
        [pg.create_index(Tag, Tag.slug, name="idx_tag_slug_broken", unique=True)],
        schema=pg_db.schema,
        online=True,
    )
    assert broken_idx_plan.steps[0].sql is not None
    with pytest.raises(pg.UniqueViolationError):
        await pg_db._execute_ddl(broken_idx_plan.steps[0].sql)

    nn_not_valid_plan = pg.compile_plan(
        [pg.set_not_null(Tag.label, constraint_name="tag_label_not_null")],
        schema=pg_db.schema,
        online=True,
    )
    assert nn_not_valid_plan.steps[0].sql is not None
    await pg_db._execute_ddl(nn_not_valid_plan.steps[0].sql)

    report = await pg.check_drift(pg_db, tables=(Tag,))
    assert not report.in_sync
    assert ("tag", "idx_tag_slug_broken") in report.invalid_indexes
    assert ("tag", "tag_label_not_null") in report.unvalidated_constraints

    await pg_db.execute(pg.delete(Tag).where(Tag.tag_id == 2))

    class TagV2(pg.Table, name="tag"):
        tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str]
        label: pg.Col[str]

    plan = await pg.plan_migration(pg_db, (TagV2,), version="0002", name="recover")
    op_kinds = [op.op_kind for op in plan.ops]
    assert "drop_index" in op_kinds
    assert "validate_constraint" in op_kinds

    await pg.sync_schema(pg_db, (TagV2,), version="0002", name="recover", allow_drift=True)
    final_drift = await pg.check_drift(pg_db, tables=(TagV2,))
    assert final_drift.in_sync
    assert final_drift.invalid_indexes == ()
    assert final_drift.unvalidated_constraints == ()


# ---------------------------------------------------------------------------
# Scenarios 7, 8 & 9: Volatile defaults, STORED vs VIRTUAL, type widenings, guards
# ---------------------------------------------------------------------------


async def test_hazards_volatile_defaults_stored_generated_widenings_and_guards(
    pg_db: TestDB,
) -> None:
    class ItemV1(pg.Table, name="item"):
        item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
        price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
        qty: pg.Col[pg.Int4]
        rank: pg.Col[pg.Int4] = pg.col(default=0)
        legacy: pg.Col[str | None] = pg.col(default=None)

    await pg.sync_schema(pg_db, (ItemV1,), version="0001")

    class ItemVolatile(pg.Table, name="item"):
        item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[Annotated[str, pg.MaxLen(length=16)]]
        price: pg.Col[Annotated[Decimal, pg.Numeric(precision=8, scale=2)]]
        qty: pg.Col[pg.Int4]
        rank: pg.Col[pg.Int4] = pg.col(default=0)
        legacy: pg.Col[str | None] = pg.col(default=None)
        tok: pg.Col[UUID] = pg.col(default=pg.uuidv7())
        stored_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
            "price * qty", mode="stored"
        )
        virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=10, scale=2)]] = pg.generated(
            "price * qty", mode="virtual"
        )

    p_vol = await pg.plan_migration(pg_db, (ItemVolatile,))
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    with pytest.raises(pg.UnsafeMigrationError):
        await pg.sync_schema(pg_db, (ItemVolatile,))

    class ItemWidened(pg.Table, name="item"):
        item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str]
        price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
        qty: pg.Col[pg.Int4]
        rank: pg.Col[pg.Int4] = pg.col(default=0)
        legacy: pg.Col[str | None] = pg.col(default=None)
        virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.generated(
            "price * qty", mode="virtual"
        )

    p_wide = await pg.plan_migration(pg_db, (ItemWidened,), version="0002", name="safe_widen")
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    await pg.sync_schema(pg_db, (ItemWidened,), version="0002", name="safe_widen")
    assert (await pg.plan_migration(pg_db, (ItemWidened,))).ops == ()

    class ItemDestructive(pg.Table, name="item"):
        item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str]
        price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
        qty: pg.Col[pg.Int4]
        rank: pg.Col[int] = pg.col(default=0)
        virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.generated(
            "price * qty", mode="virtual"
        )

    with pytest.raises(pg.UnsafeMigrationError) as exc_info:
        await pg.sync_schema(pg_db, (ItemDestructive,), version="0003")
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await pg.sync_schema(pg_db, (ItemDestructive,), version="0003", allow_destructive=True)
    assert (await pg.plan_migration(pg_db, (ItemDestructive,))).ops == ()

    with pytest.raises(pg.UnsafeMigrationError):
        await pg.sync_schema(pg_db, (), version="0004")
    await pg.sync_schema(pg_db, (), version="0004", allow_destructive=True)
    assert (await pg.introspect_schema(pg_db, pg_db.schema)).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    class ReservedOrder(pg.Table, name="order"):
        order_id: pg.Col[int] = pg.pk(default=pg.identity())
        from_src: pg.Col[str] = pg.col(default="web")
        CamelCase: pg.Col[str | None] = pg.col(default=None)

    class Employee(pg.Table, name="employee"):
        employee_id: pg.Col[int] = pg.pk(default=pg.identity())
        manager_id: pg.Col[int | None] = pg.col(default=None)

    class VeryLongChildTable(
        pg.Table,
        name="very_long_enterprise_order_fulfillment_audit_record",
    ):
        very_long_enterprise_order_fulfillment_audit_record_id: pg.Col[int] = pg.pk(
            default=pg.identity()
        )
        order_id: pg.Col[int] = pg.fk(ReservedOrder.order_id, on_delete="cascade")

    class MetricEvent(
        pg.Table,
        name="metric_event",
        partition_by=pg.PartitionBy(strategy="range", columns=("occurred_on",)),
    ):
        metric_event_id: pg.Col[int] = pg.pk(default=pg.identity())
        occurred_on: pg.Col[datetime] = pg.pk()
        value: pg.Col[int]

    all_tbls = (ReservedOrder, Employee, VeryLongChildTable, MetricEvent)
    desired = pg.snapshot_from_tables(*all_tbls, schema=pg_db.schema)
    for tsnap in desired.tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await pg.sync_schema(pg_db, all_tbls, version="0001", name="edge_cases")
    assert (await pg.plan_migration(pg_db, all_tbls)).ops == ()

    team_snap = pg.TableSnapshot(
        name="team",
        columns=(
            pg.ColumnSnapshot(name="team_id", pg_type="bigint", primary_key=True, identity=True),
            pg.ColumnSnapshot(name="lead_member_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="team_lead_member_id_fkey",
                columns=("lead_member_id",),
                ref_schema=pg_db.schema,
                ref_table="member",
                ref_columns=("member_id",),
            ),
        ),
    )
    member_snap = pg.TableSnapshot(
        name="member",
        columns=(
            pg.ColumnSnapshot(name="member_id", pg_type="bigint", primary_key=True, identity=True),
            pg.ColumnSnapshot(name="team_id", pg_type="bigint", nullable=True),
        ),
        foreign_keys=(
            pg.FkSnapshot(
                name="member_team_id_fkey",
                columns=("team_id",),
                ref_schema=pg_db.schema,
                ref_table="team",
                ref_columns=("team_id",),
            ),
        ),
    )
    emp_self_fk = pg.FkSnapshot(
        name="employee_manager_id_fkey",
        columns=("manager_id",),
        ref_schema=pg_db.schema,
        ref_table="employee",
        ref_columns=("employee_id",),
    )
    cyc_ops = pg.diff_snapshots(
        pg.SchemaSnapshot(schema=pg_db.schema, tables={}),
        pg.SchemaSnapshot(schema=pg_db.schema, tables={"team": team_snap, "member": member_snap}),
    )

    m0002 = pg.Migration(
        version="0002",
        name="circular_and_part_idx",
        ops=(
            *cyc_ops,
            pg.AddForeignKey(table="employee", fk=emp_self_fk),
            pg.create_index(MetricEvent, MetricEvent.value),
        ),
    )
    applied = await pg.upgrade_schema(pg_db, [m0002])
    assert len(applied) == 1
    steps = await pg.migration_steps(pg_db, migration_id=applied[0].migration_id)
    part_idx_steps = [s for s in steps if s.op_kind == "create_index"]
    assert len(part_idx_steps) == 1
    assert part_idx_steps[0].transactional is True
    assert "CONCURRENTLY" not in (part_idx_steps[0].sql_text or "")


async def test_chained_ops_new_table_index_and_rename_chain(pg_db: TestDB) -> None:
    new_snap = pg.TableSnapshot(
        name="widget",
        columns=(
            pg.ColumnSnapshot(name="widget_id", pg_type="bigint", primary_key=True, identity=True),
            pg.ColumnSnapshot(name="old_title", pg_type="text"),
        ),
    )
    m0001 = pg.Migration(
        version="0001",
        name="chained",
        ops=(
            pg.CreateTable(table=new_snap),
            pg.create_index("widget", "old_title", name="idx_widget_title"),
            pg.rename_table(old="widget", new="gadget"),
            pg.rename_column("gadget", old="old_title", new="title"),
            pg.create_index("gadget", "title", name="idx_gadget_title"),
        ),
    )
    applied = await pg.upgrade_schema(pg_db, [m0001], allow_breaking=True)
    steps = await pg.migration_steps(pg_db, migration_id=applied[0].migration_id)
    assert all("CONCURRENTLY" not in (s.sql_text or "") for s in steps)
    snap = await pg.introspect_schema(pg_db, pg_db.schema)
    assert "gadget" in snap.tables
    assert "title" in snap.tables["gadget"].column_map()


# ---------------------------------------------------------------------------
# Scenarios 14, 15, 16 & 17: Drift, lock_timeout 55P03 + retry, lease lock, partial failure
# ---------------------------------------------------------------------------


async def test_three_way_drift_detection(pg_db: TestDB) -> None:
    await pg.sync_schema(pg_db, (Account,), version="0001")
    assert (await pg.check_drift(pg_db, tables=(Account,))).in_sync

    rogue_plan = pg.compile_plan(
        [
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="rogue", pg_type="text", nullable=True),
            )
        ],
        schema=pg_db.schema,
    )
    assert rogue_plan.steps[0].sql is not None
    await pg_db._execute_ddl(rogue_plan.steps[0].sql)
    report = await pg.check_drift(pg_db, tables=(Account,))
    assert not report.in_sync
    assert any(item.table == "account" and item.kind == "add_column" for item in report.items)

    with pytest.raises(pg.DriftError):
        await pg.sync_schema(pg_db, (Account,), version="0002")

    await pg.sync_schema(
        pg_db, (Account,), version="0002", allow_drift=True, allow_destructive=True
    )
    assert (await pg.check_drift(pg_db, tables=(Account,))).in_sync


async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    await pg.sync_schema(pg_db, (Account,), version="0001")

    class AccountAdd(pg.Table, name="account"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
        full_name: pg.Col[str] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        bio: pg.Col[str | None] = pg.col(default=None)

    blocker_pool = await pg.Pool.connect(
        pg_info.dsn, max_size=2, search_path=pg_db.schema, pool_mode=pg_info.pool_mode
    )
    try:
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            with pytest.raises(pg.MigrationLockError):
                await pg.sync_schema(
                    pg_db,
                    (AccountAdd,),
                    version="0002_blocked",
                    lock_timeout="100ms",
                    lock_retries=1,
                )

        gate = asyncio.Event()
        release = asyncio.Event()

        async def _brief_blocker() -> None:
            async with blocker_pool.transaction() as btx:
                await btx.all(pg.select(Account))
                gate.set()
                await release.wait()

        task = asyncio.create_task(_brief_blocker())
        await gate.wait()

        async def _release_soon() -> None:
            await asyncio.sleep(0.15)
            release.set()

        rel_task = asyncio.create_task(_release_soon())
        rec = await pg.sync_schema(
            pg_db,
            (AccountAdd,),
            version="0002_retried",
            lock_timeout="120ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        await asyncio.gather(task, rel_task)
        assert rec is not None and rec.migration_status_id is pg.MigrationStatusEnum.APPLIED
    finally:
        await blocker_pool.close()


async def test_pgbouncer_safe_lease_lock_and_expired_lease_reclaim(pg_db: TestDB) -> None:
    await pg.sync_schema(pg_db, (Account,), version="0001")

    # Insert an active RUNNING row directly via our typed `MigrationRecord` ORM model!
    await pg_db.execute(
        pg.insert(pg.MigrationRecord).values(
            pg.MigrationRecord(
                target_schema=pg_db.schema,
                version="0002_lock",
                name="active",
                migration_mode_id=pg.MigrationModeEnum.SYNC,
                migration_status_id=pg.MigrationStatusEnum.RUNNING,
                checksum="abc",
                ops_json=[],
                schema_snapshot={},
                locked_by="other:999",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )
        )
    )

    class AccountNext(pg.Table, name="account"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
        full_name: pg.Col[str] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        extra: pg.Col[str | None] = pg.col(default=None)

    with pytest.raises(pg.MigrationLockError):
        await pg.sync_schema(pg_db, (AccountNext,), version="0002_contend")

    # Expire the lease via typed ORM update -> sync_schema reclaims it cleanly!
    await pg_db.execute(
        pg.update(pg.MigrationRecord)
        .set(lease_expires_at=datetime.now(UTC) - timedelta(minutes=5))
        .where(
            (pg.MigrationRecord.target_schema == pg_db.schema)
            & (pg.MigrationRecord.version == "0002_lock")
        )
    )
    rec = await pg.sync_schema(pg_db, (AccountNext,), version="0002_reclaimed")
    assert rec is not None and rec.migration_status_id is pg.MigrationStatusEnum.APPLIED


async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    await pg.sync_schema(pg_db, (Account,), version="0001")
    await pg_db.execute(
        pg.insert_many(
            Account,
            [
                Account(email="dup1@example.com", full_name="Dup"),
                Account(email="dup2@example.com", full_name="Dup"),
            ],
        )
    )

    m_fail = pg.Migration(
        version="0002",
        name="partial_fail",
        ops=(
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pg.create_index(Account, Account.full_name, name="idx_dup_fail", unique=True),
        ),
    )

    with pytest.raises(pg.PostgresError):
        await pg.upgrade_schema(pg_db, [m_fail])

    hist = await pg.migration_history(pg_db)
    failed = hist[-1]
    assert failed.migration_status_id is pg.MigrationStatusEnum.FAILED
    assert failed.error_detail is not None
    steps = await pg.migration_steps(pg_db, migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].migration_status_id is pg.MigrationStatusEnum.APPLIED
    assert steps[1].migration_status_id is pg.MigrationStatusEnum.FAILED
    events = await pg.migration_events(pg_db, migration_id=failed.migration_id)
    assert any(e.migration_event_type_id is pg.MigrationEventTypeEnum.STEP_FAIL for e in events)

    m_fixed = pg.Migration(
        version="0002",
        name="partial_fail",
        ops=(pg.analyze_table(Account),),
    )
    applied = await pg.upgrade_schema(pg_db, [m_fixed])
    assert len(applied) == 1 and applied[0].migration_status_id is pg.MigrationStatusEnum.APPLIED


# ---------------------------------------------------------------------------
# Scenarios 18 & 19: Mode B pg.Migration, RenameColumn, RunPython, checksum, baseline
# ---------------------------------------------------------------------------


async def test_versioned_migration_rename_run_python_checksum_and_render(pg_db: TestDB) -> None:
    plan1 = await pg.plan_migration(pg_db, (Account,), version="0001", name="init_accounts")

    # Verify render_python_migration() emits valid executable Python Migration value!
    rendered_src = pg.render_python_migration(plan1, var_name="M0001_INIT")
    ns: dict[str, Any] = {}
    exec(rendered_src, ns)
    m0001 = ns["M0001_INIT"]
    assert isinstance(m0001, pg.Migration)

    class AccountRenamed(pg.Table, name="account"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[str] = pg.col(unique=True)
        display_name: pg.Col[str] = pg.col()

    async def _backfill_display(tx: pg.Transaction) -> None:
        await tx.execute(
            pg.update(AccountRenamed)
            .set(display_name=pg.func("upper", AccountRenamed.display_name))
            .allow_full_table(reason="uppercase display_name during migration")
        )

    m0002 = pg.Migration(
        version="0002",
        name="rename_and_backfill",
        ops=(
            pg.rename_column(Account, old="full_name", new="display_name"),
            pg.RunPython(name="upper_display", fn=_backfill_display),
        ),
    )

    applied1 = await pg.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1
    await pg_db.execute(
        pg.insert(Account).values(Account(email="grace@example.com", full_name="Grace"))
    )

    applied2 = await pg.upgrade_schema(pg_db, [m0001, m0002], allow_breaking=True)
    assert len(applied2) == 1 and applied2[0].version == "0002"

    rows = await pg_db.all(pg.select(AccountRenamed).columns(AccountRenamed.display_name))
    assert rows == [("GRACE",)]

    m0002_tampered = pg.Migration(
        version="0002",
        name="rename_and_backfill",
        ops=(pg.rename_column(Account, old="full_name", new="other_name"),),
    )
    with pytest.raises(pg.ChecksumMismatchError):
        await pg.upgrade_schema(pg_db, [m0001, m0002_tampered], allow_breaking=True)

    with pytest.raises(pg.HistoryDivergenceError):
        await pg.upgrade_schema(pg_db, [m0001])


async def test_baseline_adoption_and_pre_baseline_skip(pg_db: TestDB) -> None:
    await pg_db.create_all(OrderStatusType, Account, Order)
    base = await pg.baseline_schema(
        pg_db,
        (OrderStatusType, Account, Order),
        version="0002_baseline",
        name="existing_prod",
    )
    assert base.migration_mode_id is pg.MigrationModeEnum.BASELINE
    assert (await pg.check_drift(pg_db, tables=(OrderStatusType, Account, Order))).in_sync
    assert (await pg.plan_migration(pg_db, (OrderStatusType, Account, Order))).ops == ()

    async def _must_not_run(_tx: pg.Transaction) -> None:
        raise AssertionError("pre-baseline migration must be skipped")

    m_old = pg.Migration(
        version="0001",
        name="pre_baseline_ignored",
        ops=(pg.RunPython(name="must_be_skipped", fn=_must_not_run),),
    )
    m_next = pg.Migration(
        version="0003",
        name="post_baseline_col",
        ops=(
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="locale", pg_type="text", nullable=True),
            ),
        ),
    )
    applied = await pg.upgrade_schema(pg_db, [m_old, m_next])
    assert [r.version for r in applied] == ["0003"]
    assert (
        "locale" in (await pg.introspect_schema(pg_db, pg_db.schema)).tables["account"].column_map()
    )


# ---------------------------------------------------------------------------
# Bonus Scenario 21: Migration functions statically reject ReadPool in `ty`
# ---------------------------------------------------------------------------


def test_migration_functions_reject_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "\n".join(
            [
                "import pgdorm as pg",
                "from tests.migrations.schema import Account",
                "",
                "async def bad(ro: pg.ReadPool) -> None:",
                "    await pg.sync_schema(ro, (Account,))",
                "    await pg.upgrade_schema(ro, ())",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--extra-search-path",
            str(_REPO_ROOT / "python"),
            "--extra-search-path",
            str(_REPO_ROOT),
            str(bad),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "invalid-argument-type" in (proc.stdout + proc.stderr)
