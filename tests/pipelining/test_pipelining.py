from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm.testing import (
    PgContainerInfo,
    SpecRecord,
    TestDB,
    render_scenario_readme,
    write_or_check_readme,
)
from tests.pipelining.schema import Account, AuditEvent, LedgerEntry


async def test_1rtt_transactional_currval_and_rls_local_settings(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(Account, LedgerEntry, AuditEvent)

    # `pgdorm_rls_user` (NOLOGIN NOBYPASSRLS) is provisioned once at container bootstrap.
    await pgm.apply_ddl(
        pg_db,
        pgm.grant_schema(pg_db.schema, role="pgdorm_rls_user", scope="schema_usage"),
        pgm.grant_schema(pg_db.schema, role="pgdorm_rls_user", scope="all_tables"),
        pgm.grant_schema(pg_db.schema, role="pgdorm_rls_user", scope="all_sequences"),
        pgm.enable_rls(Account, force=True),
        pgm.create_policy(
            Account,
            name="tenant_isolation",
            using_sql="tenant_id = current_setting('app.tenant_id', true)",
            with_check_sql="tenant_id = current_setting('app.tenant_id', true)",
        ),
    )

    # BEGIN + SELECT set_config('app.tenant_id', 'acme', true) + INSERT parent +
    # INSERT child (via currval) + INSERT audit (client UUIDv7) + COMMIT = 1 SINGLE RTT!
    async with (
        pg_db.trace() as tr,
        pg_db.transaction(
            local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "acme"}
        ) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_acc = pipe.add(
            pg.insert(Account)
            .values(Account(tenant_id="acme", code="ACCT-001", name="Operating"))
            .returning(Account)
            .tag("pipelining.insert_account")
        )
        h_led = pipe.add(
            pg.insert(LedgerEntry)
            .values(
                LedgerEntry(
                    account_id=pg.currval(Account.account_id),
                    amount=Decimal("1000.00"),
                    memo="Opening deposit",
                )
            )
            .returning(LedgerEntry)
            .tag("pipelining.insert_ledger_currval")
        )
        h_aud = pipe.add(
            pg.insert(AuditEvent)
            .values(AuditEvent(entity_code="ACCT-001", action="opened"))
            .returning(AuditEvent)
            .tag("pipelining.insert_audit")
        )

    assert tr.rtts == 1
    assert tr.statement_count == 7  # BEGIN + 2x set_config + 3 INSERTs + COMMIT
    acc = h_acc.one()
    led = h_led.one()
    aud = h_aud.one()
    assert led.account_id == acc.account_id
    assert [acc, led, aud] == pg_snapshot(name="rls_currval_1rtt_rows")
    assert tr == pg_snapshot(name="rls_currval_1rtt_trace")

    # Verify real PG RLS isolation: another tenant sees 0 rows; `acme` sees its row!
    async with pg_db.transaction(
        read_only=True,
        local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "other_corp"},
    ) as tx_other:
        assert await tx_other.all(pg.select(Account)) == []

    async with pg_db.transaction(
        read_only=True,
        local_settings={"role": "pgdorm_rls_user", "app.tenant_id": "acme"},
    ) as tx_acme:
        visible = await tx_acme.all(pg.select(Account))
        assert [a.code for a in visible] == ["ACCT-001"]


