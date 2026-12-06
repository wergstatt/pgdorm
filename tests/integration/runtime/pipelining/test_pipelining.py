from datetime import date
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
)
from tests.test_support.dorm import Dormitory, RatePlan, Region
from tests.test_support.factories import create_dorm_schema
from tests.test_support.pg_catalog import PgDatabase


def _dorm(code: str, name: str, *, country: str = "DE") -> Dormitory:
    return Dormitory(
        code=code,
        name=name,
        city="Berlin",
        country=country,
        timezone="Europe/Berlin",
        opened_on=date(2025, 1, 1),
    )


@pytest.mark.pool_mode("direct")
async def test_1rtt_transactional_currval_and_rls_local_settings(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(Region, Dormitory, RatePlan)

    # `pgdorm_rls_user` (NOLOGIN NOBYPASSRLS) is provisioned once at container bootstrap.
    await pgm.apply_ddl(
        pg_db,
        pgm.GrantSchema(
            schema="core", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.SCHEMA_USAGE
        ),
        pgm.GrantSchema(
            schema="core", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.ALL_TABLES
        ),
        pgm.GrantSchema(
            schema="core", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.ALL_SEQUENCES
        ),
        pgm.GrantSchema(
            schema="desk", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.SCHEMA_USAGE
        ),
        pgm.GrantSchema(
            schema="desk", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.ALL_TABLES
        ),
        pgm.GrantSchema(
            schema="desk", role="pgdorm_rls_user", scope=pgm.enums.GrantScope.ALL_SEQUENCES
        ),
        pgm.EnableRls(table=Dormitory.__pg_table__, force=True),
        pgm.CreatePolicy(
            table=Dormitory.__pg_table__,
            name="tenant_isolation",
            using_sql="country = current_setting('app.tenant_id', true)",
            with_check_sql="country = current_setting('app.tenant_id', true)",
        ),
        schema="core",
    )

    # BEGIN + SELECT set_config('app.tenant_id', 'DE', true) + INSERT parent +
    # INSERT child (via currval) + INSERT region + COMMIT = 1 SINGLE RTT!
    async with (
        pg_db.trace() as tr,
        pg_db.transaction(local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "DE"}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_dorm = pipe.add(
            pg.insert(Dormitory)
            .values(_dorm("DORM-001", "Operating", country="DE"))
            .returning(Dormitory)
            .tag("pipelining.insert_account")
        )
        h_plan = pipe.add(
            pg.insert(RatePlan)
            .values(
                RatePlan(
                    dormitory_id=pg.currval(Dormitory.dormitory_id),
                    name="Opening plan",
                )
            )
            .returning(RatePlan)
            .tag("pipelining.insert_ledger_currval")
        )
        h_reg = pipe.add(
            pg.insert(Region)
            .values(Region(code="REG-001", name="opened"))
            .returning(Region)
            .tag("pipelining.insert_audit")
        )

    assert tr.rtts == 1
    expected_stmts = 8 if pg_db.pool_mode == "transaction" else 7
    assert tr.statement_count == expected_stmts
    dorm = h_dorm.one()
    plan = h_plan.one()
    reg = h_reg.one()
    assert plan.dormitory_id == dorm.dormitory_id
    assert [dorm, plan, reg] == pg_snapshot(name="rls_currval_1rtt_rows")
    if pg_db.pool_mode == "direct":
        assert tr == pg_snapshot(name="rls_currval_1rtt_trace")

    # Verify real PG RLS isolation: another tenant sees 0 rows; `DE` sees its row!
    async with pg_db.transaction(
        read_only=True,
        local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "FR"},
    ) as tx_other:
        assert await tx_other.all(pg.select(Dormitory)) == []

    async with pg_db.transaction(
        read_only=True,
        local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "DE"},
    ) as tx_de:
        visible = await tx_de.all(pg.select(Dormitory))
        assert [d.code for d in visible] == ["DORM-001"]


