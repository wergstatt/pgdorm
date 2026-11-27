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
# Scenarios 1 & 2: Zero-file sync(), 0-op idempotency, additive online v1->v2
# ---------------------------------------------------------------------------


async def test_sync_lifecycle_idempotency_and_online_v2_evolution(
    pg_db: TestDB,
    pg_snapshot: Any,
    request: pytest.FixtureRequest,
) -> None:
    v1_tables = (OrderStatusType, Account, Order, RoomBooking)
    m1 = pg.Migrator(pg_db, tables=v1_tables, ledger_schema=pg_db.schema)

    plan_v1 = await m1.plan(name="initial", version="0001_initial")
    assert not plan_v1.is_empty
    assert not plan_v1.hazards

    rec1 = await m1.sync(name="initial", version="0001_initial")
    assert rec1 is not None
    assert rec1.status is pg.MigrationStatusEnum.APPLIED
    assert rec1.mode is pg.MigrationModeEnum.SYNC

    # Golden rule of diffing: immediate re-plan after sync must yield 0 ops!
    replan = await m1.plan()
    assert replan.ops == ()
    assert await m1.sync() is None
    assert (await m1.drift()).in_sync

    # Verify normalized DB-encoded ledger tables recorded steps + events.
    steps_v1 = await m1.steps(migration_id=rec1.migration_id)
    events_v1 = await m1.events(migration_id=rec1.migration_id)
    assert len(steps_v1) == len(plan_v1.steps)
    assert all(s.status is pg.MigrationStatusEnum.APPLIED for s in steps_v1)
    assert events_v1[0].event_type is pg.MigrationEventTypeEnum.START
    assert events_v1[-1].event_type is pg.MigrationEventTypeEnum.COMPLETE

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
    m2 = pg.Migrator(pg_db, tables=v2_tables, ledger_schema=pg_db.schema)
    plan_v2 = await m2.plan(name="v2_online", version="0002_v2_online")
    assert not plan_v2.has_destructive
    assert not plan_v2.has_breaking

    v2_sqls = [normalize_sql_for_docs(s.sql) for s in plan_v2.steps if s.sql]
    assert v2_sqls == pg_snapshot(name="v2_online_sql")

    # Online UNIQUE uses CONCURRENTLY index (non-tx) + ADD CONSTRAINT ... USING INDEX (tx).
    uniq_idx = [s for s in plan_v2.steps if s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql]
    uniq_attach = [s for s in plan_v2.steps if s.sql and "UNIQUE USING INDEX" in s.sql]
    assert len(uniq_idx) == 1 and not uniq_idx[0].transactional
    assert len(uniq_attach) == 1 and uniq_attach[0].transactional

    # Online CHECK uses NOT VALID followed by SEPARATE-TX VALIDATE CONSTRAINT!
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

    rec2 = await m2.sync(name="v2_online", version="0002_v2_online")
    assert rec2 is not None
    assert rec2.parent_version == "0001_initial"
    assert (await m2.plan()).ops == ()
    assert (await m2.drift()).in_sync

    # Verify TypeTable v2 seed upserted SHIPPED and existing rows survived intact.
    statuses = await pg_db.all(
        pg.select(OrderStatusTypeV2).order_by(OrderStatusTypeV2.order_status_id.asc())
    )
    assert [s.code for s in statuses] == ["draft", "open", "shipped"]

    acc_v2 = await pg_db.one(pg.select(AccountV2).where(AccountV2.account_id == acc.account_id))
    assert acc_v2.updated_at is not None
    assert acc_v2.nickname is None

    # Generate README & ERD for tests/migrations/
    stmt = pg.select(OrderV2).join(AccountV2).order_by(OrderV2.customer_order_id.asc())
    async with pg_db.trace() as tr:
        await pg_db.all(stmt)
    plan_explain = await pg_db.explain(stmt, disable_seqscan=True)
    readme, svg = render_scenario_readme(
        title="PostgreSQL 18+ DB-Encoded Migrations",
        overview=(
            "Pure-Python, DB-encoded migration engine dogfooding normalized `pg.Table` ledger "
            "models, 1-RTT PG 18 `pg_catalog` introspection, 3-way drift detection, PG 18 online "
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

    m1 = pg.Migrator(pg_db, tables=(ProfileV1,), ledger_schema=pg_db.schema)
    await m1.sync(version="0001")
    await pg_db.execute(pg.insert(ProfileV1).values(ProfileV1(bio="hello")))

    m2 = pg.Migrator(pg_db, tables=(ProfileV2,), ledger_schema=pg_db.schema)
    plan = await m2.plan(version="0002", name="bio_not_null")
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

    await m2.sync(version="0002", name="bio_not_null")

    # Verify PG 18 catalog has contype='n' and convalidated=true!
    rows = await pg_db.query_raw(
        "SELECT c.conname, c.convalidated "
        "FROM pg_catalog.pg_constraint c "
        "JOIN pg_catalog.pg_class t ON t.oid = c.conrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace "
        f"WHERE n.nspname = '{pg_db.schema}' AND t.relname = 'profile' AND c.contype = 'n' "
        "AND c.conname = 'profile_bio_not_null'"
    )
    assert rows == [("profile_bio_not_null", True)]
    assert (await m2.plan()).ops == ()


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

    m = pg.Migrator(pg_db, tables=(Tag,), ledger_schema=pg_db.schema)
    await m.sync(version="0001")
    # Insert duplicate slugs so CREATE UNIQUE INDEX CONCURRENTLY fails and leaves indisvalid=false.
    await pg_db.execute(
        pg.insert_many(Tag, [Tag(slug="dup", label="a"), Tag(slug="dup", label="b")])
    )
    with pytest.raises(pg.UniqueViolationError):
        await pg_db.execute_raw(
            f'CREATE UNIQUE INDEX CONCURRENTLY "idx_tag_slug_broken" '
            f'ON "{pg_db.schema}"."tag" ("slug")'
        )

    # Also leave a pending PG 18 NOT NULL NOT VALID (convalidated = false).
    await pg_db.execute_raw(
        f'ALTER TABLE "{pg_db.schema}"."tag" '
        'ADD CONSTRAINT "tag_label_not_null" NOT NULL "label" NOT VALID'
    )

    report = await m.drift()
    assert not report.in_sync
    assert ("tag", "idx_tag_slug_broken") in report.invalid_indexes
    assert ("tag", "tag_label_not_null") in report.unvalidated_constraints

    # Clean duplicate and sync against TagV2 (where label is NOT NULL): recovers both cleanly!
    await pg_db.execute(pg.delete(Tag).where(Tag.tag_id == 2))

    class TagV2(pg.Table, name="tag"):
        tag_id: pg.Col[int] = pg.pk(default=pg.identity())
        slug: pg.Col[str]
        label: pg.Col[str]

    m2 = pg.Migrator(pg_db, tables=(TagV2,), ledger_schema=pg_db.schema)
    plan = await m2.plan(version="0002", name="recover")
    op_kinds = [op.op_kind for op in plan.ops]
    assert "drop_index" in op_kinds
    assert "validate_constraint" in op_kinds

    await m2.sync(version="0002", name="recover", allow_drift=True)
    final_drift = await m2.drift()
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

    m1 = pg.Migrator(pg_db, tables=(ItemV1,), ledger_schema=pg_db.schema)
    await m1.sync(version="0001")

    # 1. Volatile default & STORED generated column raise BREAKING hazards; VIRTUAL is SAFE!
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

    m_vol = pg.Migrator(pg_db, tables=(ItemVolatile,), ledger_schema=pg_db.schema)
    p_vol = await m_vol.plan()
    hazard_codes = {h.code for h in p_vol.hazards}
    assert "volatile_column_default_rewrite" in hazard_codes
    assert "stored_generated_column_rewrite" in hazard_codes
    with pytest.raises(pg.UnsafeMigrationError):
        await m_vol.sync()

    # 2. Safe zero-rewrite widenings (varchar(16) -> text, numeric(8,2) -> numeric(12,2)) + VIRTUAL!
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

    m_wide = pg.Migrator(pg_db, tables=(ItemWidened,), ledger_schema=pg_db.schema)
    p_wide = await m_wide.plan(version="0002", name="safe_widen")
    assert not p_wide.has_destructive
    assert not p_wide.has_breaking
    await m_wide.sync(version="0002", name="safe_widen")
    assert (await m_wide.plan()).ops == ()

    # 3. Table-rewriting type change (int4 -> int8) AND DropColumn are blocked unless opted in!
    class ItemDestructive(pg.Table, name="item"):
        item_id: pg.Col[int] = pg.pk(default=pg.identity())
        code: pg.Col[str]
        price: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]]
        qty: pg.Col[pg.Int4]
        rank: pg.Col[int] = pg.col(default=0)
        virt_total: pg.Col[Annotated[Decimal, pg.Numeric(precision=12, scale=2)]] = pg.generated(
            "price * qty", mode="virtual"
        )

    m_dest = pg.Migrator(pg_db, tables=(ItemDestructive,), ledger_schema=pg_db.schema)
    with pytest.raises(pg.UnsafeMigrationError) as exc_info:
        await m_dest.sync(version="0003")
    codes = {h.code for h in exc_info.value.hazards}
    assert "drop_column" in codes
    assert "alter_column_type_rewrite" in codes

    await m_dest.sync(version="0003", allow_destructive=True)
    assert (await m_dest.plan()).ops == ()

    # 4. DropTable is blocked unless allow_destructive=True.
    m_drop = pg.Migrator(pg_db, tables=(), ledger_schema=pg_db.schema)
    with pytest.raises(pg.UnsafeMigrationError):
        await m_drop.sync(version="0004")
    await m_drop.sync(version="0004", allow_destructive=True)
    assert (await m_drop.introspect()).tables == {}


