import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.model import Extension
from pgdorm.testing import PgContainerInfo, TestDB
from tests.test_support.dorm import (
    ALL_TABLES,
    Booking,
    BookingChannelType,
    BookingStatusType,
    CardPayment,
    Dormitory,
    Guest,
    LoyaltyTierType,
    Payment,
    PaymentMethodType,
    Region,
    Room,
    RoomCategoryType,
    SpeciesType,
)


@pytest.mark.integration
async def test_pool_drop_all_reverses_create_all(pg_db: TestDB) -> None:
    # Arbitrary / reversed order: create_all topologically sorts parents first;
    # drop_all drops children first without needing CASCADE.
    shuffled = (Room, Dormitory, RoomCategoryType, Region)
    await pg_db.create_all(*shuffled)

    dropped = await pg_db.drop_all(*shuffled)
    assert len(dropped) == 4
    assert dropped[0].startswith("DROP TABLE IF EXISTS ")
    assert "room" in dropped[0]
    assert "dormitory" in dropped[1]
    assert "region" in dropped[2]
    assert "room_category_type" in dropped[3]

    # Idempotent re-drop and cascade=True both succeed cleanly.
    dropped_again = await pg_db.drop_all(*shuffled, cascade=True)
    assert all("CASCADE" in sql for sql in dropped_again)

    # Tables can be cleanly recreated afterwards regardless of argument order.
    await pg_db.create_all(*shuffled)


@pytest.mark.integration
async def test_pool_create_and_drop_all_deduplicates_sti_variants(pg_db: TestDB) -> None:
    # Passing STI variant alongside its root (and before its TypeTable) succeeds cleanly.
    sti_graph = (
        CardPayment,
        Payment,
        PaymentMethodType,
        Booking,
        BookingChannelType,
        BookingStatusType,
        Dormitory,
        Guest,
        LoyaltyTierType,
        Region,
        SpeciesType,
    )
    created = await pg_db.create_all(*sti_graph)
    assert sum("CREATE TABLE" in sql for sql in created) == len(sti_graph) - 1

    dropped = await pg_db.drop_all(*reversed(sti_graph))
    assert sum("DROP TABLE" in sql for sql in dropped) == len(sti_graph) - 1
    assert any("payment" in sql for sql in dropped)
    assert any("payment_method_type" in sql for sql in dropped)


@pytest.mark.integration
async def test_drop_all_follows_the_search_path_create_all_used(
    pg_db: TestDB, pg_info: PgContainerInfo
) -> None:
    assert pg_db.schema is not None
    # A multi-schema search_path leaves no single default schema: both calls stay unqualified.
    pool = await pgd.Pool.connect(pg_db.dsn, max_size=1, search_path=[pg_db.schema, "public"])
    try:
        await pool.create_all(Region, RoomCategoryType)
        assert {"region", "room_category_type"} <= set(
            (await pgdm.introspect_schema(pg_db, "core")).tables
        )
        await pool.drop_all(Region, RoomCategoryType)
        live = await pgdm.introspect_schema(pg_db, "core")
        assert not {"region", "room_category_type"} & set(live.tables)
    finally:
        await pool.close()


@pytest.mark.integration
async def test_whole_dormitory_schema_is_created_and_dropped_in_one_round_trip(
    pg_db: TestDB,
) -> None:
    # Extensions, every CREATE TABLE/INDEX, TypeTable seeds, BEGIN, and COMMIT share one Sync.
    async with pg_db.trace() as created:
        executed = await pg_db.create_all(*ALL_TABLES)
    assert created.rtts == 1
    assert sum(sql.startswith("CREATE TABLE") for sql in executed) >= 20

    async with pg_db.trace() as dropped:
        await pg_db.drop_all(*ALL_TABLES)
    assert dropped.rtts == 1
    assert not set((await pgdm.introspect_schema(pg_db, pg_db.schema)).tables)


@pytest.mark.integration
@pytest.mark.pool_mode("direct")
async def test_pool_create_and_drop_database_in_one_rtt(pg_db: TestDB) -> None:
    db_name = f"dorm_tmp_{pg_db.schema}"
    clone_name = f"dorm_tpl_{pg_db.schema}"
    try:
        async with pg_db.trace() as tr_create:
            await pg_db.create_database(db_name)
        assert tr_create.rtts == 1

        async with pg_db.trace() as tr_tpl:
            await pg_db.create_database(clone_name, template=db_name)
        assert tr_tpl.rtts == 1

        async with pg_db.trace() as tr_drop_force:
            await pg_db.drop_database(clone_name, if_exists=True, force=True)
        assert tr_drop_force.rtts == 1

        async with pg_db.trace() as tr_drop:
            await pg_db.drop_database(db_name, if_exists=False)
        assert tr_drop.rtts == 1

        # Idempotent IF EXISTS on already-dropped database succeeds cleanly.
        await pg_db.drop_database(db_name, if_exists=True)
    finally:
        await pg_db.drop_database(clone_name, if_exists=True, force=True)
        await pg_db.drop_database(db_name, if_exists=True, force=True)


@pytest.mark.integration
async def test_create_all_installs_registry_extensions_with_custom_schema(pg_db: TestDB) -> None:
    reg = pgd.Registry(
        Region,
        extensions=(
            Extension("hstore", schema="core"),
            Extension("citext", schema="core"),
        ),
    )
    executed = await pg_db.create_all(reg)
    assert executed.count("CREATE SCHEMA IF NOT EXISTS core") == 1
    assert "CREATE EXTENSION IF NOT EXISTS hstore WITH SCHEMA core" in executed
    assert "CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA core" in executed
    schema_idx = executed.index("CREATE SCHEMA IF NOT EXISTS core")
    ext_idx = executed.index("CREATE EXTENSION IF NOT EXISTS hstore WITH SCHEMA core")
    assert schema_idx < ext_idx

    # Re-running create_all is idempotent.
    await pg_db.create_all(reg)