async def test_wavefront_two_wave_pipeline(pg_db: TestDB, pg_snapshot: Any) -> None:
    await pg_db.create_all(Account, LedgerEntry, AuditEvent)

    h_entries: pg.PipeHandle[LedgerEntry] | None = None
    h_readback: pg.PipeHandle[Account] | None = None

    async with pg_db.trace() as tr, pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_acc = pipe.add(
            pg.insert(Account)
            .values(Account(tenant_id="acme", code="ACCT-WF", name="Treasury"))
            .returning(Account)
            .tag("pipelining.wf_wave1_account")
        )
        h_aud = pipe.add(
            pg.insert(AuditEvent)
            .values(AuditEvent(entity_code="ACCT-WF", action="wf_start"))
            .returning(AuditEvent)
            .tag("pipelining.wf_wave1_audit")
        )

        @pipe.wave
        def wave2(p: pg.Pipeline) -> None:
            nonlocal h_entries, h_readback
            acc = h_acc.one()
            h_entries = p.add(
                pg.insert_many(
                    LedgerEntry,
                    [
                        LedgerEntry(
                            account_id=acc.account_id, amount=Decimal("500.00"), memo="wire_in"
                        ),
                        LedgerEntry(
                            account_id=acc.account_id, amount=Decimal("-15.00"), memo="wire_fee"
                        ),
                    ],
                )
                .returning(LedgerEntry)
                .tag("pipelining.wf_wave2_entries")
            )
            h_readback = p.add(
                pg.select(Account)
                .where(Account.account_id == acc.account_id)
                .tag("pipelining.wf_wave2_readback")
            )

    # Wave 1: BEGIN + 2 INSERTs (1 RTT); Wave 2: UNNEST bulk INSERT + SELECT + COMMIT (1 RTT)
    assert tr.rtts == 2
    assert h_entries is not None and h_readback is not None
    assert h_aud.one().action == "wf_start"
    assert [e.memo for e in h_entries.all()] == ["wire_in", "wire_fee"]
    assert h_readback.one().code == "ACCT-WF"
    assert tr == pg_snapshot(name="wavefront_2rtt_trace")


async def test_savepoints_subxact_guardrail_and_retry_transaction(pg_db: TestDB) -> None:
    await pg_db.create_all(Account)

    async with pg_db.transaction(max_savepoints=3) as tx:
        kept = await tx.one(
            pg.insert(Account)
            .values(Account(tenant_id="t1", code="SP-1", name="Primary"))
            .returning(Account)
        )

        # Savepoint 1: duplicate unique `code` rolls back cleanly without poisoning outer tx!
        with pytest.raises(pg.UniqueViolationError) as uq_exc:
            async with tx.savepoint():
                await tx.one(
                    pg.insert(Account)
                    .values(Account(tenant_id="t1", code="SP-1", name="Duplicate"))
                    .returning(Account)
                )
        assert uq_exc.value.sqlstate == "23505"
        assert uq_exc.value.constraint == "account_code_key"

        # Savepoints 2 & 3 succeed within limit
        async with tx.savepoint():
            await tx.one(
                pg.insert(Account)
                .values(Account(tenant_id="t1", code="SP-2", name="Secondary"))
                .returning(Account)
            )
        async with tx.savepoint():
            await tx.one(
                pg.insert(Account)
                .values(Account(tenant_id="t1", code="SP-3", name="Tertiary"))
                .returning(Account)
            )

        # Savepoint 4 exceeds `max_savepoints=3` (default 64 for PG's SubXact cache cliff)!
        with pytest.raises(pg.SubtransactionLimitError, match="subtransaction limit exceeded"):
            async with tx.savepoint():
                pass

    rows = await pg_db.all(pg.select(Account).order_by(Account.account_id.asc()))
    assert [r.code for r in rows] == ["SP-1", "SP-2", "SP-3"]
    assert rows[0].account_id == kept.account_id

    # `retry_transaction` automatically retries real PG SQLSTATE 40001 (serialization_failure)
    await pg_db.execute(
        pg.insert(Account).values(Account(tenant_id="t1", code="SSI-SEED", name="v0"))
    )
    attempts = 0

    async def flaky_serializable_work(tx: pg.Transaction) -> str:
        nonlocal attempts
        attempts += 1
        # Pin the SERIALIZABLE snapshot before the concurrent writer commits.
        _ = await tx.one(pg.select(Account).where(Account.code == "SSI-SEED"))
        await tx.one(
            pg.insert(Account)
            .values(Account(tenant_id="t1", code=f"RETRY-{attempts}", name="Attempt"))
            .returning(Account)
        )
        if attempts == 1:
            # Concurrent committed update on a second connection triggers real PG 40001!
            await pg_db.execute(
                pg.update(Account).set(name="concurrent_v1").where(Account.code == "SSI-SEED")
            )
        await tx.execute(
            pg.update(Account).set(name=f"tx_attempt_{attempts}").where(Account.code == "SSI-SEED")
        )
        return f"committed_on_attempt_{attempts}"

    outcome = await pg_db.retry_transaction(
        flaky_serializable_work, max_attempts=3, isolation="serializable"
    )
    assert outcome == "committed_on_attempt_2"
    assert attempts == 2
    # Attempt 1 was rolled back; only RETRY-2 persisted!
    retried = await pg_db.all(pg.select(Account).where(Account.code.in_any(["RETRY-1", "RETRY-2"])))
    assert [r.code for r in retried] == ["RETRY-2"]


