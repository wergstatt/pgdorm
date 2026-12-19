"""Savepoint isolation, error fidelity, PgBouncer/ReadPool safety, and trace invariance."""

import asyncio
import json
from datetime import date
from typing import Any

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import typing as pgt
from pgdorm.testing import PgContainerInfo, SqlCoverageReport, TestDB, sql_coverage
from schema.core import StageRegionDepth
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    RatePlan,
    Region,
    Room,
    RoomCategory,
    Species,
    StageGuestFeed,
)
from tests.test_support.factories import create_dorm_schema
from tests.test_support.pg_catalog import PgDatabase

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=19")]


class _RecordingHook:
    def __init__(self) -> None:
        self.events: list[pgt.WireFlushInfo] = []

    def on_flush(self, event: pgt.WireFlushInfo) -> None:
        self.events.append(event)


def _guest(email: str, *, points: int = 10, country: str = "KE") -> Guest:
    return Guest(
        email=email,
        first_name="Ada",
        last_name="Tusk",
        species_type_id=Species.SAVANNA,
        country=country,
        peanut_points=points,
    )


def _dorm(code: str, name: str, *, country: str = "DE") -> Dormitory:
    return Dormitory(
        code=code,
        name=name,
        city="Berlin",
        country=country,
        timezone="Europe/Berlin",
        opened_on=date(2025, 1, 1),
    )


def _pool_mode_cases() -> list[Any]:
    return [
        pytest.param(pg.enums.PoolMode.DIRECT, True, id="direct-prep"),
        pytest.param(pg.enums.PoolMode.TRANSACTION, True, id="tx-prep"),
        pytest.param(pg.enums.PoolMode.TRANSACTION, False, id="tx-unnamed"),
    ]


def _query_by_tag(report: SqlCoverageReport, tag: str) -> Any:
    matches = [q for q in report.queries if q.op_tag == tag]
    assert matches, (
        f"Expected query tagged {tag!r} in report; got {[q.op_tag for q in report.queries]}"
    )
    return matches[0]


def _skip_direct_under_pgbouncer(pg_info: PgContainerInfo, pool_mode: pg.enums.PoolMode) -> None:
    if pg_info.pgbouncer and pool_mode is pg.enums.PoolMode.DIRECT:
        pytest.skip("direct PoolMode requires direct PostgreSQL (not PgBouncer)")


# ---------------------------------------------------------------------------
# Vector 1: Pipeline partial failure & error fidelity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("pool_mode", "prepared_statements"), _pool_mode_cases())
async def test_pipeline_partial_failure_error_fidelity_and_state_invariance(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    pool_mode: pg.enums.PoolMode,
    prepared_statements: bool,
) -> None:
    _skip_direct_under_pgbouncer(pg_info, pool_mode)
    await dorm_db.insert(_guest("dup-target@savanna.org", points=50))
    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
    )
    try:
        sel_stmt = pg.select(Guest).where(Guest.peanut_points > 0).tag("safety.pipe_fail_sel")
        ok_ins = (
            pg.insert(Guest)
            .values(_guest("rolled-back-pool@savanna.org", points=5))
            .returning(Guest.guest_id)
            .tag("safety.pipe_fail_ok")
        )
        dup_ins = (
            pg.insert(Guest)
            .values(_guest("dup-target@savanna.org", points=99))
            .returning(Guest.guest_id)
            .tag("safety.pipe_fail_dup")
        )

        # Standalone `pool.pipeline()`: stmt 0 (probed SELECT) + stmt 1 precede failing stmt 2.
        async def _run_failing_pool_pipeline() -> None:
            async with pool.pipeline() as pipe:
                pipe.add(sel_stmt)
                pipe.add(ok_ins)
                pipe.add(dup_ins)

        with sql_coverage(), pytest.raises(pg.UniqueViolationError) as pool_err:
            await _run_failing_pool_pipeline()

        assert pool_err.value.sqlstate == "23505"
        assert pool_err.value.stmt_index == 2
        assert pool_err.value.op_tag == "safety.pipe_fail_dup"
        assert pool.stats().connections_in_use == 0
        assert (
            await pool.one_or_none(
                pg.select(Guest).where(Guest.email == "rolled-back-pool@savanna.org")
            )
            is None
        )

        # `tx.pipeline()` on both lazy-first-flush and already-started transactions.
        for already_started in (False, True):
            await _assert_tx_pipeline_partial_failure(pool, sel_stmt, dup_ins, already_started)

        assert pool.stats().connections_in_use == 0
        row = await pool.one(pg.select(Guest).where(Guest.email == "dup-target@savanna.org"))
        assert row.peanut_points == 50
    finally:
        await pool.close()


async def _assert_tx_pipeline_partial_failure(
    pool: pg.Pool,
    sel_stmt: pgt.Select[Guest],
    dup_ins: pgt.Executable[object],
    already_started: bool,
) -> None:
    upd_stmt = (
        pg.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.email == "dup-target@savanna.org")
        .tag("safety.pipe_fail_upd")
    )

    async def _run_failing_tx_pipeline(tx: pgt.Transaction) -> None:
        async with tx.pipeline() as pipe:
            pipe.add(upd_stmt)
            pipe.add(dup_ins)

    async def _run_aborted_tx() -> None:
        async with pool.transaction() as tx:
            if already_started:
                await tx.all(sel_stmt)
            with pytest.raises(pg.UniqueViolationError) as tx_err:
                await _run_failing_tx_pipeline(tx)
            assert tx_err.value.sqlstate == "23505"
            assert tx_err.value.stmt_index == 1
            assert tx_err.value.op_tag == "safety.pipe_fail_dup"
            with pytest.raises(pg.PostgresError) as aborted_err:
                await tx.all(sel_stmt)
            assert aborted_err.value.sqlstate == "25P02"
            raise RuntimeError("trigger_rollback")

    with sql_coverage(), pytest.raises(RuntimeError, match="trigger_rollback"):
        await _run_aborted_tx()


