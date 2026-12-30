"""Savepoint isolation, error fidelity, PgBouncer/ReadPool safety, and trace invariance."""

import asyncio

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, TestDB, sql_coverage
from tests.integration.testing._isolation_helpers import (
    _dorm,
    _guest,
    _pool_mode_cases,
    _query_by_tag,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    RatePlan,
    Region,
)
from tests.test_support.factories import create_dorm_schema

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=19")]


@pytest.mark.parametrize(("pool_mode", "prepared_statements"), _pool_mode_cases())
async def test_stream_early_break_and_exception_mid_stream_hygiene(
    dorm_db: TestDB,
    pool_mode: pgd.enums.PoolMode,
    prepared_statements: bool,
) -> None:
    await dorm_db.insert([_guest(f"stream-{i}@savanna.org", points=10 + i) for i in range(5)])

    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
        config=pgd.PoolConfig(acquire_timeout=1.0),
    )
    try:
        q = (
            pgd.select(Guest)
            .where(Guest.peanut_points >= 10)
            .order_by(Guest.guest_id.asc())
            .tag("safety.stream_hygiene")
        )
        with sql_coverage() as cov:
            await _exercise_stream_interruption(pool, q)
            await _exercise_tx_stream_interruption(pool, q)

        assert pool.stats().connections_in_use == 0
        report = cov.report()
        assert report.probe_error_queries == ()
        assert _query_by_tag(report, "safety.stream_hygiene").covered_count >= 1
    finally:
        await pool.close()


async def _exercise_stream_interruption(pool: pgd.Pool, q: pgt.Select[Guest]) -> None:
    # 1. Pool.stream early break + aclose
    s1 = pool.stream(q, batch_size=1)
    try:
        async for batch in s1:
            assert len(batch) == 1
            break
    finally:
        await s1.aclose()
    assert pool.stats().connections_in_use == 0
    assert len(await pool.all(q)) == 5

    # 2. Pool.stream mid-stream user exception + aclose
    async def _raise_mid_pool_stream() -> None:
        s2 = pool.stream(q, batch_size=1)
        try:
            async for batch in s2:
                assert len(batch) == 1
                raise RuntimeError("mid_stream_boom")
        finally:
            await s2.aclose()

    with pytest.raises(RuntimeError, match="mid_stream_boom"):
        await _raise_mid_pool_stream()
    assert pool.stats().connections_in_use == 0
    assert len(await pool.all(q)) == 5

    # 3. ReadPool.stream early break + aclose
    s3 = pool.read_only().stream(q, batch_size=1)
    try:
        async for batch in s3:
            assert len(batch) == 1
            break
    finally:
        await s3.aclose()
    assert pool.stats().connections_in_use == 0


async def _exercise_tx_stream_interruption(pool: pgd.Pool, q: pgt.Select[Guest]) -> None:
    async with pool.transaction() as tx:
        stx = tx.stream(q, batch_size=1)
        async for batch in stx:
            assert len(batch) == 1
            break
        assert len(await tx.all(q)) == 5

        async def _raise_mid_tx_stream() -> None:
            stx2 = tx.stream(q, batch_size=1)
            async for _ in stx2:
                raise RuntimeError("tx_stream_boom")

        with pytest.raises(RuntimeError, match="tx_stream_boom"):
            await _raise_mid_tx_stream()
        assert len(await tx.all(q)) == 5