async def test_pg_stat_statements_o1_queryid_and_readme(
    pg_db: TestDB,
    pg_snapshot: Any,
    pg_info: PgContainerInfo,
    request: pytest.FixtureRequest,
) -> None:
    await pg_db.create_all(Account, LedgerEntry, AuditEvent)

    acc = await pg_db.one(
        pg.insert(Account)
        .values(Account(tenant_id="acme", code="STAT-1", name="Stats"))
        .returning(Account)
    )

    # No global pg_stat_statements_reset() needed — `AuditEvent` is never bulk-inserted
    # elsewhere, and filtering by our isolated `t_<hex>` schema is 100% parallel-safe!
    inserted_ids: list[Any] = []
    for batch_size in (1, 10, 50):
        batch = [
            AuditEvent(entity_code=f"STAT-{batch_size}", action=f"ev_{i}")
            for i in range(batch_size)
        ]
        rows = await pg_db.all(
            pg.insert_many(AuditEvent, batch).returning(AuditEvent).tag("pipelining.o1_insert_many")
        )
        inserted_ids.extend(r.audit_event_id for r in rows)

        found = await pg_db.all(
            pg.select(AuditEvent)
            .where(AuditEvent.audit_event_id.in_any(inserted_ids[:batch_size]))
            .tag("pipelining.o1_in_any")
        )
        assert len(found) == batch_size

    class PgStatStatements(pg.Table, schema="public", name="pg_stat_statements", read_only=True):
        queryid: pg.Col[int] = pg.col()
        calls: pg.Col[int] = pg.col()
        query: pg.Col[str] = pg.col()

    schema_pat = f'%"{pg_db.schema}"."audit_event"%'
    ins_stats = await pg_db.all(
        pg.select(PgStatStatements)
        .columns(PgStatStatements.queryid, PgStatStatements.calls, PgStatStatements.query)
        .where(
            PgStatStatements.query.like(schema_pat)
            & PgStatStatements.query.like("%/* op:pipelining.o1_insert_many */%")
            & PgStatStatements.query.not_like("%pg_stat_statements%")
        )
    )
    assert len(ins_stats) == 1, f"Expected O(1) queryid for UNNEST insert_many, got {ins_stats}"
    assert ins_stats[0][1] == 3

    sel_stats = await pg_db.all(
        pg.select(PgStatStatements)
        .columns(PgStatStatements.queryid, PgStatStatements.calls, PgStatStatements.query)
        .where(
            PgStatStatements.query.like(schema_pat)
            & PgStatStatements.query.like("%/* op:pipelining.o1_in_any */%")
            & PgStatStatements.query.not_like("%pg_stat_statements%")
        )
    )
    assert len(sel_stats) == 1, f"Expected O(1) queryid for = ANY($1) select, got {sel_stats}"
    assert sel_stats[0][1] == 3

    # Verify auto-indexed FK lookup plan + EXPLAIN snapshots for README
    q_fk = (
        pg.select(LedgerEntry)
        .where(LedgerEntry.account_id == acc.account_id)
        .tag("pipelining.ledger_by_account")
    )
    plan_fk = await pg_db.explain(q_fk, disable_seqscan=True)
    plan_fk.assert_no_seq_scan()
    plan_fk.assert_uses_index("idx_ledger_entry_account_id")

    q_any = (
        pg.select(AuditEvent)
        .where(AuditEvent.audit_event_id.in_any(inserted_ids[:10]))
        .tag("pipelining.o1_in_any")
    )
    plan_any = await pg_db.explain(q_any, disable_seqscan=True)
    plan_any.assert_no_seq_scan()
    plan_any.assert_uses_index("audit_event_pkey")

    if pg_info.major_version == 18:
        assert plan_fk == pg_snapshot(name="plan_ledger_by_account")
        assert plan_any == pg_snapshot(name="plan_o1_in_any")
        readme_md, schema_svg = render_scenario_readme(
            title="Pipelining, Transactions, RLS & O(1) `pg_stat_statements`",
            overview=(
                "Proves `pgdorm`'s signature 1-RTT transactional pipelining (`BEGIN` + RLS "
                "`set_config` + parent/child `currval` inserts + `COMMIT` in 1 round-trip), "
                "2-wave Wavefront pipelines, guarded `SAVEPOINT` (PG's 64-SubXact cliff), "
                "automatic `40001` retry, and O(1) `pg_stat_statements` cardinality."
            ),
            tables=[Account, LedgerEntry, AuditEvent],
            records=[
                SpecRecord(
                    test_name="ledger_by_account (auto-FK idx)",
                    sql=plan_fk.sql,
                    rtts=1,
                    plan_summary=plan_fk.summary(),
                ),
                SpecRecord(
                    test_name="o1_in_any (1..50 = 1 queryid)",
                    sql=plan_any.sql,
                    rtts=1,
                    plan_summary=plan_any.summary(),
                ),
            ],
            test_file="test_pipelining.py",
        )
        write_or_check_readme(
            Path(__file__).with_name("README.md"),
            readme_md,
            svg_content=schema_svg,
            update=bool(request.config.getoption("--update-readmes")),
            check=bool(request.config.getoption("--check-readmes")),
        )


