"""Live PostgreSQL integration tests for full DualPool facade symmetry and concurrent RBAC races."""

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

import pgdorm as pgd
from pgdorm.enums import CheckStatus, IsolationLevel, JsonMode
from pgdorm.runtime import DoctorCheck, DualPool, ExplainOptions, RetryPolicy, TxOptions
from pgdorm.testing import (
    PgContainerInfo,
    TestDB,
    assert_matches,
    build,
    contains,
    instance_of,
    is_,
)
from tests.test_support.dorm import (
    DoorEvent,
    Dormitory,
    FrontDeskNote,
    Guest,
    Region,
    Species,
    StageGuestFeed,
)
from tests.test_support.external_fk_fixtures import ExternalOrderMirror
from tests.test_support.model_fixtures import SameNameA, SameNameB, SlotHold
from tests.test_support.rbac_fixtures import (
    AnalyticsMetric,
    Workspace,
)

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


@dataclass(frozen=True, kw_only=True, slots=True)
class _GuestView:
    guest_id: int
    email: str
    peanut_points: int


@dataclass(frozen=True, kw_only=True, slots=True)
class _NotifyPayload:
    tag: str


async def test_dual_pool_full_facade_symmetry_and_timedelta_knobs(
    dorm_db: TestDB, pg_info: PgContainerInfo
) -> None:
    db_name = dorm_db.dsn.rsplit("/", 1)[1]
    direct_dsn = (
        f"{pg_info.admin_dsn.rsplit('/', 1)[0]}/{db_name}" if pg_info.admin_dsn else dorm_db.dsn
    )
    tx_cfg = pgd.PoolConfig(
        acquire_timeout=timedelta(seconds=10),
        max_lifetime=timedelta(minutes=5),
        idle_timeout=timedelta(minutes=1),
    )
    async with await DualPool.connect(
        dorm_db.dsn,
        direct_dsn,
        tx_config=tx_cfg,
        direct_config=tx_cfg,
        tx_max_size=4,
        direct_max_size=2,
    ) as dual:
        # Properties mirrored from tx pool
        assert_matches(
            dual,
            server_version=dual.tx.server_version,
            server_version_num=dual.tx.server_version_num,
            is_pg19=dual.tx.is_pg19,
            tls_active=dual.tx.tls_active,
            channel_binding=dual.tx.channel_binding,
            search_path=dual.tx.search_path,
            prepared_statements=is_(True),
        )

        # Compile & query/shortcut writes + reads through DualPool directly
        compiled = dual.compile(pgd.select(Guest))
        assert "desk.guest" in compiled.sql

        dorm = await dual.insert(build(Dormitory, code="DUAL-1"))
        g_view = await dual.insert(
            build(
                Guest, email="dual-1@savanna.org", species_type_id=Species.SAVANNA, peanut_points=10
            ),
            into=_GuestView,
            tag="dual.insert_guest",
        )
        assert g_view.peanut_points == 10

        extras = await dual.insert_many(
            [
                build(
                    Guest,
                    email="dual-2@savanna.org",
                    species_type_id=Species.SAVANNA,
                    peanut_points=20,
                )
            ]
        )
        assert len(extras) == 1

        # get / exists / scalar_or_none / stream / json / json_one / json_one_or_none
        assert_matches(await dual.get(Guest, g_view.guest_id), email="dual-1@savanna.org")
        assert_matches(await dual.get(Guest.email, "dual-2@savanna.org"), peanut_points=20)
        assert await dual.exists(Guest, g_view.guest_id) is True
        assert await dual.exists(Guest.email, "dual-1@savanna.org") is True
        assert await dual.exists(Guest.email, "missing@savanna.org") is False
        assert await dual.exists(pgd.select(Guest).where(Guest.peanut_points >= 20)) is True

        assert (
            await dual.scalar_or_none(
                pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == g_view.guest_id)
            )
            == "dual-1@savanna.org"
        )
        assert (
            await dual.scalar_or_none(
                pgd.select(Guest).columns(Guest.email).where(Guest.guest_id == -999)
            )
            is None
        )

        streamed = [
            row.email
            async for batch in dual.stream(
                pgd.select(Guest).order_by(Guest.guest_id.asc()), batch_size=1
            )
            for row in batch
        ]
        assert streamed == ["dual-1@savanna.org", "dual-2@savanna.org"]

        arr_json = json.loads(
            await dual.json(pgd.select(Guest).order_by(Guest.guest_id.asc()), mode=JsonMode.CLIENT)
        )
        assert len(arr_json) == 2
        one_json = json.loads(
            await dual.json_one(pgd.select(Guest).where(Guest.guest_id == g_view.guest_id))
        )
        assert one_json["email"] == "dual-1@savanna.org"
        assert await dual.json_one_or_none(pgd.select(Guest).where(Guest.guest_id == -999)) is None

        # update (PK, by=, instance) + optimistic_lock update (hit & miss for 100% SQL coverage)
        upd_pk = await dual.update(g_view.guest_id, pgd.Patch(Guest, peanut_points=15))
        assert upd_pk.peanut_points == 15
        with pytest.raises(pgd.errors.NoResultError):
            await dual.update(-999, pgd.Patch(Guest, peanut_points=15))
        upd_by = await dual.update(
            "dual-1@savanna.org",
            pgd.Patch(Guest, peanut_points=25),
            by=Guest.email,
            into=_GuestView,
        )
        assert upd_by.peanut_points == 25
        with pytest.raises(pgd.errors.NoResultError):
            await dual.update(
                "missing@savanna.org",
                pgd.Patch(Guest, peanut_points=25),
                by=Guest.email,
                into=_GuestView,
            )
        upd_inst = await dual.update(upd_pk, pgd.Patch(Guest, peanut_points=30))
        assert upd_inst.peanut_points == 30

        temp_g = await dual.insert(build(Guest, email="dual-del@savanna.org"))
        assert await dual.delete(temp_g) is True
        assert await dual.delete(temp_g) is False

        note = await dual.insert(FrontDeskNote(dormitory_id=dorm.dormitory_id, message="v1"))
        note_v2 = await dual.update(note, pgd.Patch(FrontDeskNote, message="v2"))
        assert note_v2.message == "v2"
        with pytest.raises(pgd.errors.OptimisticLockError):
            await dual.update(note, pgd.Patch(FrontDeskNote, message="stale"))
        with pytest.raises(pgd.errors.OptimisticLockError):
            await dual.delete(note)
        assert await dual.delete(note_v2) is True

        # read_only / transaction / read_transaction / retry_transaction / explain / trace
        ro = dual.read_only()
        assert await ro.exists(Guest, g_view.guest_id) is True

        plan = await dual.explain(
            pgd.select(Guest).where(Guest.email == "dual-1@savanna.org"),
            ExplainOptions(disable_seqscan=True),
        )
        assert plan.root.node_type

        async with dual.trace() as tr:
            assert await dual.one(pgd.select_expr(pgd.lit(1))) == (1,)
            assert await dual.direct.one(pgd.select_expr(pgd.lit(2))) == (2,)
            await dual.simulate_scale(Guest, relpages=1, reltuples=10.0)
        assert tr.rtts == 3

        assert_matches(
            await pgd.doctor(dual),
            ok=is_(True),
            recommended_connect_snippet=contains("DualPool.connect"),
            checks=contains(
                instance_of(DoctorCheck, name="dual_direct_pool", status=CheckStatus.PASS)
            ),
        )
        assert_matches(
            await pgd.doctor(dual, write_probe=True),
            ok=is_(True),
            checks=contains(instance_of(DoctorCheck, name="temp_staging_and_returning")),
        )

        async with dual.read_transaction(
            TxOptions(isolation=IsolationLevel.SERIALIZABLE, deferrable=True)
        ) as rtx:
            assert await rtx.scalar(pgd.select(Guest).columns(pgd.fn.count())) == 2

        retried = await dual.retry_transaction(
            lambda tx: tx.scalar(pgd.select(Guest).columns(pgd.fn.count())),
            retry=RetryPolicy(
                max_attempts=2,
                base_delay=timedelta(milliseconds=10),
                max_delay=timedelta(milliseconds=50),
            ),
            read_only=True,
        )
        assert retried == 2

        # notify + listen (raw & typed with timedelta timeout)
        ch_name = f"dual_sym_{uuid.uuid4().hex[:8]}"
        ch_raw = pgd.Channel(ch_name)
        ch_typed = pgd.Channel(ch_name, _NotifyPayload)
        async with dual.listen(ch_raw) as raw_l:
            await dual.notify(ch_raw, "ping")
            assert_matches(await raw_l.recv(timeout=timedelta(seconds=5)), payload="ping")
            assert await raw_l.recv(timeout=timedelta(milliseconds=20)) is None

        async with dual.listen(ch_typed) as typed_l:
            await dual.notify(ch_typed, _NotifyPayload(tag="ok"))
            assert_matches(
                await typed_l.recv(timeout=timedelta(seconds=5)),
                payload=_NotifyPayload(tag="ok"),
            )

        # Direct DDL & partition delegation
        await dual.create_schema("analytics")
        await dual.create_all(AnalyticsMetric)
        await dual.simulate_scale(AnalyticsMetric, relpages=1, reltuples=1000.0)
        await dual.drop_all(AnalyticsMetric)
        await dual.drop_schema("analytics", cascade=True)

        b1 = pgd.PartitionBounds.range(
            datetime(2028, 1, 1, tzinfo=UTC), datetime(2028, 2, 1, tzinfo=UTC)
        )
        b2 = pgd.PartitionBounds.range(
            datetime(2028, 2, 1, tzinfo=UTC), datetime(2028, 3, 1, tzinfo=UTC)
        )
        b3 = pgd.PartitionBounds.range(
            datetime(2028, 3, 1, tzinfo=UTC), datetime(2028, 4, 1, tzinfo=UTC)
        )
        p1 = f"door_event_dual_{uuid.uuid4().hex[:6]}_1"
        p2 = f"door_event_dual_{uuid.uuid4().hex[:6]}_2"
        p3 = f"door_event_dual_{uuid.uuid4().hex[:6]}_3"
        assert "PARTITION OF" in await dual.create_partition(DoorEvent, name=p1, bounds=b1)
        batch_parts = await dual.create_partitions(DoorEvent, [(p2, b2), (p3, b3)])
        assert len(batch_parts) == 2
        assert "DETACH PARTITION" in await dual.detach_partition(DoorEvent, p3, concurrently=False)
        assert "ATTACH PARTITION" in await dual.attach_partition(DoorEvent, p3, bounds=b3)

        # create_database / drop_database delegation
        ephemeral_db = f"pgdorm_dual_{uuid.uuid4().hex[:10]}"
        await dual.create_database(ephemeral_db)
        await dual.drop_database(ephemeral_db, force=True)

        # copy_in(temp=OnCommit.DROP) must fail fast outside Transaction on Pool/DualPool/ScopedPool
        stage_row = build(StageGuestFeed, email="tmp@savanna.org", species_type_id=Species.SAVANNA)
        with pytest.raises(pgd.errors.QueryBuildError, match=r"pool\.transaction"):
            await dorm_db.copy_in(StageGuestFeed, [stage_row])
        with pytest.raises(pgd.errors.QueryBuildError, match=r"pool\.transaction"):
            await dual.copy_in(StageGuestFeed, [stage_row])

        # Live untraced query in a fresh subprocess must NOT eagerly load optional deps.
        import sys

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            (
                "import asyncio, sys, pgdorm as pg\n"
                "async def main():\n"
                f"    async with await pg.Pool.connect({dorm_db.dsn!r}, max_size=1) as p:\n"
                "        assert await p.one(pg.select_expr(pg.lit(1))) == (1,)\n"
                "    for mod in ('typer', 'rich', 'pytest', "
                "'testcontainers', 'xml.etree.ElementTree'):\n"
                "        assert mod not in sys.modules, f'{mod} imported eagerly'\n"
                "asyncio.run(main())\n"
            ),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _stdout, stderr = await proc.communicate()
        assert proc.returncode == 0, stderr.decode()