# ---------------------------------------------------------------------------
# Scenarios 10, 11, 12 & 13: Circular FKs, self-FKs, quoted/>63B idents, chained ops, partitions
# ---------------------------------------------------------------------------


async def test_circular_fks_self_fks_long_idents_and_partitioned_tables(pg_db: TestDB) -> None:
    # SQL-reserved & mixed-case identifiers + >63-byte FK index name!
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
    m = pg.Migrator(pg_db, tables=all_tbls, ledger_schema=pg_db.schema)
    for tsnap in m.desired_snapshot().tables.values():
        for idx in tsnap.indexes:
            assert len(idx.name.encode("utf-8")) <= 63
    await m.sync(version="0001", name="edge_cases")
    assert (await m.plan()).ops == ()

    # Mutual circular FK pair (team -> member AND member -> team) + self-FK (employee -> employee)!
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

    class M0002CircularAndPartitionIdx(pg.Migration):
        version = "0002"
        name = "circular_and_part_idx"
        ops = (
            *cyc_ops,
            pg.AddForeignKey(table="employee", fk=emp_self_fk),
            pg.create_index(MetricEvent, MetricEvent.value),
        )

    applied = await m.upgrade([M0002CircularAndPartitionIdx])
    assert len(applied) == 1
    steps = await m.steps(migration_id=applied[0].migration_id)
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

    class M0001Chained(pg.Migration):
        version = "0001"
        name = "chained"
        ops = (
            pg.CreateTable(table=new_snap),
            # Index on newly created table skips CONCURRENTLY safely (table is empty & uncommitted).
            pg.create_index("widget", "old_title", name="idx_widget_title"),
            pg.rename_table(old="widget", new="gadget"),
            pg.rename_column("gadget", old="old_title", new="title"),
            pg.create_index("gadget", "title", name="idx_gadget_title"),
        )

    m = pg.Migrator(pg_db, tables=(), ledger_schema=pg_db.schema)
    applied = await m.upgrade([M0001Chained], allow_breaking=True)
    steps = await m.steps(migration_id=applied[0].migration_id)
    # Both indexes are on a table created in this same migration -> transactional, no CONCURRENTLY!
    assert all("CONCURRENTLY" not in (s.sql_text or "") for s in steps)
    snap = await m.introspect()
    assert "gadget" in snap.tables
    assert "title" in snap.tables["gadget"].column_map()