async def test_pipeline_explicit_flush_rows_affected_and_handle_guards(pg_db: TestDB) -> None:
    await pg_db.create_all(Account)
    async with pg_db.transaction() as tx:
        async with tx.pipeline() as pipe:
            h_ins = pipe.add(
                pg.insert(Account)
                .values(Account(tenant_id="t1", code="W1", name="Wave1"))
                .returning(Account)
            )
            with pytest.raises(RuntimeError, match="not flushed"):
                h_ins.all()
            with pytest.raises(RuntimeError, match="not flushed"):
                _ = h_ins.rows_affected
            await pipe.flush()
            assert h_ins.rows_affected == 1
            created = h_ins.one()
            h_upd = pipe.add(
                pg.update(Account)
                .set(name="Wave1-Updated")
                .where(Account.account_id == created.account_id)
            )
            h_miss = pipe.add(pg.select(Account).where(Account.account_id == -999))
        assert h_upd.rows_affected == 1
        with pytest.raises(LookupError, match="exactly 1"):
            h_miss.one()

    # Empty pipeline inside transaction (commit=False & commit=True) and directly on pool
    async with pg_db.transaction() as tx, tx.pipeline():
        pass
    async with pg_db.transaction() as tx, tx.pipeline(commit=True):
        pass
    async with pg_db.pipeline():
        pass

    # Transaction.one / one_or_none error guards and retry_transaction validation
    async with pg_db.transaction() as tx:
        with pytest.raises(LookupError, match="exactly 1"):
            await tx.one(pg.select(Account).where(Account.code == "NO-SUCH-CODE"))
        await tx.execute(
            pg.insert(Account).values(Account(tenant_id="t1", code="W2", name="Wave2"))
        )
        with pytest.raises(LookupError, match="at most 1"):
            await tx.one_or_none(pg.select(Account))

    with pytest.raises(ValueError, match="max_attempts must be >= 1"):
        await pg_db.retry_transaction(lambda _tx: pg_db.all(pg.select(Account)), max_attempts=0)
