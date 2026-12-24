"""Live PG integration tests for ReadPipeline, shortcuts (get/exists/scalar), insert, and update."""

from dataclasses import dataclass

import pytest

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.runtime import TxOptions
from pgdorm.testing import TestDB, assert_sql_cov, sql_coverage
from tests.test_support.dorm import Guest, Region, SecurityAlert
from tests.test_support.factories import seed_full_dorm

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestSummary:
    guest_id: int
    email: str
    peanut_points: int


async def test_shortcuts_hit_and_miss_across_executors_and_pipelines(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    jumbo = seed.guests[0]
    miss_id = 999_999
    miss_email = "missing@savanna.org"
    ro = dorm_db.read_only()

    # 1. get(Table, pk) & get(BoundCol, val) — hit AND miss
    assert await dorm_db.get(Guest, jumbo.guest_id) == jumbo
    assert await dorm_db.get(Guest, miss_id) is None
    assert await ro.get(Guest.email, jumbo.email) == jumbo
    assert await ro.get(Guest.email, miss_email) is None

    # 2. exists(Select), exists(Table, pk), exists(BoundCol, val) — hit AND miss
    def _points_gt(threshold: int) -> pgt.Select[Guest]:
        return pgd.select(Guest).where(Guest.peanut_points > threshold)

    assert await ro.exists(_points_gt(0)) is True
    assert await ro.exists(_points_gt(999_999)) is False
    assert await ro.exists(Guest, jumbo.guest_id) is True
    assert await ro.exists(Guest, miss_id) is False
    assert await ro.exists(Guest.email, jumbo.email) is True
    assert await ro.exists(Guest.email, miss_email) is False
    assert await ro.exists(Guest.country, jumbo.country) is True
    assert await ro.exists(Guest.country, "ZZ") is False

    # 3. scalar & scalar_or_none (Expr, ReadQuery, DML RETURNING, and shape/cardinality errors)
    assert await ro.scalar(pgd.lit(7)) == 7
    assert await ro.scalar(pgd.select(Guest).columns(pgd.count())) == len(seed.guests)
    assert (
        await ro.scalar_or_none(
            pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == jumbo.guest_id)
        )
        == jumbo.email
    )
    assert (
        await dorm_db.scalar_or_none(
            pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == miss_id)
        )
        is None
    )
    with pytest.raises(pgd.MultipleResultsError):
        await ro.scalar_or_none(pgd.select(Guest).columns(Guest.email))
    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        await ro.scalar(
            pgd.select(Guest)
            .columns(Guest.guest_id, Guest.email)
            .where(Guest.guest_id == jumbo.guest_id)  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        await ro.scalar_or_none(
            pgd.select(Guest)
            .columns(Guest.guest_id, Guest.email)
            .where(Guest.guest_id == jumbo.guest_id)  # ty: ignore[invalid-argument-type]
        )
    new_reg_id = await dorm_db.scalar(
        pgd.insert(Region)
        .values(Region(code="SCAL", name="Scalar Region"))
        .returning(Region.region_id)
    )
    assert isinstance(new_reg_id, int)
    assert new_reg_id > 0

    # 4. ReadPool.explain on ReadQuery
    plan = await ro.explain(pgd.select(Guest).where(Guest.guest_id == jumbo.guest_id))
    assert "guest" in plan.sql

    # 5. F1-full insert(row | Create, into=, tag=) on Pool and Pipeline
    created = await dorm_db.insert(
        pgd.Create(Guest, email="create@savanna.org", first_name="Create", last_name="One"),
        into=_GuestSummary,
        tag="runtime.ins_create_dto",
    )
    assert created.email == "create@savanna.org"
    assert created.peanut_points == 0

    async with dorm_db.pipeline() as wpipe:
        h_ins = wpipe.insert(
            Guest(email="pipe@savanna.org", first_name="Pipe", last_name="Two"),
            into=_GuestSummary,
            tag="runtime.ins_pipe_dto",
        )
        h_ins_full = wpipe.insert(Region(code="PIPE-R", name="Pipe Region"))
        h_w_scal = wpipe.scalar(pgd.lit(9))
        h_w_opt = wpipe.scalar(pgd.select(Region).columns(Region.code).where(Region.code == "NONE"))
    piped_summary = h_ins.one()
    assert piped_summary.email == "pipe@savanna.org"
    assert h_ins_full.one().code == "PIPE-R"
    assert h_w_scal.scalar() == 9
    assert h_w_opt.scalar_or_none() is None

    # 6. Single-row keyed update — hit AND miss for every form!
    bump_patch = pgd.Patch(Guest, peanut_points=55)
    upd_pk = await dorm_db.update(jumbo.guest_id, bump_patch)
    assert upd_pk.peanut_points == 55
    with pytest.raises(pgd.NoResultError):
        await dorm_db.update(miss_id, bump_patch)

    upd_by = await dorm_db.update(
        created.email,
        bump_patch,
        by=Guest.email,
        into=_GuestSummary,
        tag="runtime.upd_by_email",
    )
    assert upd_by == _GuestSummary(guest_id=created.guest_id, email=created.email, peanut_points=55)
    with pytest.raises(pgd.NoResultError):
        await dorm_db.update(
            miss_email,
            bump_patch,
            by=Guest.email,
            into=_GuestSummary,
            tag="runtime.upd_by_email",
        )

    upd_inst = await dorm_db.update(upd_pk, pgd.Patch(Guest, peanut_points=77))
    assert upd_inst.peanut_points == 77
    missing_inst = Guest(guest_id=miss_id, email=miss_email, first_name="No", last_name="One")
    with pytest.raises(pgd.NoResultError):
        await dorm_db.update(missing_inst, pgd.Patch(Guest, peanut_points=77))

    # Pipeline.update (1 RTT) for hit & miss
    async with dorm_db.trace() as tr_upd, dorm_db.pipeline() as wpipe:
        h_upd_hit = wpipe.update(
            piped_summary.email,
            pgd.Patch(Guest, peanut_points=88),
            by=Guest.email,
            into=_GuestSummary,
            tag="runtime.upd_by_email",
        )
        h_upd_miss = wpipe.update(
            miss_email,
            pgd.Patch(Guest, peanut_points=88),
            by=Guest.email,
            into=_GuestSummary,
            tag="runtime.upd_by_email",
        )
    assert tr_upd.rtts == 1
    assert h_upd_hit.one().peanut_points == 88
    with pytest.raises(pgd.NoResultError):
        h_upd_miss.one()

    # Composite-PK instance update (hit & miss)
    alert = await dorm_db.insert(
        SecurityAlert(
            wing="EAST",
            dormitory_id=seed.dormitories[0].dormitory_id,
            message="Gate open",
            logged_by="ada",
            shift_code="NIGHT",
        )
    )
    alert_v2 = await dorm_db.update(alert, pgd.Patch(SecurityAlert, message="Gate locked"))
    assert alert_v2.message == "Gate locked"
    missing_alert = SecurityAlert(
        security_alert_id=miss_id,
        wing="EAST",
        dormitory_id=seed.dormitories[0].dormitory_id,
        message="Ghost",
        logged_by="ada",
        shift_code="NIGHT",
    )
    with pytest.raises(pgd.NoResultError):
        await dorm_db.update(missing_alert, pgd.Patch(SecurityAlert, message="Nope"))

    # 7. Verify sql_coverage() probing on exists() and scalar_or_none()
    with sql_coverage() as cov:
        assert await dorm_db.exists(Guest, jumbo.guest_id) is True
        assert await dorm_db.exists(Guest, miss_id) is False
        assert (
            await dorm_db.scalar_or_none(
                pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == jumbo.guest_id)
            )
            == jumbo.email
        )
        assert (
            await dorm_db.scalar_or_none(
                pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == miss_id)
            )
            is None
        )
    assert_sql_cov(cov.report())