# ---------------------------------------------------------------------------
# Scenarios 14, 15, 16 & 17: Drift, lock_timeout 55P03 + retry, lease lock, partial failure
# ---------------------------------------------------------------------------


async def test_three_way_drift_detection(pg_db: TestDB) -> None:
    m = pg.Migrator(pg_db, tables=(Account,), ledger_schema=pg_db.schema)
    await m.sync(version="0001")
    assert (await m.drift()).in_sync

    # Out-of-band manual DDL via raw SQL!
    await pg_db.execute_raw(f'ALTER TABLE "{pg_db.schema}"."account" ADD COLUMN rogue TEXT')
    report = await m.drift()
    assert not report.in_sync
    assert any(item.table == "account" and item.kind == "add_column" for item in report.items)

    with pytest.raises(pg.DriftError):
        await m.sync(version="0002")

    # Explicit opt-in reconciles rogue column cleanly.
    await m.sync(version="0002", allow_drift=True, allow_destructive=True)
    assert (await m.drift()).in_sync


async def test_lock_timeout_fast_fail_and_retry_recovery(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    m = pg.Migrator(
        pg_db,
        tables=(Account,),
        ledger_schema=pg_db.schema,
        lock_timeout="120ms",
        lock_retries=2,
        lock_retry_delay=0.05,
    )
    await m.sync(version="0001")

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
        # Hold ACCESS SHARE on `account` in blocker tx -> ADD COLUMN hits 55P03 fast (no hang!).
        async with blocker_pool.transaction() as btx:
            await btx.all(pg.select(Account))
            m_fast = pg.Migrator(
                pg_db,
                tables=(AccountAdd,),
                ledger_schema=pg_db.schema,
                lock_timeout="100ms",
                lock_retries=1,
            )
            with pytest.raises(pg.MigrationLockError):
                await m_fast.sync(version="0002_blocked")

        # Now release blocker mid-retry -> Migrator retries and succeeds transparently!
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
        m_retry = pg.Migrator(
            pg_db,
            tables=(AccountAdd,),
            ledger_schema=pg_db.schema,
            lock_timeout="120ms",
            lock_retries=5,
            lock_retry_delay=0.08,
        )
        rec = await m_retry.sync(version="0002_retried")
        await asyncio.gather(task, rel_task)
        assert rec is not None and rec.status is pg.MigrationStatusEnum.APPLIED
    finally:
        await blocker_pool.close()


async def test_pgbouncer_safe_lease_lock_and_expired_lease_reclaim(pg_db: TestDB) -> None:
    m = pg.Migrator(pg_db, tables=(Account,), ledger_schema=pg_db.schema)
    await m.sync(version="0001")

    # Insert an active RUNNING row with future lease -> concurrent runner gets MigrationLockError!
    future = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    await pg_db.execute_raw(
        f'INSERT INTO "{pg_db.schema}"."pgdorm_migration" '
        "(target_schema, version, name, pgdorm_migration_mode_id, pgdorm_migration_status_id, "
        "checksum, ops_json, schema_snapshot, locked_by, lease_expires_at) "
        f"VALUES ('{pg_db.schema}', '0002_lock', 'active', 1, 1, 'abc', '[]'::jsonb, "
        f"'{{}}'::jsonb, 'other:999', '{future}'::timestamptz)"
    )

    class AccountNext(pg.Table, name="account"):
        account_id: pg.Col[int] = pg.pk(default=pg.identity())
        email: pg.Col[Annotated[str, pg.MaxLen(length=120)]] = pg.col(unique=True)
        full_name: pg.Col[str] = pg.col()
        active: pg.Col[bool] = pg.col(default=True)
        created_at: pg.Col[datetime] = pg.col(default=pg.now(), server_managed=True)
        extra: pg.Col[str | None] = pg.col(default=None)

    m2 = pg.Migrator(pg_db, tables=(AccountNext,), ledger_schema=pg_db.schema)
    with pytest.raises(pg.MigrationLockError):
        await m2.sync(version="0002_contend")

    # Expire the lease -> Migrator reclaims it cleanly and succeeds!
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    await pg_db.execute_raw(
        f'UPDATE "{pg_db.schema}"."pgdorm_migration" '
        f"SET lease_expires_at = '{past}'::timestamptz WHERE version = '0002_lock'"
    )
    rec = await m2.sync(version="0002_reclaimed")
    assert rec is not None and rec.status is pg.MigrationStatusEnum.APPLIED


async def test_partial_failure_step_audit_and_clean_retry(pg_db: TestDB) -> None:
    m = pg.Migrator(pg_db, tables=(Account,), ledger_schema=pg_db.schema)
    await m.sync(version="0001")

    class M0002PartialFail(pg.Migration):
        version = "0002"
        name = "partial_fail"
        ops = (
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="good_col", pg_type="text", nullable=True),
            ),
            pg.RunSql(
                sql="SELECT 1 / 0",
                description="intentional division by zero",
                transactional=False,
            ),
        )

    with pytest.raises(pg.PostgresError):
        await m.upgrade([M0002PartialFail])

    hist = await m.history()
    failed = hist[-1]
    assert failed.status is pg.MigrationStatusEnum.FAILED
    assert failed.error_detail is not None
    steps = await m.steps(migration_id=failed.migration_id)
    assert len(steps) == 2
    assert steps[0].status is pg.MigrationStatusEnum.APPLIED
    assert steps[1].status is pg.MigrationStatusEnum.FAILED
    events = await m.events(migration_id=failed.migration_id)
    assert any(e.event_type is pg.MigrationEventTypeEnum.STEP_FAIL for e in events)

    # Lease was released on failure: a fixed migration with the same version runs cleanly!
    class M0002Fixed(pg.Migration):
        version = "0002"
        name = "partial_fail"
        ops = (
            pg.RunSql(
                sql=f'ANALYZE "{pg_db.schema}"."account"',
                description="analyze after fix",
            ),
        )

    applied = await m.upgrade([M0002Fixed])
    assert len(applied) == 1 and applied[0].status is pg.MigrationStatusEnum.APPLIED