async def test_pipeline_partial_failure_preserves_stmt0_probe_outcome(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(_guest("pipe-keep@savanna.org", points=40))

    stmt0 = (
        pg.select(Guest).where(Guest.email == "pipe-keep@savanna.org").tag("safety.pipe_stmt0_ok")
    )
    stmt1_dup = (
        pg.insert(Guest)
        .values(_guest("pipe-keep@savanna.org", points=99))
        .returning(Guest.guest_id)
        .tag("safety.pipe_stmt1_dup")
    )

    async def _run_sp_pipeline(tx: pgt.Transaction) -> None:
        async with tx.savepoint(), tx.pipeline() as pipe:
            pipe.add(stmt0)
            pipe.add(stmt1_dup)

    with sql_coverage() as cov:
        async with dorm_db.transaction() as tx:
            with pytest.raises(pg.UniqueViolationError) as err_info:
                await _run_sp_pipeline(tx)
            assert err_info.value.stmt_index == 1

    report = cov.report()
    q0 = _query_by_tag(report, "safety.pipe_stmt0_ok")
    assert q0.executions == 1
    assert q0.covered_count >= 1


async def test_pipeline_deferred_commit_failure_stmt_index_matches_unprobed(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="DEF-OK", name="Valid Parent"))

    sel_reg = pg.select(Region).where(Region.code == "DEF-OK").tag("safety.def_sel")
    bad_child = (
        pg.insert(Region)
        .values(Region(code="DEF-BAD", name="Broken FK", parent_region_id=999_999_999))
        .returning(Region.region_id)
        .tag("safety.def_ins")
    )

    async def _run_deferred_commit() -> None:
        async with dorm_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(sel_reg)
            pipe.add(bad_child)

    with pytest.raises(pg.ForeignKeyViolationError) as base_err:
        await _run_deferred_commit()

    with sql_coverage(), pytest.raises(pg.ForeignKeyViolationError) as cov_err:
        await _run_deferred_commit()

    assert base_err.value.sqlstate == cov_err.value.sqlstate == "23503"
    assert base_err.value.stmt_index is None
    assert cov_err.value.stmt_index is None


@pytest.mark.parametrize(
    "case_kind",
    ["skip_locked", "branchless_for_update", "nextval_select"],
)
async def test_pipeline_mixed_probed_and_unprobeable_select_does_not_fail_read_only(
    dorm_db: TestDB,
    case_kind: str,
) -> None:
    await dorm_db.insert(_guest("mix-pipe@savanna.org", points=30))
    probed_sel = pg.select(Guest).where(Guest.peanut_points > 0).tag("safety.mixed_probed")
    if case_kind == "skip_locked":
        second: Any = (
            pg.select(Guest)
            .where(Guest.peanut_points >= 0)
            .for_update(skip_locked=True)
            .tag("safety.mixed_skip_locked")
        )
    elif case_kind == "branchless_for_update":
        second = pg.select(Guest).for_update().tag("safety.mixed_branchless_lock")
    else:
        seq_reg = pg.cast(
            pg.func("pg_get_serial_sequence", pg.lit("desk.guest"), pg.lit("guest_id")),
            "regclass",
        )
        second = pg.select_expr(pg.func("nextval", seq_reg).alias("v")).tag("safety.mixed_nextval")

    # Baseline without sql_coverage() succeeds cleanly.
    async with dorm_db.pipeline() as pipe:
        h0_base = pipe.add(probed_sel)
        h1_base = pipe.add(second)
    assert len(h0_base.all()) == 1
    assert len(h1_base.all()) == 1

    # Enabling sql_coverage() must NOT turn a valid writable/locking pipeline into READ ONLY 25006.
    with sql_coverage() as cov:
        async with dorm_db.pipeline() as pipe:
            h0 = pipe.add(probed_sel)
            h1 = pipe.add(second)
    assert len(h0.all()) == 1
    assert len(h1.all()) == 1
    assert cov.report().probe_error_queries == ()


# ---------------------------------------------------------------------------
# Vector 2: Savepoint & transaction hygiene, RLS, ReadPool, stream(), one()
# ---------------------------------------------------------------------------