async def test_1rtt_read_pipeline_and_read_only_enforcement(dorm_db: TestDB) -> None:
    seed = await seed_full_dorm(dorm_db)
    jumbo = seed.guests[0]
    ro = dorm_db.read_only()

    # 1. ReadPool.pipeline() fuses BEGIN READ ONLY + batch + COMMIT in 1 single RTT!
    async with ro.trace() as tr, ro.pipeline() as pipe:
        h_pk = pipe.get(Guest, jumbo.guest_id)
        h_email = pipe.get(Guest.email, jumbo.email)
        h_ex_pk = pipe.exists(Guest, jumbo.guest_id)
        h_ex_col = pipe.exists(Guest.email, "missing@savanna.org")
        h_cnt = pipe.scalar(pgd.select(Guest).columns(pgd.count()))
        h_opt = pipe.scalar(
            pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == jumbo.guest_id)
        )
        h_col = pipe.add(
            pgd.select(Guest).columns(Guest.guest_id).where(Guest.guest_id == jumbo.guest_id)
        )
    assert tr.rtts == 1
    assert h_pk.one_or_none() == jumbo
    assert h_email.one() == jumbo
    assert h_ex_pk.scalar() is True
    assert h_ex_col.scalar() is False
    assert h_cnt.scalar() == len(seed.guests)
    assert h_opt.scalar_or_none() == jumbo.email
    assert h_col.scalar() == jumbo.guest_id

    # 2. Empty ReadPool.pipeline() costs 0 RTTs
    async with ro.trace() as tr_empty, ro.pipeline():
        pass
    assert tr_empty.rtts == 0

    # 3. Multi-wave ReadPool.pipeline() shares one READ ONLY snapshot and commits cleanly
    async with ro.pipeline() as pipe:
        h_w1 = pipe.scalar(pgd.lit(10))

        @pipe.wave
        def _follow_up_batch(p: pgt.ReadPipeline) -> None:
            p.scalar(pgd.lit(h_w1.scalar() + 5))

        await pipe.flush()
    assert h_w1.scalar() == 10

    # 3b. Manual flush followed by clean empty exit commits the lazy READ ONLY tx
    async with ro.pipeline() as pipe_flush:
        h_flushed = pipe_flush.scalar(pgd.lit(11))
        await pipe_flush.flush()
    assert h_flushed.scalar() == 11

    # 4. ReadTransaction.pipeline() batches inside an open read tx (1 batch RTT + 1 COMMIT RTT)
    async with ro.trace() as tr_rtx, ro.read_transaction() as rtx:
        async with rtx.pipeline() as rpipe:
            h1 = rpipe.get(Guest, jumbo.guest_id)
            h2 = rpipe.exists(Guest, 999_999)
        assert h1.one() == jumbo
        assert h2.scalar() is False
    assert tr_rtx.rtts == 2

    # 4b. ReadTransaction.pipeline(commit=True) fuses BEGIN READ ONLY + set_config + COMMIT in 1 RTT
    tenant_setting = pgd.setting("app.tenant_id", str)
    async with (
        dorm_db.trace() as tr_rtx_fused,
        dorm_db.read_transaction(TxOptions(local_settings={tenant_setting: "DE"})) as rtx_fused,
    ):
        async with rtx_fused.pipeline(commit=True) as rpipe_fused:
            h_tenant = rpipe_fused.scalar(tenant_setting.current(missing_ok=False))
            h_guest = rpipe_fused.get(Guest, jumbo.guest_id)
            h_ids = rpipe_fused.add(
                pgd.select(Guest).columns(Guest.guest_id).order_by(Guest.guest_id.asc())
            )
        assert h_tenant.scalar() == "DE"
        assert h_guest.one() == jumbo
        assert h_ids.scalars() == [g.guest_id for g in seed.guests]
        with pytest.raises(RuntimeError, match="already committed"):
            await rtx_fused.all(pgd.select(Guest))
        with pytest.raises(RuntimeError, match="already committed"):
            async with rtx_fused.pipeline():
                pass  # pragma: no cover
    assert tr_rtx_fused.rtts == 1
    assert tr_rtx_fused.statements[0].sql == "BEGIN READ ONLY"
    assert tr_rtx_fused.statements[-1].sql == "COMMIT"

    # Empty ReadTransaction.pipeline(commit=True) costs 0 RTTs and closes the tx cleanly
    async with (
        ro.trace() as tr_rtx_empty,
        ro.read_transaction() as rtx_empty,
        rtx_empty.pipeline(commit=True),
    ):
        pass
    assert tr_rtx_empty.rtts == 0

    # 4c. scalars() across Pool, ReadPool, Transaction, ReadTransaction, and PipeHandle
    expected_emails = [g.email for g in seed.guests]
    q_emails = pgd.select(Guest).columns(Guest.email).order_by(Guest.guest_id.asc())
    assert await dorm_db.scalars(q_emails) == expected_emails
    assert await ro.scalars(q_emails) == expected_emails
    assert await ro.scalars(q_emails.where(Guest.guest_id == -1)) == []

    # Nullable column preserves None values in scalars()
    pillows = await ro.scalars(
        pgd.select(Guest).columns(Guest.pillow).order_by(Guest.guest_id.asc())
    )
    assert pillows == [g.pillow for g in seed.guests]

    async with dorm_db.transaction() as wtx:
        assert await wtx.scalars(q_emails) == expected_emails
        created_ids = await wtx.scalars(
            pgd.insert_many(
                Region,
                [
                    Region(code="SCL-1", name="Scalars One"),
                    Region(code="SCL-2", name="Scalars Two"),
                ],
            ).returning(Region.region_id)
        )
        assert len(created_ids) == 2
        assert all(isinstance(rid, int) for rid in created_ids)

    async with ro.read_transaction() as rtx_sc:
        assert await rtx_sc.scalars(q_emails) == expected_emails

    async with dorm_db.pipeline() as spipe:
        h_s_add = spipe.add(q_emails)
        h_s_wrap = spipe.scalar(q_emails)
    assert h_s_add.scalars() == expected_emails
    assert h_s_wrap.scalars() == expected_emails

    with pytest.raises(pgd.QueryBuildError, match="tuple of length 2"):
        await ro.scalars(
            pgd.select(Guest).columns(Guest.guest_id, Guest.email)  # ty: ignore[invalid-argument-type]
        )
    with pytest.raises(pgd.QueryBuildError, match="got Guest"):
        await dorm_db.scalars(pgd.select(Guest))  # ty: ignore[invalid-argument-type]

    # 5. Exception mid-ReadPool.pipeline() rolls back lazy READ ONLY tx without leaking conns
    pool = await pgd.Pool.connect(
        dorm_db.dsn, max_size=1, config=pgd.PoolConfig(acquire_timeout=0.5)
    )
    try:
        ro1 = pool.read_only()

        async def _abort_mid_pipeline() -> None:
            async with ro1.pipeline() as p1:
                p1.scalar(pgd.lit(1))
                await p1.flush()
                raise ValueError("abort-mid-pipeline")

        with pytest.raises(ValueError, match="abort-mid-pipeline"):
            await _abort_mid_pipeline()
        assert pool.stats().connections_in_use == 0
        assert await ro1.scalar(pgd.lit(42)) == 42

        # 6. Sneaking a write into ReadPool.pipeline() fails on PostgreSQL (25006)
        with pytest.raises(pgd.ReadOnlyTransactionError) as exc_info:
            async with ro1.pipeline() as p_bad:
                p_bad.add(
                    pgd.insert(Region).values(Region(code="RPIPE-W", name="Fail"))  # ty: ignore[invalid-argument-type]
                )
        assert exc_info.value.sqlstate == "25006"
        assert pool.stats().connections_in_use == 0
    finally:
        await pool.close()


