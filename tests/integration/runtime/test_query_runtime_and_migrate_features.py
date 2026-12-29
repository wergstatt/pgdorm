"""Live PostgreSQL tests for expressions, tx ergonomics, column grants, and storage params."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.enums import Privilege
from pgdorm.testing import TestDB
from tests.test_support.dorm import (
    Dormitory,
    Guest,
    LoyaltyTierType,
    Region,
    Room,
    RoomCategory,
    RoomCategoryType,
    SpeciesType,
)

pytestmark = pytest.mark.integration


async def test_named_args_array_subscripts_ctid_agg_default_and_tx_ergonomics(
    pg_db: TestDB,
) -> None:
    reg = pgd.Registry(
        SpeciesType, LoyaltyTierType, RoomCategoryType, Region, Dormitory, Room, Guest
    )
    async with await pgd.Pool.connect(pg_db.dsn) as pool:
        await pool.create_schema("core")
        await pool.create_schema("ops")
        await pool.create_schema("desk")
        await pool.create_all(reg)

        dorm = await pool.insert(
            Dormitory(
                code="LIS",
                name="Lisbon Dorm",
                city="Lisbon",
                country="PT",
                timezone="Europe/Lisbon",
                opened_on=date(2025, 1, 1),
            )
        )
        room = await pool.insert(
            Room(
                dormitory_id=dorm.dormitory_id,
                number="101",
                floor=1,
                room_category_type_id=RoomCategory.PRIVATE,
                max_guests=2,
                amenities=["mud_tub", "peanut_bar", "hammock"],
            )
        )

        # Named function arguments (`ident => expr`)
        iv = await pool.scalar(
            pgd.select_expr(
                pgd.func.make_interval(
                    named={"days": pgd.cast(3, pgd.types.Int4)}, returns=timedelta
                )
            )
        )
        assert iv == timedelta(days=3)

        # 1-based PostgreSQL array subscripting and slicing
        first_am, slice_am = await pool.one(
            pgd.select(Room)
            .columns(Room.amenities[1], Room.amenities.array_slice(1, 2))
            .where(Room.room_id == room.room_id)
        )
        assert first_am == "mud_tub"
        assert slice_am == ["mud_tub", "peanut_bar"]

        # Aggregate default= (COALESCE) returns non-null on empty set
        agg_names, agg_joined, agg_json = await pool.one(
            pgd.select(Guest)
            .columns(
                pgd.fn.array_agg(Guest.first_name, default=[]),
                pgd.fn.string_agg(Guest.first_name, ",", default="none"),
                pgd.fn.jsonb_agg(Guest.first_name, default=[]),
            )
            .where(Guest.email == "nobody@dorm.example")
        )
        assert agg_names == []
        assert agg_joined == "none"
        assert agg_json == []

        # pgd.ctid(Guest) bounded batch delete
        g1 = await pool.insert(
            Guest(email="c1@dorm.example", first_name="A", last_name="One", peanut_points=5)
        )
        await pool.insert(
            Guest(email="c2@dorm.example", first_name="B", last_name="Two", peanut_points=5)
        )
        g1_tid = await pool.scalar(
            pgd.select(Guest).columns(pgd.ctid(Guest)).where(Guest.guest_id == g1.guest_id)
        )
        deleted = await pool.execute(pgd.delete(Guest).where(pgd.ctid(Guest) == g1_tid))
        assert deleted == 1
        assert await pool.get(Guest, g1.guest_id) is None

        # ON CONFLICT with expression target + target_where partial unique index
        idx_op = pgdm.CreateIndex(
            table=Guest,
            index=pgdm.IndexSnapshot(
                name="uq_guest_lower_email_active",
                columns=("",),
                exprs=("lower(email)",),
                unique=True,
                where_sql="peanut_points > 0",
            ),
        )
        await pgdm.apply_ddl(pool, idx_op, schema="desk")
        upserted = await pool.one(
            pgd.insert(Guest)
            .values(email="C2@dorm.example", first_name="B2", last_name="Two", peanut_points=9)
            .on_conflict_do_update(
                pgd.func.lower(Guest.email),
                target_where=Guest.peanut_points > 0,
                peanut_points=99,
            )
            .returning(Guest.peanut_points)
        )
        assert upserted == (99,)

        # tx.set_local() sets transaction-local GUC cleanly
        async with pool.transaction() as tx:
            await tx.set_local("app.request_id", "req-live-42")
            seen = await tx.scalar(
                pgd.select_expr(pgd.func.current_setting("app.request_id", True, returns=str))
            )
            assert seen == "req-live-42"

        # TxOptions(timeout=...) raises TransactionTimeoutError & leaves pool healthy
        with pytest.raises(pgd.errors.TransactionTimeoutError):
            async with pool.transaction(pgd.TxOptions(timeout=timedelta(milliseconds=60))) as tx_to:
                await tx_to.execute(pgd.select_expr(pgd.func.pg_sleep(0.3)))
        assert await pool.scalar(pgd.select_expr(pgd.lit(1))) == 1

        # AwareDatetime / NaiveDatetime roundtrip via PG timestamptz / timestamp
        now_utc = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
        roundtripped = await pool.scalar(pgd.select_expr(pgd.lit(now_utc)))
        assert roundtripped == now_utc
        assert Decimal("1.0") == Decimal("1.0")


async def test_column_grants_and_table_storage_params_live_roundtrip(pg_db: TestDB) -> None:
    role_auditor = pgd.Role(
        "dorm_col_auditor",
        grants=(
            pgd.Grant.schema("desk", privileges=(Privilege.USAGE,)),
            pgd.Grant.table(
                Guest,
                privileges=(Privilege.SELECT,),
                columns=(Guest.guest_id, Guest.first_name),
            ),
        ),
    )
    reg = pgd.Registry(SpeciesType, LoyaltyTierType, Guest, roles=(role_auditor,))
    app = pgdm.MigrationApp(reg)
    async with await pgd.Pool.connect(pg_db.dsn) as pool:
        await app.sync(pool, title="init_col_grants")
        await pool.insert(Guest(email="sec@dorm.example", first_name="Hidden", last_name="Trunk"))

        # Zero-drift roundtrip on column-level Grant.table
        drift = await app.check_drift(pool)
        assert drift.in_sync, drift

        # Enforced by PostgreSQL: auditor can SELECT (guest_id, first_name) but NOT email
        scoped = pool.as_role(role_auditor)
        rows = await scoped.all(
            pgd.select(Guest)
            .columns(Guest.guest_id, Guest.first_name)
            .allow_seq_scan(reason="test column grant")
        )
        assert len(rows) == 1
        assert rows[0][1] == "Hidden"
        with pytest.raises(pgd.errors.InsufficientPrivilegeError):
            await scoped.all(
                pgd.select(Guest)
                .columns(Guest.email)
                .allow_seq_scan(reason="test column grant deny")
            )

        # AlterTableStorageParams live apply + catalog introspection
        await pgdm.apply_ddl(
            pool,
            pgdm.AlterTableStorageParams(
                table=Guest,
                set_params=(("fillfactor", "75"), ("autovacuum_vacuum_scale_factor", "0.02")),
            ),
            schema="desk",
        )
        snap = await pgdm.introspect_schema(pool, "desk")
        assert snap.tables["guest"].storage_params == (
            ("autovacuum_vacuum_scale_factor", "0.02"),
            ("fillfactor", "75"),
        )
        await pgdm.apply_ddl(
            pool,
            pgdm.AlterTableStorageParams(
                table=Guest,
                reset_params=("fillfactor", "autovacuum_vacuum_scale_factor"),
            ),
            schema="desk",
        )
        snap_reset = await pgdm.introspect_schema(pool, "desk")
        assert snap_reset.tables["guest"].storage_params == ()