# ---------------------------------------------------------------------------
# Scenarios 18 & 19: Mode B pg.Migration, RenameColumn, RunPython, checksum, baseline
# ---------------------------------------------------------------------------


async def test_versioned_migration_rename_run_python_checksum_and_render(pg_db: TestDB) -> None:
    m = pg.Migrator(pg_db, tables=(Account,), ledger_schema=pg_db.schema)
    plan1 = await m.plan(version="0001", name="init_accounts")

    # Verify render_python() emits valid executable Python defining a pg.Migration subclass!
    rendered_src = m.render_python(plan1, class_name="M0001Init")
    ns: dict[str, Any] = {}
    exec(rendered_src, ns)
    m0001_cls = ns["M0001Init"]
    assert issubclass(m0001_cls, pg.Migration)

    async def _backfill_display(tx: pg.Transaction) -> None:
        await tx.execute_raw(
            f'UPDATE "{pg_db.schema}"."account" SET display_name = upper(display_name)'
        )

    class M0002RenameAndBackfill(pg.Migration):
        version = "0002"
        name = "rename_and_backfill"
        ops = (
            pg.rename_column(Account, old="full_name", new="display_name"),
            pg.RunPython(name="upper_display", fn=_backfill_display),
        )

    applied1 = await m.upgrade([m0001_cls])
    assert len(applied1) == 1
    await pg_db.execute(
        pg.insert(Account).values(Account(email="grace@example.com", full_name="Grace"))
    )

    applied2 = await m.upgrade([m0001_cls, M0002RenameAndBackfill], allow_breaking=True)
    assert len(applied2) == 1 and applied2[0].version == "0002"

    # Zero data loss + RunPython backfill ran inside Transaction!
    rows = await pg_db.query_raw(f'SELECT display_name FROM "{pg_db.schema}"."account"')
    assert rows == [("GRACE",)]

    # Tampering with an already-applied migration raises ChecksumMismatchError!
    class M0002Tampered(pg.Migration):
        version = "0002"
        name = "rename_and_backfill"
        ops = (pg.rename_column(Account, old="full_name", new="other_name"),)

    with pytest.raises(pg.ChecksumMismatchError):
        await m.upgrade([m0001_cls, M0002Tampered], allow_breaking=True)

    # Dropping an applied migration from local list raises HistoryDivergenceError!
    with pytest.raises(pg.HistoryDivergenceError):
        await m.upgrade([m0001_cls])