async def test_nested_savepoints_and_max_savepoints_hygiene(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(_guest("sp-anchor@savanna.org", points=10))

    async def _fail_nested_savepoint(tx: pgt.Transaction) -> None:
        async with tx.savepoint():
            await tx.execute(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + 100)
                .where(Guest.email == "sp-anchor@savanna.org")
                .tag("safety.sp2_upd")
            )
            await tx.insert(_guest("sp-anchor@savanna.org", points=999))

    with sql_coverage() as cov:
        # max_savepoints=2 proves internal `_pgdorm_cov` never consumes user savepoint budget.
        async with dorm_db.transaction(max_savepoints=2) as tx:
            outer_rows = await tx.all(
                pg.select(Guest).where(Guest.peanut_points >= 10).tag("safety.sp_outer_sel")
            )
            assert len(outer_rows) == 1

            async with tx.savepoint():
                await tx.execute(
                    pg.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 20)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_upd")
                )
                with pytest.raises(pg.UniqueViolationError):
                    await _fail_nested_savepoint(tx)

                mid = await tx.one(
                    pg.select(Guest)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_verify")
                )
                assert mid.peanut_points == 30

                await tx.execute(
                    pg.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 5)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_upd_after_rb")
                )

    final = await dorm_db.one(pg.select(Guest).where(Guest.email == "sp-anchor@savanna.org"))
    assert final.peanut_points == 35
    report = cov.report()
    assert report.probe_error_queries == ()
    assert _query_by_tag(report, "safety.sp1_upd_after_rb").covered_count >= 1


async def test_rls_local_settings_and_set_config_visible_inside_before_main_probes(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region, Dormitory)
    await pg_db.insert(_dorm("DE-1", "Berlin Dorm", country="DE"))
    await pg_db.insert(_dorm("FR-1", "Paris Dorm", country="FR"))

    tenant_pred = Dormitory.country == pg.func(
        "current_setting", "app.tenant_id", True, returns=str
    )
    await pgm.apply_ddl(
        pg_db,
        pgm.EnableRls(table=Dormitory, force=True),
        pgm.CreatePolicy(
            table=Dormitory,
            name="tenant_country_iso",
            using=tenant_pred,
            with_check=tenant_pred,
        ),
        schema="core",
    )

    # First statement in tx is a BeforeMain UPDATE probe: lazy BEGIN + local_settings MUST run
    # before the probe so tenant DE cannot see tenant FR's row in the probe.
    upd_fr = (
        pg.update(Dormitory)
        .set(city="Lyon")
        .where(Dormitory.country == "FR")
        .tag("safety.rls_upd_fr")
    )
    with sql_coverage() as cov_de:
        async with pg_db.transaction(
            role=pg.Role("pgdorm_rls_user"),
            local_settings={"app.tenant_id": "DE"},
        ) as tx:
            assert await tx.execute(upd_fr) == 0

    q_de = _query_by_tag(cov_de.report(), "safety.rls_upd_fr")
    assert q_de.probe_errors == ()
    covered_outcomes_de = {(b.kind.value, b.outcome) for b in q_de.covered_branches}
    assert ("where_predicate", "true") not in covered_outcomes_de
    assert ("dml_match", "zero_rows") in covered_outcomes_de

    # Mid-transaction set_config(..., true) switches tenant to FR; subsequent BeforeMain probe
    # MUST see FR's row and hit where_predicate:true + dml_match:non_zero_rows.
    with sql_coverage() as cov_fr:
        async with pg_db.transaction(
            role=pg.Role("pgdorm_rls_user"),
            local_settings={"app.tenant_id": "DE"},
        ) as tx:
            await tx.execute(
                pg.select_expr(
                    pg.func("set_config", pg.lit("app.tenant_id"), pg.lit("FR"), True)
                ).tag("safety.rls_set_config")
            )
            assert await tx.execute(upd_fr) == 1

    rep_fr = cov_fr.report()
    assert rep_fr.probe_error_queries == ()
    assert _query_by_tag(rep_fr, "safety.rls_set_config").unprobeable_reason is not None
    q_fr = _query_by_tag(rep_fr, "safety.rls_upd_fr")
    covered_outcomes_fr = {(b.kind.value, b.outcome) for b in q_fr.covered_branches}
    assert ("where_predicate", "true") in covered_outcomes_fr
    assert ("dml_match", "non_zero_rows") in covered_outcomes_fr


@pytest.mark.parametrize(("pool_mode", "prepared_statements"), _pool_mode_cases())
async def test_read_pool_read_only_safety_and_dml_rejection(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    pool_mode: pg.enums.PoolMode,
    prepared_statements: bool,
) -> None:
    _skip_direct_under_pgbouncer(pg_info, pool_mode)
    reg = await dorm_db.insert(Region(code="RO-REG", name="ReadOnly Region"))
    dorm = await dorm_db.insert(_dorm("RO-DORM", "ReadOnly Dorm"))
    await dorm_db.insert(
        Room(
            dormitory_id=dorm.dormitory_id,
            number="101",
            floor=1,
            room_category_type_id=RoomCategory.BUNK,
            max_weight_kg=3000,
            max_guests=2,
        )
    )

    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
    )
    try:
        ro = pool.read_only()
        q_reg = pg.select(Region).where(Region.code == "RO-REG").tag("safety.ro_sel")

        with sql_coverage() as cov:
            assert len(await ro.all(q_reg)) == 1
            assert (await ro.one(q_reg)).code == "RO-REG"
            assert (await ro.one_or_none(q_reg)) is not None
            assert (await ro.get(Region, reg.region_id)) is not None
            assert json.loads(await ro.json(q_reg, mode=pg.enums.JsonMode.CLIENT))
            assert json.loads(await ro.json(q_reg, mode=pg.enums.JsonMode.SERVER))
            assert json.loads(await ro.json_one(q_reg, mode=pg.enums.JsonMode.CLIENT))
            assert json.loads(await ro.json_one(q_reg, mode=pg.enums.JsonMode.SERVER))
            streamed = [batch async for batch in ro.stream(q_reg, batch_size=1)]
            assert len(streamed) == 1
            async with ro.read_transaction() as rtx:
                assert (await rtx.one(q_reg)).code == "RO-REG"

            bad_write: Any = (
                pg.update(Region)
                .set(name="Mutated")
                .where(Region.code == "RO-REG")
                .tag("safety.ro_bad_write")
            )
            with pytest.raises(pg.ReadOnlyTransactionError) as ro_err:
                await ro.all(bad_write)
            assert ro_err.value.sqlstate == "25006"

        assert pool.stats().connections_in_use == 0
        assert (await dorm_db.one(pg.select(Region).where(Region.code == "RO-REG"))).name == (
            "ReadOnly Region"
        )
        report = cov.report()
        assert report.probe_error_queries == ()
        assert _query_by_tag(report, "safety.ro_sel").covered_count >= 1
    finally:
        await pool.close()