async def test_executor_json_one_or_none_partitions_pipeline_and_testing_helpers(
    dorm_db: TestDB,
) -> None:
    from datetime import UTC, datetime

    from pgdorm.testing import reset_tables
    from tests.test_support.dorm import DoorEvent, Region, SpeciesType

    seed = await seed_full_dorm(dorm_db)
    jumbo = seed.guests[0]
    ro = dorm_db.read_only()

    # 1. json_one_or_none on Pool, ReadPool, Transaction, and ReadTransaction (hit & miss)
    q_hit = pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == jumbo.guest_id)
    q_miss = pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == -999)
    assert await dorm_db.json_one_or_none(q_hit) is not None
    assert await dorm_db.json_one_or_none(q_miss) is None
    assert await ro.json_one_or_none(q_hit) is not None
    assert await ro.json_one_or_none(q_miss) is None
    async with dorm_db.transaction() as tx:
        assert await tx.json_one_or_none(q_hit) is not None
        assert await tx.json_one_or_none(q_miss) is None
    async with ro.read_transaction() as rtx:
        assert await rtx.json_one_or_none(q_hit) is not None
        assert await rtx.json_one_or_none(q_miss) is None

    # 2. ReadPool.search_path property & comma-separated search_path normalization
    assert dorm_db.search_path == dorm_db.schema
    multi_comma = await pgd.Pool.connect(
        dorm_db.dsn,
        search_path=f"{dorm_db.schema}, public",
        config=pgd.PoolConfig(prepared_statements=False),
    )
    try:
        assert multi_comma.search_path is None
        assert multi_comma.prepared_statements is False
    finally:
        await multi_comma.close()

    async with await pgd.DualPool.connect(
        dorm_db.dsn,
        dorm_db.dsn,
        tx_config=pgd.PoolConfig(prepared_statements=False),
        direct_config=pgd.PoolConfig(prepared_statements=True),
    ) as dual:
        assert dual.tx.prepared_statements is False
        assert dual.direct.prepared_statements is True

    # 3. Pool.create_partitions & Transaction.create_partitions in 1 RTT (plus empty no-op)
    assert await dorm_db.create_partitions(DoorEvent, []) == []
    async with dorm_db.trace() as tr_parts:
        created_sqls = await dorm_db.create_partitions(
            DoorEvent,
            [
                (
                    "door_event_2027_01",
                    pgd.PartitionBounds.range(
                        datetime(2027, 1, 1, tzinfo=UTC),
                        datetime(2027, 2, 1, tzinfo=UTC),
                    ),
                ),
                (
                    "door_event_2027_02",
                    pgd.PartitionBounds.range(
                        datetime(2027, 2, 1, tzinfo=UTC),
                        datetime(2027, 3, 1, tzinfo=UTC),
                    ),
                ),
            ],
            if_not_exists=True,
        )
    assert tr_parts.rtts == 1
    assert len(created_sqls) == 2

    async with dorm_db.transaction() as tx:
        assert await tx.create_partitions(DoorEvent, []) == []
        tx_sqls = await tx.create_partitions(
            DoorEvent,
            [
                (
                    "door_event_2027_03",
                    pgd.PartitionBounds.range(
                        datetime(2027, 3, 1, tzinfo=UTC),
                        datetime(2027, 4, 1, tzinfo=UTC),
                    ),
                ),
            ],
        )
        assert len(tx_sqls) == 1

    # 4. Pipeline.advisory_xact_lock & Pipeline.notify in 1 RTT (direct pool only)
    if dorm_db.pool_mode == pgd.enums.PoolMode.DIRECT:
        async with dorm_db.listen("pipe_notify_ch") as listener:
            async with (
                dorm_db.trace() as tr_pn,
                dorm_db.transaction() as tx,
                tx.pipeline(commit=True) as p,
            ):
                p.advisory_xact_lock("dorm:pipe-lock")
                p.notify("pipe_notify_ch", "ping")
            assert tr_pn.rtts == 1
            note = await listener.recv(timeout=2.0)
            assert note is not None
            assert note.payload == "ping"

    # 5. TestDB(pool, schema=...) does not close caller's pool; reset_tables accepts Registry
    wrapped = TestDB(dorm_db, schema=dorm_db.schema)
    await wrapped.close()
    assert await dorm_db.scalar(pgd.lit(1)) == 1

    await dorm_db.insert(Region(code="RST-1", name="Reset Me"))
    reg = pgd.Registry(Region, SpeciesType)
    cleared = await reset_tables(dorm_db, reg)
    assert "region" in cleared
    assert "species_type" not in cleared
    assert await dorm_db.all(pgd.select(Region)) == []