async def test_baseline_adoption_and_pre_baseline_skip(pg_db: TestDB) -> None:
    # Existing DB bootstrapped via create_all() with zero migration history.
    await pg_db.create_all(OrderStatusType, Account, Order)
    m = pg.Migrator(pg_db, tables=(OrderStatusType, Account, Order), ledger_schema=pg_db.schema)
    base = await m.baseline(version="0002_baseline", name="existing_prod")
    assert base.mode is pg.MigrationModeEnum.BASELINE
    assert (await m.drift()).in_sync
    assert (await m.plan()).ops == ()

    class M0001Old(pg.Migration):
        version = "0001"
        name = "pre_baseline_ignored"
        ops = (pg.RunSql(sql="SELECT 1 / 0", description="must be skipped"),)

    class M0003PostBaseline(pg.Migration):
        version = "0003"
        name = "post_baseline_col"
        ops = (
            pg.AddColumn(
                table="account",
                column=pg.ColumnSnapshot(name="locale", pg_type="text", nullable=True),
            ),
        )

    applied = await m.upgrade([M0001Old, M0003PostBaseline])
    assert [r.version for r in applied] == ["0003"]
    assert "locale" in (await m.introspect()).tables["account"].column_map()


# ---------------------------------------------------------------------------
# Bonus Scenario 21: Migrator statically rejects ReadPool in `ty`
# ---------------------------------------------------------------------------


def test_migrator_rejects_read_pool_statically_in_ty(tmp_path: Path) -> None:
    bad = tmp_path / "bad_migrator.py"
    bad.write_text(
        "\n".join(
            [
                "import pgdorm as pg",
                "from tests.migrations.schema import Account",
                "",
                "def bad(ro: pg.ReadPool) -> None:",
                "    pg.Migrator(ro, tables=(Account,))",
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