@pytest.mark.parametrize(("pool_mode", "prepared_statements"), _pool_mode_cases())
async def test_stream_early_break_and_exception_mid_stream_hygiene(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    pool_mode: pg.enums.PoolMode,
    prepared_statements: bool,
) -> None:
    _skip_direct_under_pgbouncer(pg_info, pool_mode)
    await dorm_db.insert_many([_guest(f"stream-{i}@savanna.org", points=10 + i) for i in range(5)])

    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=1,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
        config=pg.PoolConfig(acquire_timeout=1.0),
    )
    try:
        q = (
            pg.select(Guest)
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


async def _exercise_stream_interruption(pool: pg.Pool, q: pgt.Select[Guest]) -> None:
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


async def _exercise_tx_stream_interruption(pool: pg.Pool, q: pgt.Select[Guest]) -> None:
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
    await dorm_db.insert_many(
        [
            _guest("card-1@savanna.org", points=100),
            _guest("card-2@savanna.org", points=100),
        ]
    )

    q_one_miss = pg.select(Guest).where(Guest.peanut_points > 999).tag("safety.card_one_miss")
    q_one_many = pg.select(Guest).where(Guest.peanut_points == 100).tag("safety.card_one_many")
    q_opt_many = pg.select(Guest).where(Guest.peanut_points >= 100).tag("safety.card_opt_many")
    q_jc_miss = pg.select(Guest).where(Guest.peanut_points < 0).tag("safety.card_jc_miss")
    q_jc_many = pg.select(Guest).where(Guest.peanut_points > 50).tag("safety.card_jc_many")
    q_js_miss = pg.select(Guest).where(Guest.peanut_points == -5).tag("safety.card_js_miss")
    q_js_many = pg.select(Guest).where(Guest.peanut_points > 10).tag("safety.card_js_many")

    with sql_coverage() as cov:
        with pytest.raises(pg.NoResultError):
            await dorm_db.one(q_one_miss)
        with pytest.raises(pg.MultipleResultsError):
            await dorm_db.one(q_one_many)
        with pytest.raises(pg.MultipleResultsError):
            await dorm_db.one_or_none(q_opt_many)
        with pytest.raises(pg.NoResultError):
            await dorm_db.json_one(q_jc_miss, mode=pg.enums.JsonMode.CLIENT)
        with pytest.raises(pg.MultipleResultsError):
            await dorm_db.json_one(q_jc_many, mode=pg.enums.JsonMode.CLIENT)
        with pytest.raises(pg.NoResultError):
            await dorm_db.json_one(q_js_miss, mode=pg.enums.JsonMode.SERVER)
        with pytest.raises(pg.MultipleResultsError):
            await dorm_db.json_one(q_js_many, mode=pg.enums.JsonMode.SERVER)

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
            pg.select(Region).where(Region.code == "AC-1").tag("safety.after_connect_sel")
        )
        seen.extend(r.code for r in rows)

    with sql_coverage() as cov:
        pool = await pg.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            pool_mode=pg.enums.PoolMode.DIRECT,
            config=pg.PoolConfig(after_connect=_on_connect),
        )
        try:
            assert seen == ["AC-1"]
            assert (await pool.one(pg.select_expr(pg.func("current_setting", "application_name"))))[
                0
            ] == "cov_after_connect"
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
    expected_unprobeable = {
        "safety.se_nextval": "nextval",
        "safety.se_currval": "currval",
        "safety.se_set_config": "set_config",
        "safety.se_pg_notify": "pg_notify",
        "safety.se_advisory_lock": "pg_try_advisory_xact_lock",
        "safety.se_writable_cte": "writable_cte",
        "safety.se_skip_locked": "skip_locked",
        "safety.se_volatile_udf": "next_guest_ticket",
    }
    for tag, expected_substr in expected_unprobeable.items():
        q = _query_by_tag(report, tag)
        assert q.unprobeable_reason is not None, f"{tag} MUST be unprobeable!"
        assert expected_substr in q.unprobeable_reason