async def test_delete_shortcut_on_pool_transaction_and_pipeline(dorm_db: TestDB) -> None:
    r1 = await dorm_db.insert(Region(code="DEL-1", name="Del One"))
    r2 = await dorm_db.insert(Region(code="DEL-2", name="Del Two"))
    r3 = await dorm_db.insert(Region(code="DEL-3", name="Del Three"))
    r4 = await dorm_db.insert(Region(code="DEL-4", name="Del Four"))

    # 1. Pool.delete(instance) -> bool (hit + miss)
    assert await dorm_db.delete(r1) is True
    assert await dorm_db.delete(r1) is False

    # 2. Pool.delete(Table, pk) & Pool.delete(Table.unique_col, val, into=Table)
    assert await dorm_db.delete(Region, r2.region_id) is True
    assert await dorm_db.delete(Region, r2.region_id) is False
    deleted_r3 = await dorm_db.delete(Region.code, r3.code, into=Region, tag="del.by_code")
    assert deleted_r3 == r3
    with pytest.raises(pgd.NoResultError):
        await dorm_db.delete(Region.code, r3.code, into=Region, tag="del.by_code")

    # 3. Pipeline.delete(...) in 1 RTT (both plain and into=Region)
    r5 = await dorm_db.insert(Region(code="DEL-5", name="Del Five"))
    async with dorm_db.trace() as tr, dorm_db.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_plain = pipe.delete(r4)
        h_ret = pipe.delete(Region, r5.region_id, into=Region)
    assert tr.rtts == 1
    assert h_plain.rows_affected == 1
    assert h_ret.one() == r5
    assert await dorm_db.all(pgd.select(Region)) == []

    # 4. Contextual NoResultError + custom one(..., error=...) across Pool, ReadPool, and Pipeline
    class _RegionMissingError(Exception):
        pass

    missing_q = pgd.select(Region).where(Region.code == "MISSING-404").tag("get_region")
    with pytest.raises(
        pgd.NoResultError, match=r"from 'region' \[tag=get_region\], got 0"
    ) as exc_i:
        await dorm_db.one(missing_q)
    assert "MISSING-404" not in str(exc_i.value)
    assert exc_i.value.table == "region"
    assert exc_i.value.tag == "get_region"
    assert exc_i.value.shape_hash is not None

    with pytest.raises(_RegionMissingError, match="custom-404"):
        await dorm_db.one(missing_q, error=lambda: _RegionMissingError("custom-404"))
    with pytest.raises(_RegionMissingError, match=r"from 'region'"):
        await dorm_db.read_only().one(missing_q, error=_RegionMissingError)

    async with dorm_db.pipeline() as pipe:
        h_miss = pipe.add(missing_q)
    with pytest.raises(_RegionMissingError, match="pipe-404"):
        h_miss.one(error=lambda: _RegionMissingError("pipe-404"))