@pytest.mark.pool_mode("direct")
async def test_wavefront_two_wave_pipeline(dorm_db: TestDB, pg_snapshot: Any) -> None:
    h_plans: pgt.PipeHandle[RatePlan] | None = None
    h_readback: pgt.PipeHandle[Dormitory] | None = None

    async with (
        dorm_db.trace() as tr,
        dorm_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_dorm = pipe.add(
            pg.insert(Dormitory)
            .values(_dorm("DORM-WF", "Treasury"))
            .returning(Dormitory)
            .tag("pipelining.wf_wave1_account")
        )
        h_reg = pipe.add(
            pg.insert(Region)
            .values(Region(code="REG-WF", name="wf_start"))
            .returning(Region)
            .tag("pipelining.wf_wave1_audit")
        )

        @pipe.wave
        def wave2(p: pgt.Pipeline) -> None:
            nonlocal h_plans, h_readback
            dorm = h_dorm.one()
            h_plans = p.add(
                pg.insert_many(
                    RatePlan,
                    [
                        RatePlan(dormitory_id=dorm.dormitory_id, name="wire_in"),
                        RatePlan(dormitory_id=dorm.dormitory_id, name="wire_fee"),
                    ],
                )
                .returning(RatePlan)
                .tag("pipelining.wf_wave2_entries")
            )
            h_readback = p.add(
                pg.select(Dormitory)
                .where(Dormitory.dormitory_id == dorm.dormitory_id)
                .tag("pipelining.wf_wave2_readback")
            )

    # Wave 1: BEGIN + 2 INSERTs (1 RTT); Wave 2: UNNEST bulk INSERT + SELECT + COMMIT (1 RTT)
    assert tr.rtts == 2
    assert h_plans is not None
    assert h_readback is not None
    assert h_reg.one().name == "wf_start"
    assert [p.name for p in h_plans.all()] == ["wire_in", "wire_fee"]
    assert h_readback.one().code == "DORM-WF"
    assert tr == pg_snapshot(name="wavefront_2rtt_trace")


async def test_savepoints_subxact_guardrail_and_retry_transaction(dorm_db: TestDB) -> None:
    async with dorm_db.transaction(max_savepoints=3) as tx:
        kept = await tx.one(
            pg.insert(Region).values(Region(code="SP-1", name="Primary")).returning(Region)
        )

        # Savepoint 1: duplicate unique `code` rolls back cleanly without poisoning outer tx!
        with pytest.raises(pg.UniqueViolationError) as uq_exc:
            async with tx.savepoint():
                await tx.one(
                    pg.insert(Region)
                    .values(Region(code="SP-1", name="Duplicate"))
                    .returning(Region)
                )
        from pgdorm.migrate import snapshot_from_tables

        reg_uq = (
            snapshot_from_tables(Region, schema="core").tables["region"].unique_constraints[0].name
        )
        assert uq_exc.value.sqlstate == "23505"
        assert uq_exc.value.constraint == reg_uq

        # Savepoints 2 & 3 succeed within limit
        async with tx.savepoint():
            await tx.one(
                pg.insert(Region).values(Region(code="SP-2", name="Secondary")).returning(Region)
            )
        async with tx.savepoint():
            await tx.one(
                pg.insert(Region).values(Region(code="SP-3", name="Tertiary")).returning(Region)
            )

        # Savepoint 4 exceeds `max_savepoints=3` (default 64 for PG's SubXact cache cliff)!
        with pytest.raises(pg.SubtransactionLimitError, match="subtransaction limit exceeded"):
            async with tx.savepoint():
                pass

    rows = await dorm_db.all(pg.select(Region).order_by(Region.region_id.asc()))
    assert [r.code for r in rows] == ["SP-1", "SP-2", "SP-3"]
    assert rows[0].region_id == kept.region_id

    # `retry_transaction` automatically retries real PG SQLSTATE 40001 (serialization_failure)
    await dorm_db.execute(pg.insert(Region).values(Region(code="SSI-SEED", name="v0")))
    attempts = 0

    async def flaky_serializable_work(tx: pg.Transaction) -> str:
        nonlocal attempts
        attempts += 1
        # Pin the SERIALIZABLE snapshot before the concurrent writer commits.
        _ = await tx.one(pg.select(Region).where(Region.code == "SSI-SEED"))
        await tx.one(
            pg.insert(Region)
            .values(Region(code=f"RETRY-{attempts}", name="Attempt"))
            .returning(Region)
        )
        if attempts == 1:
            # Concurrent committed update on a second connection triggers real PG 40001!
            await dorm_db.execute(
                pg.update(Region).set(name="concurrent_v1").where(Region.code == "SSI-SEED")
            )
        await tx.execute(
            pg.update(Region).set(name=f"tx_attempt_{attempts}").where(Region.code == "SSI-SEED")
        )
        return f"committed_on_attempt_{attempts}"

    outcome = await dorm_db.retry_transaction(
        flaky_serializable_work, max_attempts=3, isolation=pg.enums.IsolationLevel.SERIALIZABLE
    )
    assert outcome == "committed_on_attempt_2"
    assert attempts == 2
    # Attempt 1 was rolled back; only RETRY-2 persisted!
    retried = await dorm_db.all(pg.select(Region).where(Region.code.in_any(["RETRY-1", "RETRY-2"])))
    assert [r.code for r in retried] == ["RETRY-2"]


async def test_pg_stat_statements_o1_queryid_and_readme(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await create_dorm_schema(pg_db)
    dorm = await pg_db.one(
        pg.insert(Dormitory).values(_dorm("STAT-1", "Stats")).returning(Dormitory)
    )

    inserted_ids: list[Any] = []
    for batch_size in (1, 10, 50):
        batch = [Region(code=f"S{batch_size}_{i}", name=f"ev_{i}") for i in range(batch_size)]
        rows = await pg_db.all(
            pg.insert_many(Region, batch).returning(Region).tag("pipelining.o1_insert_many")
        )
        inserted_ids.extend(r.region_id for r in rows)

        found = await pg_db.all(
            pg.select(Region)
            .where(Region.region_id.in_any(inserted_ids[:batch_size]))
            .tag("pipelining.o1_in_any")
        )
        assert len(found) == batch_size

    (current_dbid,) = await pg_db.one(
        pg.select(PgDatabase)
        .columns(PgDatabase.oid)
        .where(PgDatabase.datname == pg.func("current_database"))
    )

    class PgStatStatements(pg.Table, schema="public", read_only=True):
        dbid: pg.Col[int] = pg.col()
        queryid: pg.Col[int] = pg.col()
        calls: pg.Col[int] = pg.col()
        query: pg.Col[str] = pg.col()

    ins_stats = await pg_db.all(
        pg.select(PgStatStatements)
        .columns(PgStatStatements.queryid, PgStatStatements.calls, PgStatStatements.query)
        .where(
            (PgStatStatements.dbid == current_dbid)
            & PgStatStatements.query.like("%core.region%")
            & PgStatStatements.query.like("%/* op:pipelining.o1_insert_many */%")
            & PgStatStatements.query.not_like("%pg_stat_statements%")
        )
    )
    assert len(ins_stats) == 1, f"Expected O(1) queryid for UNNEST insert_many, got {ins_stats}"
    assert ins_stats[0][1] >= 3

    sel_stats = await pg_db.all(
        pg.select(PgStatStatements)
        .columns(PgStatStatements.queryid, PgStatStatements.calls, PgStatStatements.query)
        .where(
            (PgStatStatements.dbid == current_dbid)
            & PgStatStatements.query.like("%core.region%")
            & PgStatStatements.query.like("%/* op:pipelining.o1_in_any */%")
            & PgStatStatements.query.not_like("%pg_stat_statements%")
        )
    )
    assert len(sel_stats) == 1, f"Expected O(1) queryid for = ANY($1) select, got {sel_stats}"
    assert sel_stats[0][1] >= 3

    # Verify auto-indexed FK lookup plan + EXPLAIN snapshots for README
    q_fk = (
        pg.select(RatePlan)
        .where(RatePlan.dormitory_id == dorm.dormitory_id)
        .tag("pipelining.ledger_by_account")
    )
    from pgdorm.migrate import snapshot_from_tables

    plan_fk = await pg_db.explain(q_fk, disable_seqscan=True)
    plan_fk.assert_no_seq_scan()
    rp_snap = snapshot_from_tables(RatePlan, schema="desk").tables["rate_plan"]
    fk_idx = next(u.name for u in rp_snap.unique_constraints if u.columns[0] == "dormitory_id")
    plan_fk.assert_uses_index(fk_idx)

    q_any = (
        pg.select(Region)
        .where(Region.region_id.in_any(inserted_ids[:10]))
        .tag("pipelining.o1_in_any")
    )
    plan_any = await pg_db.explain(q_any, disable_seqscan=True)
    plan_any.assert_no_seq_scan()
    assert any(name.startswith("pk_") for name in plan_any.index_names)


async def test_pipeline_explicit_flush_rows_affected_and_handle_guards(dorm_db: TestDB) -> None:
    async with dorm_db.transaction() as tx:
        async with tx.pipeline() as pipe:
            h_ins = pipe.add(
                pg.insert(Region).values(Region(code="W1", name="Wave1")).returning(Region)
            )
            with pytest.raises(RuntimeError, match="not flushed"):
                h_ins.all()
            with pytest.raises(RuntimeError, match="not flushed"):
                _ = h_ins.rows_affected
            await pipe.flush()
            assert h_ins.rows_affected == 1
            created = h_ins.one()
            h_upd = pipe.add(
                pg.update(Region)
                .set(name="Wave1-Updated")
                .where(Region.region_id == created.region_id)
            )
            h_miss = pipe.add(pg.select(Region).where(Region.region_id == -999))
        assert h_upd.rows_affected == 1
        with pytest.raises(pg.NoResultError, match="exactly 1"):
            h_miss.one()

    # Empty pipeline inside transaction (commit=False & commit=True) and directly on pool
    async with dorm_db.transaction() as tx, tx.pipeline():
        pass
    async with dorm_db.transaction() as tx, tx.pipeline(commit=True):
        pass
    async with dorm_db.pipeline():
        pass

    # Transaction.one / one_or_none error guards and retry_transaction validation
    async with dorm_db.transaction() as tx:
        with pytest.raises(LookupError, match="exactly 1"):
            await tx.one(pg.select(Region).where(Region.code == "NO-SUCH"))
        await tx.execute(pg.insert(Region).values(Region(code="W2", name="Wave2")))
        with pytest.raises(LookupError, match="at most 1"):
            await tx.one_or_none(pg.select(Region))
        async with tx.pipeline() as pipe_multi:
            h_multi = pipe_multi.add(pg.select(Region))
        with pytest.raises(pg.MultipleResultsError, match="exactly 1"):
            h_multi.one()

    with pytest.raises(ValueError, match="max_attempts must be >= 1"):
        await dorm_db.retry_transaction(lambda _tx: dorm_db.all(pg.select(Region)), max_attempts=0)