async def _exercise_sequence_and_currval_side_effects(pg_db: TestDB) -> None:
    seq_reg = pg.cast(
        pg.func("pg_get_serial_sequence", pg.lit("desk.guest"), pg.lit("guest_id")),
        "regclass",
    )
    # 1. nextval(): must advance by EXACTLY 2 across 2 matching rows (never 4).
    (seq_before,) = await pg_db.one(pg.select_expr(pg.func("nextval", seq_reg)))
    assert isinstance(seq_before, int)
    nv_rows = await pg_db.all(
        pg.select(Guest)
        .columns(Guest.guest_id, pg.func("nextval", seq_reg).alias("nv"))
        .where(Guest.peanut_points > 0)
        .order_by(Guest.guest_id.asc())
        .tag("safety.se_nextval")
    )
    (seq_after,) = await pg_db.one(pg.select_expr(pg.func("nextval", seq_reg)))
    assert [r[1] for r in nv_rows] == [seq_before + 1, seq_before + 2]
    assert seq_after == seq_before + 3

    # 2. currval(): inside 1-RTT tx pipeline with ON CONFLICT DO NOTHING branch.
    async with pg_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_dorm = pipe.add(
            pg.insert(Dormitory).values(_dorm("CV-DORM", "Currval Dorm")).returning(Dormitory)
        )
        h_rp = pipe.add(
            pg.insert(RatePlan)
            .values(
                RatePlan(
                    dormitory_id=pg.currval(Dormitory.dormitory_id),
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
            pg.select(Guest)
            .columns(
                Guest.guest_id,
                pg.func("set_config", pg.lit("app.se_flag"), Guest.email, True),
            )
            .where(Guest.guest_id == g1.guest_id)
            .tag("safety.se_set_config")
        )
        assert len(sc_rows) == 1

    # 4. pg_notify(): listener MUST receive EXACTLY 1 notification (never 2).
    async with pg_db.listen("cov_safety_notify") as listener:
        await pg_db.all(
            pg.select(Guest)
            .columns(
                Guest.guest_id,
                pg.func("pg_notify", pg.lit("cov_safety_notify"), Guest.email),
            )
            .where(Guest.guest_id == g1.guest_id)
            .tag("safety.se_pg_notify")
        )
        first_msg = await asyncio.wait_for(listener.recv(), timeout=2.0)
        assert first_msg is not None
        assert first_msg.payload == "se-1@savanna.org"
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(listener.recv(), timeout=0.15)

    # 5. Advisory xact lock: marked unprobeable, acquired cleanly, blocks peer connection.
    peer_pool = await pg.Pool.connect(pg_db.dsn, max_size=2)
    try:
        async with peer_pool.transaction() as tx1:
            got = await tx1.all(
                pg.select(Guest)
                .columns(
                    Guest.guest_id,
                    pg.func("pg_try_advisory_xact_lock", pg.lit(424242)).alias("locked"),
                )
                .where(Guest.guest_id == g1.guest_id)
                .tag("safety.se_advisory_lock")
            )
            assert got == [(g1.guest_id, True)]
            async with peer_pool.transaction() as tx2:
                (peer_locked,) = await tx2.one(
                    pg.select_expr(pg.func("pg_try_advisory_xact_lock", pg.lit(424242)))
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
    bumped = pg.cte(
        "bumped",
        pg.update(Guest)
        .set(peanut_points=Guest.peanut_points + 10)
        .where(Guest.guest_id == g1.guest_id)
        .returning(Guest.guest_id, Guest.peanut_points),
    )
    wcte_rows = await pg_db.all(
        pg.with_(
            bumped,
            query=(
                pg.select(bumped)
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
            pg.select(Guest)
            .where(Guest.peanut_points > 0)
            .for_update(skip_locked=True)
            .tag("safety.se_skip_locked")
        )
        assert len(locked) == 2

    # 8. Volatile @pg.function UDF: next_guest_ticket() advances sequence ONCE (never twice).
    seq_reg = pg.cast(
        pg.func("pg_get_serial_sequence", pg.lit("desk.guest"), pg.lit("guest_id")),
        "regclass",
    )
    (ticket_before,) = await pg_db.one(pg.select_expr(pg.func("nextval", seq_reg)))
    assert isinstance(ticket_before, int)
    (seq_name_str,) = await pg_db.one(
        pg.select_expr(pg.func("pg_get_serial_sequence", pg.lit("desk.guest"), pg.lit("guest_id")))
    )
    assert isinstance(seq_name_str, str)
    udf_rows = await pg_db.all(
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            pg.func("desk.next_guest_ticket", pg.lit(seq_name_str), returns=int).alias("ticket"),
        )
        .where(Guest.guest_id == g2.guest_id)
        .tag("safety.se_volatile_udf")
    )
    (ticket_after,) = await pg_db.one(pg.select_expr(pg.func("nextval", seq_reg)))
    assert udf_rows == [(g2.guest_id, ticket_before + 1)]
    assert ticket_after == ticket_before + 2


# ---------------------------------------------------------------------------
# Vector 4: Observability invariance (`trace`, `TelemetryHook`, `stats`, `pg_stat_statements`)
# ---------------------------------------------------------------------------


@pytest.mark.pool_mode("direct")
@pytest.mark.parametrize("prepared_statements", [True, False], ids=["prep", "unnamed"])
async def test_observability_invariance_direct_mode(
    dorm_db: TestDB,
    prepared_statements: bool,
) -> None:
    await dorm_db.insert(_guest("obs-1@savanna.org", points=60))

    sel = (
        pg.select(Guest)
        .columns(
            Guest.guest_id,
            pg.case((Guest.peanut_points >= 50, pg.lit("vip")), else_=pg.lit("std")),
        )
        .where(Guest.email == "obs-1@savanna.org")
        .tag("safety.obs_sel")
    )
    upd = (
        pg.update(Guest)
        .set(peanut_points=Guest.peanut_points + 1)
        .where(Guest.email == "obs-1@savanna.org")
        .returning(Guest.guest_id)
        .tag("safety.obs_upd")
    )

    base = await _capture_direct_observability(
        dorm_db.dsn, sel, upd, prepared_statements=prepared_statements, with_cov=False
    )
    probed = await _capture_direct_observability(
        dorm_db.dsn, sel, upd, prepared_statements=prepared_statements, with_cov=True
    )
    assert probed == base
    assert all("_pgdorm_cov" not in sql for sql in probed["sqls"])
    assert all("_pgdorm_cov" not in sql for sql in probed["hook_sqls"])


async def _capture_direct_observability(
    dsn: str,
    sel: pgt.Select[Any],
    upd: pgt.Executable[object],
    *,
    prepared_statements: bool,
    with_cov: bool,
) -> dict[str, Any]:
    hook = _RecordingHook()
    pool = await pg.Pool.connect(
        dsn,
        max_size=1,
        pool_mode=pg.enums.PoolMode.DIRECT,
        prepared_statements=prepared_statements,
        telemetry=hook,
    )
    try:
        before = pool.stats()
        if with_cov:
            with sql_coverage():
                tr = await _run_obs_queries(pool, sel, upd)
        else:
            tr = await _run_obs_queries(pool, sel, upd)
        after = pool.stats()
        return {
            "rtts": tr.rtts,
            "stmt_count": tr.statement_count,
            "sqls": [s.sql for s in tr.statements],
            "tags": [s.op_tag for s in tr.statements],
            "prep_hits": [s.prepared_hit for s in tr.statements],
            "hook_events": len(hook.events),
            "hook_syncs": [e.sync_count for e in hook.events],
            "hook_sqls": [s.sql for e in hook.events for s in e.statements],
            "stats_delta": (
                after.rtts_total - before.rtts_total,
                after.queries_executed - before.queries_executed,
                after.prepared_hits - before.prepared_hits,
                after.prepared_misses - before.prepared_misses,
                after.errors_total - before.errors_total,
            ),
        }
    finally:
        await pool.close()


async def _run_obs_queries(
    pool: pg.Pool,
    sel: pgt.Select[Any],
    upd: pgt.Executable[object],
) -> pgt.Trace:
    async with pool.trace() as tr:
        await pool.all(sel)
        await pool.all(sel)
        async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(upd)
            pipe.add(sel)
        # Also verify pool.stream() and tx.stream() keep trace/stats identical.
        _ = [b async for b in pool.stream(sel, batch_size=1)]
        async with pool.transaction() as tx:
            _ = [b async for b in tx.stream(sel, batch_size=1)]
    return tr


async def test_observability_invariance_transaction_pool_mode_with_search_path(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="OBS-TX", name="Obs Tx Region"))
    q = pg.select(Region).where(Region.code == "OBS-TX").tag("safety.obs_tx_sel")

    async def _run(with_cov: bool) -> tuple[int, int, int, int]:
        hook = _RecordingHook()
        pool = await pg.Pool.connect(
            dorm_db.dsn,
            max_size=1,
            search_path="core",
            pool_mode=pg.enums.PoolMode.TRANSACTION,
            telemetry=hook,
        )
        try:
            before = pool.stats()
            if with_cov:
                with sql_coverage():
                    async with pool.trace() as tr:
                        assert (await pool.one(q)).code == "OBS-TX"
            else:
                async with pool.trace() as tr:
                    assert (await pool.one(q)).code == "OBS-TX"
            after = pool.stats()
            hook_stmts = sum(len(e.statements) for e in hook.events)
            return (
                tr.rtts,
                tr.statement_count,
                hook_stmts,
                after.queries_executed - before.queries_executed,
            )
        finally:
            await pool.close()

    assert await _run(with_cov=True) == await _run(with_cov=False)


@pytest.mark.pool_mode("direct")
async def test_observability_invariance_with_statement_timeout(
    dorm_db: TestDB,
) -> None:
    await dorm_db.insert(Region(code="OBS-TO", name="Timeout Region"))
    q = pg.select(Region).where(Region.code == "OBS-TO").timeout(5.0).tag("safety.obs_timeout")

    async def _run(with_cov: bool) -> tuple[int, int, int]:
        pool = await pg.Pool.connect(dorm_db.dsn, max_size=1, pool_mode=pg.enums.PoolMode.DIRECT)
        try:
            before = pool.stats()
            if with_cov:
                with sql_coverage():
                    async with pool.trace() as tr:
                        assert (await pool.one(q)).code == "OBS-TO"
            else:
                async with pool.trace() as tr:
                    assert (await pool.one(q)).code == "OBS-TO"
            after = pool.stats()
            return (tr.rtts, tr.statement_count, after.queries_executed - before.queries_executed)
        finally:
            await pool.close()

    assert await _run(with_cov=True) == await _run(with_cov=False)


async def test_pg_stat_statements_o1_shapes_under_sql_coverage(
    pg_db: TestDB,
) -> None:
    await create_dorm_schema(pg_db)
    (current_dbid,) = await pg_db.one(
        pg.select(PgDatabase)
        .columns(PgDatabase.oid)
        .where(PgDatabase.datname == pg.func("current_database"))
    )

    with sql_coverage() as cov:
        for batch_idx, size in enumerate((1, 5, 10)):
            batch = [
                _guest(f"stat-b{batch_idx}-{i}@savanna.org", points=i * 10) for i in range(size)
            ]
            await pg_db.all(
                pg.insert_many(Guest, batch)
                .on_conflict_do_update(Guest.email, by_name=True)
                .returning(Guest.guest_id)
                .tag("safety.pgss_upsert")
            )

        for i in range(8):
            await pg_db.all(
                pg.select(Guest)
                .where(Guest.email == f"stat-b2-{i}@savanna.org")
                .tag("safety.pgss_sel")
            )

        for size in (1, 3, 10):
            emails = [f"stat-b2-{i}@savanna.org" for i in range(size)]
            await pg_db.all(
                pg.select(Guest).where(Guest.email.in_any(emails)).tag("safety.pgss_in_any")
            )

        for i in range(5):
            await pg_db.execute(
                pg.update(Guest)
                .set(peanut_points=Guest.peanut_points + i)
                .where(Guest.email == f"stat-b2-{i}@savanna.org")
                .tag("safety.pgss_upd")
            )

    assert cov.report().probe_error_queries == ()

    # Inspect pg_stat_statements via typed SRF + row_to_json (ZERO local pg.Table).
    raw_rows = await pg_db.all(
        pg.select_expr(pg.func("row_to_json", pg.func("pg_stat_statements", pg.lit(True))))
    )
    entries: list[dict[str, Any]] = []
    for (raw_item,) in raw_rows:
        parsed = json.loads(raw_item) if isinstance(raw_item, str) else raw_item
        if isinstance(parsed, dict):
            entries.append(parsed)
    db_entries = [e for e in entries if str(e.get("dbid")) == str(current_dbid)]

    for tag, min_calls in (
        ("/* op:safety.pgss_sel */", 8),
        ("/* op:safety.pgss_in_any */", 3),
        ("/* op:safety.pgss_upd */", 5),
        ("/* op:safety.pgss_upsert */", 3),
    ):
        matched = [
            e
            for e in db_entries
            if tag in str(e.get("query", ""))
            and "pg_stat_statements" not in str(e.get("query", ""))
        ]
        assert len(matched) == 1, f"Expected O(1) user shape for {tag}, got {matched}"
        assert matched[0]["calls"] >= min_calls

    probe_entries = [
        e
        for e in db_entries
        if ("_cov" in str(e.get("query", "")) or "bool_or(" in str(e.get("query", "")))
        and "pg_stat_statements" not in str(e.get("query", ""))
        and "SAVEPOINT" not in str(e.get("query", ""))
    ]
    assert 1 <= len(probe_entries) <= 5, (
        f"Expected O(1) probe shapes (<= 5 across 4 distinct shapes), got {len(probe_entries)}: "
        f"{[e.get('query') for e in probe_entries]}"
    )


# ---------------------------------------------------------------------------
# Vector 5: PgBouncer / PoolMode.TRANSACTION staging + stale plan (0A000) recovery
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prepared_statements", [True, False], ids=["prep", "unnamed"])
async def test_transaction_pool_mode_staging_merge_under_sql_coverage(
    dorm_db: TestDB,
    prepared_statements: bool,
) -> None:
    pool = await pg.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=prepared_statements,
    )
    try:
        merge_stmt = (
            pg.merge(Guest)
            .using(StageGuestFeed)
            .on(Guest.email)
            .when_matched_update(peanut_points=StageGuestFeed.peanut_points)
            .when_not_matched_insert(
                email=StageGuestFeed.email,
                first_name=StageGuestFeed.first_name,
                last_name=StageGuestFeed.last_name,
                species_type_id=StageGuestFeed.species_type_id,
                peanut_points=StageGuestFeed.peanut_points,
            )
            .returning(pg.merge_action(), Guest.email, Guest.peanut_points)
            .tag("safety.tx_mode_merge")
        )
        with sql_coverage() as cov:
            async with (
                pool.trace() as tr1,
                pool.transaction() as tx,
                tx.pipeline(commit=True) as pipe,
            ):
                pipe.stage(
                    StageGuestFeed,
                    [
                        StageGuestFeed(
                            email="txm@savanna.org",
                            first_name="Tx",
                            last_name="Merge",
                            species_type_id=Species.SAVANNA,
                            peanut_points=10,
                        )
                    ],
                    analyze=False,
                )
                h1 = pipe.add(merge_stmt)
            assert tr1.rtts == 1
            assert h1.all() == [("INSERT", "txm@savanna.org", 10)]

            async with (
                pool.trace() as tr2,
                pool.transaction() as tx,
                tx.pipeline(commit=True) as pipe,
            ):
                pipe.stage(
                    StageGuestFeed,
                    [
                        StageGuestFeed(
                            email="txm@savanna.org",
                            first_name="Tx",
                            last_name="Merge",
                            species_type_id=Species.SAVANNA,
                            peanut_points=25,
                        )
                    ],
                    analyze=False,
                )
                h2 = pipe.add(merge_stmt)
            assert tr2.rtts == 1
            assert h2.all() == [("UPDATE", "txm@savanna.org", 25)]

        report = cov.report()
        assert report.probe_error_queries == ()
        q = _query_by_tag(report, "safety.tx_mode_merge")
        assert q.covered_count == q.total_count
    finally:
        await pool.close()


@pytest.mark.pool_mode("transaction")
async def test_transaction_pool_mode_stale_plan_0a000_recovery_under_sql_coverage(
    pg_db: TestDB,
) -> None:
    await pg_db.create_all(Region)
    await pg_db.insert(Region(code="SP-COV", name="Original"))

    pool = await pg.Pool.connect(
        pg_db.dsn,
        max_size=1,
        search_path="core",
        pool_mode=pg.enums.PoolMode.TRANSACTION,
        prepared_statements=True,
    )
    try:
        query = pg.select(Region).where(Region.code == "SP-COV").tag("safety.stale_plan")
        with sql_coverage() as cov:
            assert (await pool.one(query)).name == "Original"

            await pgm.apply_ddl(
                pg_db,
                pgm.AlterColumnType(table="region", column="name", new_type="varchar(120)"),
                schema="core",
            )

            # Under real PgBouncer 1.21+, exec_probed_on_guard must recover from 0A000 via
            # unnamed fallback just like unprobed exec_batch_on_guard.
            assert (await pool.one(query)).name == "Original"

        assert cov.report().probe_error_queries == ()
    finally:
        await pool.close()


async def test_iterate_keyed_and_try_advisory_xact_lock_attribution(pg_db: TestDB) -> None:
    await pg_db.create_all(Region)
    root = await pg_db.one(
        pg.insert(Region).values(Region(code="R-ROOT", name="Root")).returning(Region)
    )
    await pg_db.one(
        pg.insert(Region)
        .values(Region(code="R-CHILD", name="Child", parent_region_id=root.region_id))
        .returning(Region)
    )

    def make_step(state: type[StageRegionDepth]) -> pgt.InsertFromSelect[StageRegionDepth]:
        return (
            pg.insert(state)
            .from_select(
                pg.select(state)
                .join(Region, on=Region.parent_region_id == state.region_id)
                .columns(Region.region_id, state.depth + pg.lit(1))
            )
            .on_conflict_do_update(
                state.region_id,
                depth=pg.excluded(state.depth),
                where=pg.excluded(state.depth) < state.depth,
            )
            .tag("keyed.step")
        )

    seed_stmt = (
        pg.select(Region)
        .where(Region.parent_region_id.is_null())
        .columns(Region.region_id, pg.lit(0))
        .tag("keyed.seed")
    )

    with sql_coverage() as cov:
        async with pg_db.transaction() as tx:
            locked = await tx.try_advisory_xact_lock("cov-lock")
            assert locked is True

            res1 = await tx.iterate_keyed(StageRegionDepth, seed=seed_stmt, step=make_step)
            assert res1.row_count == 2
            # Re-seeding triggers internal reset_stmt which must stay hidden from user callsites.
            res2 = await tx.iterate_keyed(StageRegionDepth, seed=seed_stmt, step=make_step)
            assert res2.row_count == 2

    report = cov.report()
    assert report.probe_error_queries == ()
    assert report.unprobeable_queries == ()
    # Only the user's seed and step queries appear (no reset, count, or advisory lock leaks).
    assert len(report.queries) == 2
    assert any(q.op_tag == "keyed.step" for q in report.queries)
    assert any("parent_region_id IS NULL" in q.sql for q in report.queries)
    assert all("DELETE FROM" not in q.sql and "count(*)" not in q.sql for q in report.queries)
    for q in report.queries:
        assert q.callsites
        assert all("_keyed.py" not in cs.file for cs in q.callsites)
        assert all(
            cs.function == "test_iterate_keyed_and_try_advisory_xact_lock_attribution"
            for cs in q.callsites
        )


async def test_single_query_failed_dml_salvages_pre_mutation_probe_hits(
    dorm_db: TestDB,
) -> None:
    g1 = await dorm_db.insert(_guest("salvage-1@savanna.org", points=10))
    g2 = await dorm_db.insert(_guest("salvage-2@savanna.org", points=20))

    with sql_coverage() as cov:
        with pytest.raises(pg.UniqueViolationError):
            await dorm_db.execute(
                pg.update(Guest)
                .set(email=g2.email)
                .where(Guest.guest_id == g1.guest_id)
                .tag("salvage.unique_err")
            )
        with pytest.raises(pg.PostgresError):
            await dorm_db.all(
                pg.select(Guest)
                .where((Guest.peanut_points / pg.lit(0)) > 0)
                .tag("salvage.div_zero")
            )

    report = cov.report()
    q_dml = _query_by_tag(report, "salvage.unique_err")
    assert q_dml.probe_errors == ()
    assert q_dml.executions == 1
    assert any(
        b.kind is pg.enums.SqlBranchKind.WHERE_PREDICATE and b.outcome == "true"
        for b in q_dml.covered_branches
    )
    # Failed DML has rows_affected=None so neither DmlMatch branch should be falsely marked hit.
    assert not any(b.kind is pg.enums.SqlBranchKind.DML_MATCH for b in q_dml.covered_branches)
    # Failed SELECT whose read-only probe never ran must not record a spurious execution.
    assert all(q.op_tag != "salvage.div_zero" for q in report.queries)