async def test_one_one_or_none_and_json_one_record_probe_on_cardinality_errors(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(
        [
            _guest("card-1@savanna.org", points=100),
            _guest("card-2@savanna.org", points=100),
        ]
    )

    q_one_miss = pgd.select(Guest).where(Guest.peanut_points > 999).tag("safety.card_one_miss")
    q_one_many = pgd.select(Guest).where(Guest.peanut_points == 100).tag("safety.card_one_many")
    q_opt_many = pgd.select(Guest).where(Guest.peanut_points >= 100).tag("safety.card_opt_many")
    q_jc_miss = pgd.select(Guest).where(Guest.peanut_points < 0).tag("safety.card_jc_miss")
    q_jc_many = pgd.select(Guest).where(Guest.peanut_points > 50).tag("safety.card_jc_many")
    q_js_miss = pgd.select(Guest).where(Guest.peanut_points == -5).tag("safety.card_js_miss")
    q_js_many = pgd.select(Guest).where(Guest.peanut_points > 10).tag("safety.card_js_many")

    with sql_coverage() as cov:
        with pytest.raises(pgd.errors.NoResultError):
            await dorm_db.one(q_one_miss)
        with pytest.raises(pgd.errors.MultipleResultsError):
            await dorm_db.one(q_one_many)
        with pytest.raises(pgd.errors.MultipleResultsError):
            await dorm_db.one_or_none(q_opt_many)
        with pytest.raises(pgd.errors.NoResultError):
            await dorm_db.json_one(q_jc_miss, mode=pgd.enums.JsonMode.CLIENT)
        with pytest.raises(pgd.errors.MultipleResultsError):
            await dorm_db.json_one(q_jc_many, mode=pgd.enums.JsonMode.CLIENT)
        with pytest.raises(pgd.errors.NoResultError):
            await dorm_db.json_one(q_js_miss, mode=pgd.enums.JsonMode.SERVER)
        with pytest.raises(pgd.errors.MultipleResultsError):
            await dorm_db.json_one(q_js_many, mode=pgd.enums.JsonMode.SERVER)

    report = cov.report()
    assert report.probe_error_queries == ()
    for tag in (
        "safety.card_one_miss",
        "safety.card_one_many",
        "safety.card_opt_many",
        "safety.card_jc_miss",
        "safety.card_jc_many",
        "safety.card_js_miss",
        "safety.card_js_many",
    ):
        q = _query_by_tag(report, tag)
        assert q.executions == 1
        assert q.covered_count >= 1


@pytest.mark.pool_mode("direct")
async def test_after_connect_probed_query_hygiene(dorm_db: TestDB) -> None:
    await dorm_db.insert(Region(code="AC-1", name="AfterConnect"))
    seen: list[str] = []

    async def _on_connect(conn: pgt.Connection) -> None:
        await conn.set_config("application_name", "cov_after_connect")
        rows = await conn.all(
            pgd.select(Region).where(Region.code == "AC-1").tag("safety.after_connect_sel")
        )
        seen.extend(r.code for r in rows)

    with sql_coverage() as cov:
        pool = await pgd.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            pool_mode=pgd.enums.PoolMode.DIRECT,
            config=pgd.PoolConfig(after_connect=_on_connect),
        )
        try:
            assert seen == ["AC-1"]
            assert (
                await pool.one(pgd.select_expr(pgd.func("current_setting", "application_name")))
            )[0] == "cov_after_connect"
        finally:
            await pool.close()

    report = cov.report()
    assert report.probe_error_queries == ()
    assert _query_by_tag(report, "safety.after_connect_sel").covered_count >= 1


# ---------------------------------------------------------------------------
# Vector 3: Zero side-effect double execution
# ---------------------------------------------------------------------------


