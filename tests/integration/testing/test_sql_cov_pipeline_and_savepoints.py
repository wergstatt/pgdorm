"""Savepoint isolation, error fidelity, PgBouncer/ReadPool safety, and trace invariance."""

import json
from typing import Any

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import typing as pgt
from pgdorm.runtime import TxOptions
from pgdorm.testing import PgContainerInfo, TestDB, sql_coverage
from tests.integration.testing._isolation_helpers import (
    _dorm,
    _guest,
    _pool_mode_cases,
    _query_by_tag,
    _skip_direct_under_pgbouncer,
)
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    Region,
    Room,
    RoomCategory,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=19")]


@pytest.mark.parametrize(("pool_mode", "prepared_statements"), _pool_mode_cases())
async def test_pipeline_partial_failure_error_fidelity_and_state_invariance(
    dorm_db: TestDB,
    pg_info: PgContainerInfo,
    pool_mode: pgd.enums.PoolMode,
    prepared_statements: bool,
) -> None:
    _skip_direct_under_pgbouncer(pg_info, pool_mode)
    await dorm_db.insert(_guest("dup-target@savanna.org", points=50))
    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
    )
    try:
        sel_stmt = pgd.select(Guest).where(Guest.peanut_points > 0).tag("safety.pipe_fail_sel")
        ok_ins = (
            pgd.insert(Guest)
            .values(_guest("rolled-back-pool@savanna.org", points=5))
            .returning(Guest.guest_id)
            .tag("safety.pipe_fail_ok")
        )
        dup_ins = (
            pgd.insert(Guest)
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

        with sql_coverage(), pytest.raises(pgd.UniqueViolationError) as pool_err:
            await _run_failing_pool_pipeline()

        assert pool_err.value.sqlstate == "23505"
        assert pool_err.value.stmt_index == 2
        assert pool_err.value.op_tag == "safety.pipe_fail_dup"
        assert pool.stats().connections_in_use == 0
        assert (
            await pool.one_or_none(
                pgd.select(Guest).where(Guest.email == "rolled-back-pool@savanna.org")
            )
            is None
        )

        # `tx.pipeline()` on both lazy-first-flush and already-started transactions.
        for already_started in (False, True):
            await _assert_tx_pipeline_partial_failure(pool, sel_stmt, dup_ins, already_started)

        assert pool.stats().connections_in_use == 0
        row = await pool.one(pgd.select(Guest).where(Guest.email == "dup-target@savanna.org"))
        assert row.peanut_points == 50
    finally:
        await pool.close()


async def _assert_tx_pipeline_partial_failure(
    pool: pgd.Pool,
    sel_stmt: pgt.Select[Guest],
    dup_ins: pgt.Executable[object],
    already_started: bool,
) -> None:
    upd_stmt = (
        pgd.update(Guest)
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
            with pytest.raises(pgd.UniqueViolationError) as tx_err:
                await _run_failing_tx_pipeline(tx)
            assert tx_err.value.sqlstate == "23505"
            assert tx_err.value.stmt_index == 1
            assert tx_err.value.op_tag == "safety.pipe_fail_dup"
            with pytest.raises(pgd.PostgresError) as aborted_err:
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
        pgd.select(Guest).where(Guest.email == "pipe-keep@savanna.org").tag("safety.pipe_stmt0_ok")
    )
    stmt1_dup = (
        pgd.insert(Guest)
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
            with pytest.raises(pgd.UniqueViolationError) as err_info:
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

    sel_reg = pgd.select(Region).where(Region.code == "DEF-OK").tag("safety.def_sel")
    bad_child = (
        pgd.insert(Region)
        .values(Region(code="DEF-BAD", name="Broken FK", parent_region_id=999_999_999))
        .returning(Region.region_id)
        .tag("safety.def_ins")
    )

    async def _run_deferred_commit() -> None:
        async with dorm_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
            pipe.add(sel_reg)
            pipe.add(bad_child)

    with pytest.raises(pgd.ForeignKeyViolationError) as base_err:
        await _run_deferred_commit()

    with sql_coverage(), pytest.raises(pgd.ForeignKeyViolationError) as cov_err:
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
    probed_sel = pgd.select(Guest).where(Guest.peanut_points > 0).tag("safety.mixed_probed")
    if case_kind == "skip_locked":
        second: Any = (
            pgd.select(Guest)
            .where(Guest.peanut_points >= 0)
            .for_update(skip_locked=True)
            .tag("safety.mixed_skip_locked")
        )
    elif case_kind == "branchless_for_update":
        second = pgd.select(Guest).for_update().tag("safety.mixed_branchless_lock")
    else:
        seq_reg = pgd.cast(
            pgd.func("pg_get_serial_sequence", pgd.lit("desk.guest"), pgd.lit("guest_id")),
            "regclass",
            returns=str,
        )
        second = pgd.select_expr(pgd.func("nextval", seq_reg).alias("v")).tag(
            "safety.mixed_nextval"
        )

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
                pgd.update(Guest)
                .set(peanut_points=Guest.peanut_points + 100)
                .where(Guest.email == "sp-anchor@savanna.org")
                .tag("safety.sp2_upd")
            )
            await tx.insert(_guest("sp-anchor@savanna.org", points=999))

    with sql_coverage() as cov:
        # max_savepoints=2 proves internal `_pgdorm_cov` never consumes user savepoint budget.
        async with dorm_db.transaction(TxOptions(max_savepoints=2)) as tx:
            outer_rows = await tx.all(
                pgd.select(Guest).where(Guest.peanut_points >= 10).tag("safety.sp_outer_sel")
            )
            assert len(outer_rows) == 1

            async with tx.savepoint():
                await tx.execute(
                    pgd.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 20)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_upd")
                )
                with pytest.raises(pgd.UniqueViolationError):
                    await _fail_nested_savepoint(tx)

                mid = await tx.one(
                    pgd.select(Guest)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_verify")
                )
                assert mid.peanut_points == 30

                await tx.execute(
                    pgd.update(Guest)
                    .set(peanut_points=Guest.peanut_points + 5)
                    .where(Guest.email == "sp-anchor@savanna.org")
                    .tag("safety.sp1_upd_after_rb")
                )

    final = await dorm_db.one(pgd.select(Guest).where(Guest.email == "sp-anchor@savanna.org"))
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

    tenant_pred = Dormitory.country == pgd.func(
        "current_setting", "app.tenant_id", True, returns=str
    )
    await pgdm.apply_ddl(
        pg_db,
        pgdm.EnableRls(table=Dormitory, force=True),
        pgdm.CreatePolicy(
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
        pgd.update(Dormitory)
        .set(city="Lyon")
        .where(Dormitory.country == "FR")
        .tag("safety.rls_upd_fr")
    )
    with sql_coverage() as cov_de:
        async with pg_db.transaction(
            TxOptions(local_settings={"app.tenant_id": "DE"}),
            role=pgd.Role("pgdorm_rls_user"),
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
            TxOptions(local_settings={"app.tenant_id": "DE"}),
            role=pgd.Role("pgdorm_rls_user"),
        ) as tx:
            await tx.execute(
                pgd.select_expr(
                    pgd.func("set_config", pgd.lit("app.tenant_id"), pgd.lit("FR"), True)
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
    pool_mode: pgd.enums.PoolMode,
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

    pool = await pgd.Pool.connect(
        dorm_db.dsn,
        max_size=2,
        pool_mode=pool_mode,
        prepared_statements=prepared_statements,
    )
    try:
        ro = pool.read_only()
        q_reg = pgd.select(Region).where(Region.code == "RO-REG").tag("safety.ro_sel")

        with sql_coverage() as cov:
            assert len(await ro.all(q_reg)) == 1
            assert (await ro.one(q_reg)).code == "RO-REG"
            assert (await ro.one_or_none(q_reg)) is not None
            assert (await ro.get(Region, reg.region_id)) is not None
            assert json.loads(await ro.json(q_reg, mode=pgd.enums.JsonMode.CLIENT))
            assert json.loads(await ro.json(q_reg, mode=pgd.enums.JsonMode.SERVER))
            assert json.loads(await ro.json_one(q_reg, mode=pgd.enums.JsonMode.CLIENT))
            assert json.loads(await ro.json_one(q_reg, mode=pgd.enums.JsonMode.SERVER))
            streamed = [batch async for batch in ro.stream(q_reg, batch_size=1)]
            assert len(streamed) == 1
            async with ro.read_transaction() as rtx:
                assert (await rtx.one(q_reg)).code == "RO-REG"

            bad_write: Any = (
                pgd.update(Region)
                .set(name="Mutated")
                .where(Region.code == "RO-REG")
                .tag("safety.ro_bad_write")
            )
            with pytest.raises(pgd.ReadOnlyTransactionError) as ro_err:
                await ro.all(bad_write)
            assert ro_err.value.sqlstate == "25006"

        assert pool.stats().connections_in_use == 0
        assert (await dorm_db.one(pgd.select(Region).where(Region.code == "RO-REG"))).name == (
            "ReadOnly Region"
        )
        report = cov.report()
        assert report.probe_error_queries == ()
        assert _query_by_tag(report, "safety.ro_sel").covered_count >= 1
    finally:
        await pool.close()


async def test_single_query_failed_dml_salvages_pre_mutation_probe_hits(
    dorm_db: TestDB,
) -> None:
    g1 = await dorm_db.insert(_guest("salvage-1@savanna.org", points=10))
    g2 = await dorm_db.insert(_guest("salvage-2@savanna.org", points=20))

    with sql_coverage() as cov:
        with pytest.raises(pgd.UniqueViolationError):
            await dorm_db.execute(
                pgd.update(Guest)
                .set(email=g2.email)
                .where(Guest.guest_id == g1.guest_id)
                .tag("salvage.unique_err")
            )
        with pytest.raises(pgd.PostgresError):
            await dorm_db.all(
                pgd.select(Guest)
                .where((Guest.peanut_points / pgd.lit(0)) > 0)
                .tag("salvage.div_zero")
            )

    report = cov.report()
    q_dml = _query_by_tag(report, "salvage.unique_err")
    assert q_dml.probe_errors == ()
    assert q_dml.executions == 1
    assert any(
        b.kind is pgd.enums.SqlBranchKind.WHERE_PREDICATE and b.outcome == "true"
        for b in q_dml.covered_branches
    )
    # Failed DML has rows_affected=None so neither DmlMatch branch should be falsely marked hit.
    assert not any(b.kind is pgd.enums.SqlBranchKind.DML_MATCH for b in q_dml.covered_branches)
    # Failed SELECT whose read-only probe never ran must not record a spurious execution.
    assert all(q.op_tag != "salvage.div_zero" for q in report.queries)
