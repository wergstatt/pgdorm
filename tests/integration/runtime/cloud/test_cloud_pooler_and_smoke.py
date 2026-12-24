import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network
from testcontainers.core.wait_strategies import LogMessageWaitStrategy

import pgdorm as pgd
from pgdorm.query import StageOptions
from pgdorm.runtime import ExplainOptions, TxOptions
from pgdorm.testing import PG18_IMAGE, PgContainerInfo, TestDB, postgres_container
from tests.test_support.dorm import (
    Guest,
    LoyaltyTierType,
    Species,
    SpeciesType,
    StageGuestFeed,
)


@pytest.mark.pool_mode("direct")
async def test_pgbouncer_zero_prepared_statements_proxy(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external:
        pytest.skip("Spins up a local PgBouncer (MAX_PREPARED_STATEMENTS=0) stack")

    network = Network()
    network.create()
    pg_box = postgres_container().with_network(network).with_network_aliases("pg0")
    bouncer = (
        DockerContainer("edoburu/pgbouncer:latest")
        .with_network(network)
        .with_exposed_ports(5432)
        .with_env("DB_HOST", "pg0")
        .with_env("DB_PORT", "5432")
        .with_env("DB_USER", "postgres")
        .with_env("DB_PASSWORD", "pgdorm_test_password")
        .with_env("DB_NAME", "pgdorm")
        .with_env("AUTH_TYPE", "scram-sha-256")
        .with_env("POOL_MODE", "transaction")
        .with_env("DEFAULT_POOL_SIZE", "4")
        .with_env("MAX_PREPARED_STATEMENTS", "0")
        .waiting_for(LogMessageWaitStrategy("process up"))
    )
    try:
        with pg_box as started_pg:
            assert started_pg.get_connection_url().startswith(
                "postgresql://postgres:pgdorm_test_password@"
            )
            bouncer.start()
            try:
                dsn = (
                    f"postgresql://postgres:pgdorm_test_password@"
                    f"{bouncer.get_container_host_ip()}:{bouncer.get_exposed_port(5432)}/pgdorm"
                )
                async with await pgd.Pool.connect(
                    dsn,
                    max_size=4,
                    pool_mode=pgd.enums.PoolMode.TRANSACTION,
                    prepared_statements=False,
                ) as pool:
                    report = await pgd.doctor(pool, write_probe=True)
                    assert report.ok is True
                    assert "prepared_statements=False" in report.recommended_connect_snippet
                    assert (
                        "pool_mode=pg.enums.PoolMode.TRANSACTION"
                        in report.recommended_connect_snippet
                    )

                    await pool.create_all(SpeciesType, LoyaltyTierType, Guest)
                    async with (
                        pool.trace() as tr,
                        pool.transaction() as tx,
                        tx.pipeline(commit=True) as pipe,
                    ):
                        pipe.stage(
                            StageGuestFeed,
                            [
                                StageGuestFeed(
                                    email="acme@dorm.test",
                                    first_name="Acme",
                                    last_name="Tusks",
                                    species_type_id=Species.SAVANNA,
                                    peanut_points=50,
                                )
                            ],
                            StageOptions(analyze=False),
                        )
                        h = pipe.add(
                            pgd.merge(Guest)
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
                            .returning(pgd.merge_action(), Guest.email, Guest.peanut_points)
                        )
                    assert tr.rtts == 1
                    assert h.all() == [("INSERT", "acme@dorm.test", 50)]
            finally:
                bouncer.stop()
    finally:
        network.remove()


@pytest.mark.cloud_smoke
async def test_cloud_conformance_smoke(
    pg_db: TestDB,
    pg_info: PgContainerInfo,
) -> None:
    """Portable PG 18+ conformance smoke suite — runs locally AND against any `--dsn`."""
    await pg_db.create_all(SpeciesType, LoyaltyTierType, Guest)

    inserted = await pg_db.all(
        pgd.insert_many(
            Guest,
            [
                Guest(
                    email="alpha@dorm.test",
                    first_name="Alpha",
                    last_name="One",
                    peanut_points=100,
                ),
                Guest(
                    email="beta@dorm.test",
                    first_name="Beta",
                    last_name="Two",
                    peanut_points=250,
                ),
            ],
        ).returning(Guest)
    )
    assert len(inserted) == 2
    assert all(row.public_id.version == 7 for row in inserted)

    # 1-RTT transaction pipeline with RLS local_settings + PG 18 RETURNING OLD/NEW
    async with (
        pg_db.trace() as tr,
        pg_db.transaction(TxOptions(local_settings={"app.tenant": "alpha"})) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        h_rls = pipe.add(pgd.select_expr(pgd.func("current_setting", "app.tenant", True)))
        h_upd = pipe.add(
            pgd.update(Guest)
            .set(peanut_points=Guest.peanut_points + 50)
            .where(Guest.email == "alpha@dorm.test")
            .returning(pgd.old(Guest.peanut_points), pgd.new(Guest.peanut_points))
            .tag("cloud.topup_credits")
        )
    assert tr.rtts == 1
    assert h_rls.one() == ("alpha",)
    assert h_upd.one() == (100, 150)

    # Transaction-pooler-safe ON COMMIT DROP staging + MERGE in 1 RTT
    merge_stmt = (
        pgd.merge(Guest)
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
        .returning(pgd.merge_action(), Guest.email, Guest.peanut_points)
        .tag("cloud.merge_credits")
    )
    async with (
        pg_db.trace() as tr_m,
        pg_db.transaction() as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="alpha@dorm.test",
                    first_name="Alpha",
                    last_name="One",
                    species_type_id=Species.SAVANNA,
                    peanut_points=175,
                ),
                StageGuestFeed(
                    email="gamma@dorm.test",
                    first_name="Gamma",
                    last_name="Three",
                    species_type_id=Species.FOREST,
                    peanut_points=500,
                ),
            ],
            StageOptions(analyze=False),
        )
        h_m = pipe.add(merge_stmt)
    assert tr_m.rtts == 1
    assert sorted(h_m.all()) == [
        ("INSERT", "gamma@dorm.test", 500),
        ("UPDATE", "alpha@dorm.test", 175),
    ]

    q_lookup = pgd.select(Guest).where(Guest.email == "alpha@dorm.test").tag("cloud.tenant_by_slug")
    assert (await pg_db.one(q_lookup)).peanut_points == 175

    report = await pgd.doctor(pg_db, write_probe=True)
    assert report.ok is True

    if pg_info.major_version >= 18 and not pg_info.is_external:
        from pgdorm.migrate import snapshot_from_tables

        plan_lookup = await pg_db.explain(q_lookup, ExplainOptions(disable_seqscan=True))
        email_uq = next(
            uq.name
            for uq in snapshot_from_tables(Guest, schema="desk").tables["guest"].unique_constraints
            if uq.columns == ("email",)
        )
        plan_lookup.assert_uses_index(email_uq)


def test_postgres_container_defaults_and_overrides(pg_info: PgContainerInfo) -> None:
    if pg_info.is_external:
        pytest.skip("Constructs local Docker testcontainers configurations")

    default_ctr = postgres_container()
    assert default_ctr.image == PG18_IMAGE
    assert default_ctr.username == "postgres"
    assert default_ctr.password == "pgdorm_test_password"
    assert default_ctr.dbname == "pgdorm"
    assert default_ctr.driver == ""

    custom_ctr = postgres_container(
        image="postgres:19-alpine",
        password="secret",
        dbname="app",
        command="postgres -c shared_preload_libraries=pg_stat_statements",
    )
    assert custom_ctr.image == "postgres:19-alpine"
    assert custom_ctr.password == "secret"
    assert custom_ctr.dbname == "app"
    assert custom_ctr._command == "postgres -c shared_preload_libraries=pg_stat_statements"