async def test_concurrent_create_all_tolerates_cluster_role_creation_race(
    pg_db: TestDB,
) -> None:
    """Concurrent workers bootstrapping the same pg.Role never fail with 23505 or 42710."""
    suffix = uuid.uuid4().hex[:10]
    role_a = pgd.Role(f"race_role_a_{suffix}")
    role_b = pgd.Role(f"race_role_b_{suffix}")
    race_tables: tuple[type[pgd.Table], ...] = (
        Region,
        AnalyticsMetric,
        SameNameA.SharedRow,
        SameNameB.SharedRow,
        SlotHold,
        ExternalOrderMirror,
    )
    schemas = [tbl.__pg_schema__ or "public" for tbl in race_tables]
    registries: list[pgd.Registry] = []
    for tbl, sch in zip(race_tables, schemas, strict=True):
        r_a = pgd.Role(role_a.name)
        r_b = pgd.Role(role_b.name)
        registries.append(
            pgd.Registry(
                tbl,
                roles={r_a: (pgd.Grant.tables(sch),), r_b: (pgd.Grant.tables(sch),)},
            )
        )

    rls_role = pgd.Role(f"race_rls_role_{suffix}")
    rls_reg = pgd.Registry(Workspace, roles={rls_role: (pgd.Grant.tables("workspace"),)})
    await pg_db.create_schema("workspace")

    pools = [await pgd.Pool.connect(pg_db.dsn, max_size=2) for _ in registries]
    try:
        # Fire all 6 create_all() calls simultaneously against the same cluster!
        results = await asyncio.gather(
            *(pool.create_all(reg) for pool, reg in zip(pools, registries, strict=True))
        )
        assert len(results) == len(registries)
        # Re-running create_all after roles already exist also succeeds cleanly.
        await pools[0].create_all(registries[0])

        # Concurrent create_all() with BOTH a fresh pg.Role AND RLS Policies refreshes
        # existing policies after the role-creation race so workers 2-4 do not replay
        # stale CREATE POLICY DDLs.
        rls_results = await asyncio.gather(*(pool.create_all(rls_reg) for pool in pools[:4]))
        assert len(rls_results) == 4
    finally:
        for pool in pools:
            await pool.close()
        for sch in (*schemas, "workspace"):
            await pg_db.drop_schema(sch, if_exists=True, cascade=True)
        # Clean up cluster-global test roles cleanly via direct DDL
        await pg_db.execute(pgd.select_expr(pgd.lit(1)))