@pytest.mark.pool_mode("direct")
async def test_side_effect_queries_are_unprobeable_and_never_double_execute(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    from tests.test_support.onboarding import load_sql_schema

    await create_dorm_schema(pg_db)
    g1 = await pg_db.insert(_guest("se-1@savanna.org", points=10))
    g2 = await pg_db.insert(_guest("se-2@savanna.org", points=20))

    # Install a VOLATILE SQL UDF that advances a sequence on every call.
    load_sql_schema(
        pg_db,
        pg_info,
        (
            "CREATE OR REPLACE FUNCTION desk.next_guest_ticket(seq_name text) "
            "RETURNS bigint LANGUAGE sql VOLATILE AS $$ SELECT nextval(seq_name::regclass) $$;"
        ),
    )

    with sql_coverage() as cov:
        await _exercise_sequence_and_currval_side_effects(pg_db)
        await _exercise_config_notify_and_lock_side_effects(pg_db, g1)
        await _exercise_wcte_skip_locked_and_volatile_udf(pg_db, g1, g2)

    report = cov.report()
    assert report.probe_error_queries == ()
    # Non-branching SELECT projections (nextval, set_config, pg_notify, advisory lock, volatile UDF)
    # are safely stripped during shadow probing so side effects never double-execute while WHERE
    # predicates are still measured. SKIP LOCKED strips the lock clause with an explicit note.
    assert "currval" in (_query_by_tag(report, "safety.se_currval").unprobeable_reason or "")
    q_skip = _query_by_tag(report, "safety.se_skip_locked")
    assert q_skip.unprobeable_reason is None
    assert any("skip_locked" in n for n in q_skip.probe_notes)
    for tag in (
        "safety.se_nextval",
        "safety.se_set_config",
        "safety.se_pg_notify",
        "safety.se_advisory_lock",
        "safety.se_volatile_udf",
    ):
        assert _query_by_tag(report, tag).unprobeable_reason is None


async def _exercise_sequence_and_currval_side_effects(pg_db: TestDB) -> None:
    seq_reg = pgd.cast(
        pgd.func("pg_get_serial_sequence", pgd.lit("desk.guest"), pgd.lit("guest_id")),
        "regclass",
        returns=str,
    )
    # 1. nextval(): must advance by EXACTLY 2 across 2 matching rows (never 4).
    (seq_before,) = await pg_db.one(pgd.select_expr(pgd.func("nextval", seq_reg)))
    assert isinstance(seq_before, int)
    nv_rows = await pg_db.all(
        pgd.select(Guest)
        .columns(Guest.guest_id, pgd.func("nextval", seq_reg).alias("nv"))
        .where(Guest.peanut_points > 0)
        .order_by(Guest.guest_id.asc())
        .tag("safety.se_nextval")
    )
    (seq_after,) = await pg_db.one(pgd.select_expr(pgd.func("nextval", seq_reg)))
    assert [r[1] for r in nv_rows] == [seq_before + 1, seq_before + 2]
    assert seq_after == seq_before + 3

    # 2. currval(): inside 1-RTT tx pipeline with ON CONFLICT DO NOTHING branch.
    async with pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_dorm = pipe.add(
            pgd.insert(Dormitory).values(_dorm("CV-DORM", "Currval Dorm")).returning(Dormitory)
        )
        h_rp = pipe.add(
            pgd.insert(RatePlan)
            .values(
                RatePlan(
                    dormitory_id=pgd.fn.currval(Dormitory.dormitory_id),
                    name="Currval Plan",
                )
            )
            .on_conflict_do_nothing()
            .returning(RatePlan)
            .tag("safety.se_currval")
        )
    assert h_rp.one().dormitory_id == h_dorm.one().dormitory_id


async def _exercise_config_notify_and_lock_side_effects(pg_db: TestDB, g1: Guest) -> None:
    # 3. set_config() inside a query with a WHERE clause.
    async with pg_db.transaction() as tx:
        sc_rows = await tx.all(
            pgd.select(Guest)
            .columns(
                Guest.guest_id,
                pgd.func("set_config", pgd.lit("app.se_flag"), Guest.email, True),
            )
            .where(Guest.guest_id == g1.guest_id)
            .tag("safety.se_set_config")
        )
        assert len(sc_rows) == 1

    # 4. pg_notify(): listener MUST receive EXACTLY 1 notification (never 2).
    async with pg_db.listen(pgd.Channel("cov_safety_notify")) as listener:
        await pg_db.all(
            pgd.select(Guest)
            .columns(
                Guest.guest_id,
                pgd.func("pg_notify", pgd.lit("cov_safety_notify"), Guest.email),
            )
            .where(Guest.guest_id == g1.guest_id)
            .tag("safety.se_pg_notify")
        )
        first_msg = await asyncio.wait_for(listener.recv(), timeout=2.0)
        assert isinstance(first_msg, pgd.runtime.Notification)
        assert first_msg.payload == "se-1@savanna.org"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(listener.recv(), timeout=0.15)

    # 5. Advisory xact lock: marked unprobeable, acquired cleanly, blocks peer connection.
    peer_pool = await pgd.Pool.connect(pg_db.dsn, max_size=2)
    try:
        async with peer_pool.transaction() as tx1:
            got = await tx1.all(
                pgd.select(Guest)
                .columns(
                    Guest.guest_id,
                    pgd.func("pg_try_advisory_xact_lock", pgd.lit(424242)).alias("locked"),
                )
                .where(Guest.guest_id == g1.guest_id)
                .tag("safety.se_advisory_lock")
            )
            assert got == [(g1.guest_id, True)]
            async with peer_pool.transaction() as tx2:
                (peer_locked,) = await tx2.one(
                    pgd.select_expr(pgd.func("pg_try_advisory_xact_lock", pgd.lit(424242)))
                )
                assert peer_locked is False
    finally:
        await peer_pool.close()


async def _exercise_wcte_skip_locked_and_volatile_udf(
    pg_db: TestDB,
    g1: Guest,
    g2: Guest,
) -> None:
    # 6. Writable CTE: UPDATE +10 must apply ONCE (+10, never +20).
    bumped = pgd.cte(
        "bumped",
        pgd.update(Guest)
        .set(peanut_points=Guest.peanut_points + 10)
        .where(Guest.guest_id == g1.guest_id)
        .returning(Guest.guest_id, Guest.peanut_points),
    )
    wcte_rows = await pg_db.all(
        pgd.with_(
            bumped,
            query=(
                pgd.select(bumped)
                .columns(bumped[Guest.guest_id], bumped[Guest.peanut_points])
                .where(bumped[Guest.peanut_points] > 0)
            ),
        ).tag("safety.se_writable_cte")
    )
    assert wcte_rows == [(g1.guest_id, 20)]
    g1_after = await pg_db.get(Guest, g1.guest_id)
    assert g1_after is not None
    assert g1_after.peanut_points == 20

    # 7. FOR UPDATE SKIP LOCKED: marked unprobeable (`skip_locked`).
    async with pg_db.transaction() as tx:
        locked = await tx.all(
            pgd.select(Guest)
            .where(Guest.peanut_points > 0)
            .for_update(skip_locked=True)
            .tag("safety.se_skip_locked")
        )
        assert len(locked) == 2

    # 8. Volatile @pg.function UDF: next_guest_ticket() advances sequence ONCE (never twice).
    seq_reg = pgd.cast(
        pgd.func("pg_get_serial_sequence", pgd.lit("desk.guest"), pgd.lit("guest_id")),
        "regclass",
        returns=str,
    )
    (ticket_before,) = await pg_db.one(pgd.select_expr(pgd.func("nextval", seq_reg)))
    assert isinstance(ticket_before, int)
    (seq_name_str,) = await pg_db.one(
        pgd.select_expr(
            pgd.func("pg_get_serial_sequence", pgd.lit("desk.guest"), pgd.lit("guest_id"))
        )
    )
    assert isinstance(seq_name_str, str)
    udf_rows = await pg_db.all(
        pgd.select(Guest)
        .columns(
            Guest.guest_id,
            pgd.func("desk.next_guest_ticket", pgd.lit(seq_name_str), returns=int).alias("ticket"),
        )
        .where(Guest.guest_id == g2.guest_id)
        .tag("safety.se_volatile_udf")
    )
    (ticket_after,) = await pg_db.one(pgd.select_expr(pgd.func("nextval", seq_reg)))
    assert udf_rows == [(g2.guest_id, ticket_before + 1)]
    assert ticket_after == ticket_before + 2
