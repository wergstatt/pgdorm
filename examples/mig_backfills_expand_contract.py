# Zero-downtime Expand -> RunPython Backfill -> Enforce -> Contract on canonical Guest.

import asyncio
from datetime import date, datetime
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from _variants import replace_tables
from schema import (
    DATABASE_URL,
    Country,
    Email,
    Guest,
    LoyaltyTier,
    LoyaltyTierType,
    Species,
    SpeciesType,
)

SCHEMA = "ex_mig_backfills_expand_contract"

BASE_TABLES: tuple[pg.AnyTable, ...] = (SpeciesType, LoyaltyTierType, Guest)


class AfterExpand:
    class Guest(
        pg.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pg.Col[int] = pg.pk()
        public_id: pg.Col[UUID] = pg.public_id()
        email: pg.Col[Email] = pg.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: pg.Col[Species] = pg.col(default=Species.SAVANNA)
        phone: pg.Col[str | None] = pg.col(default=None)
        phone_e164: pg.Col[str | None] = pg.col(default=None)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        reinforced_floor: pg.Col[bool] = pg.col(default=False)
        extra_peanuts: pg.Col[bool] = pg.col(default=False)
        mud_bath_access: pg.Col[bool] = pg.col(default=False)
        pillow: pg.Col[str | None] = pg.col(default=None)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Index(
                    pg.Index.col(pg.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pg.enums.IndexMethod.GIN,
                ),
            )


class AfterContract:
    class Guest(
        pg.Table, schema="desk", comment="Registered elephant guests across all dormitories."
    ):
        guest_id: pg.Col[int] = pg.pk()
        public_id: pg.Col[UUID] = pg.public_id()
        email: pg.Col[Email] = pg.col(
            unique=True, comment="Primary contact email for booking confirmations."
        )
        first_name: pg.Col[str]
        last_name: pg.Col[str]
        full_name: pg.Col[str] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        species_type_id: pg.Col[Species] = pg.col(default=Species.SAVANNA)
        phone_e164: pg.Col[str] = pg.col(index=True)
        country: pg.Col[Country | None] = pg.col(default=None)
        birth_date: pg.Col[date | None] = pg.col(default=None)
        loyalty_tier_type_id: pg.Col[LoyaltyTier] = pg.col(default=LoyaltyTier.CALF)
        peanut_points: pg.Col[int] = pg.col(default=0)
        reinforced_floor: pg.Col[bool] = pg.col(default=False)
        extra_peanuts: pg.Col[bool] = pg.col(default=False)
        mud_bath_access: pg.Col[bool] = pg.col(default=False)
        pillow: pg.Col[str | None] = pg.col(default=None)
        marketing_opt_in: pg.Col[bool] = pg.col(default=False)
        created_at: pg.Col[datetime] = pg.created_at()

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.full_name, cls.first_name.concat(" ").concat(cls.last_name)),)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.last_name, cls.guest_id),
                pg.Index(
                    pg.Index.col(pg.func("lower", cls.last_name), opclass="gin_trgm_ops"),
                    using=pg.enums.IndexMethod.GIN,
                ),
                pg.Check(pg.func("length", cls.phone_e164, returns=int) > 0),
            )


FINAL_TABLES = replace_tables(BASE_TABLES, AfterContract.Guest)


async def backfill_phone_e164(tx: pg.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pg.select(AfterExpand.Guest)
        .where(AfterExpand.Guest.phone_e164.is_null())
        .order_by(AfterExpand.Guest.guest_id.asc())
    )
    for row in pending:
        raw = (row.phone or "").replace(" ", "").replace("-", "")
        normalized = raw if raw.startswith("+") else f"+{raw}"
        await tx.execute(
            pg.update(AfterExpand.Guest)
            .set(phone_e164=normalized)
            .where(AfterExpand.Guest.guest_id == row.guest_id)
        )


async def expand_backfill_enforce_contract(pool: pg.Pool) -> None:
    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    phone_idx_name = pg.index_name(AfterContract.Guest, AfterContract.Guest.phone_e164)
    phone_chk_name = pg.constraint_name(
        AfterContract.Guest,
        kind=pg.enums.ConstraintKind.CHECK,
        check=pg.func("length", AfterContract.Guest.phone_e164, returns=int) > 0,
    )
    m_expand = pgm.Migration(
        version=pgm.new_migration_version(),
        title="add_phone_e164_col",
        ops=(
            pgm.AddColumn(
                table="guest",
                column=pgm.ColumnSnapshot(name="phone_e164", pg_type="text", nullable=True),
            ),
        ),
    )
    m_backfill = pgm.Migration(
        version=pgm.new_migration_version(),
        title="backfill_phone_e164",
        ops=(pgm.RunPython(name="normalize_phone_e164", fn=backfill_phone_e164),),
    )
    m_enforce = pgm.Migration(
        version=pgm.new_migration_version(),
        title="enforce_phone_e164",
        ops=(
            pgm.SetNotNull(table="guest", column="phone_e164"),
            pgm.AddCheck(
                table="guest",
                check=pgm.CheckSnapshot(
                    name=phone_chk_name,
                    expr_sql="length(phone_e164) > 0",
                ),
            ),
            pgm.CreateIndex(
                table="guest",
                index=pgm.IndexSnapshot(
                    name=phone_idx_name,
                    columns=("phone_e164",),
                ),
            ),
            pgm.AnalyzeTable(table="guest"),
        ),
    )
    applied = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce),
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk")),
    )
    print(f"stages 1-3 applied: {[r.title for r in applied]}")
    # => stages 1-3 applied: ['add_phone_e164_col', 'backfill_phone_e164', 'enforce_phone_e164']

    # Stage 4 (Contract): drop legacy phone column after all app pods read phone_e164.
    m_contract = pgm.Migration(
        version=pgm.new_migration_version(),
        title="drop_legacy_phone",
        ops=(pgm.DropColumn(table="guest", column="phone"),),
    )
    contracted = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=FINAL_TABLES,
        schema="desk",
        policy=pgm.MigrationPolicy(schemas=("core", "desk"), allow_destructive=True),
    )
    rows = await pool.all(
        pg.select(AfterContract.Guest)
        .columns(AfterContract.Guest.first_name, AfterContract.Guest.phone_e164)
        .order_by(AfterContract.Guest.guest_id.asc())
    )
    print(f"stage 4={[r.slug for r in contracted]}")
    # => stage 4=['<UTC_VER>_drop_legacy_phone']
    print(f"rows={rows}")
    # => rows=[('Jumbo', '+26771555010'), ('Bram', '+35191555020'), ('Pip', '+6089555030')]

    # Untracked targeted DDL helper + batched lock-safe backfill helper + live drift verification.
    await pgm.apply_ddl(pool, pgm.AnalyzeTable(table="guest"), schema="desk")
    batched = await pgm.backfill_batches(
        pool,
        AfterContract.Guest,
        where=AfterContract.Guest.peanut_points == 0,
        values={AfterContract.Guest.peanut_points: 10},
        batch_size=2,
    )
    assert batched == 3
    drift = await pgm.check_drift(pool, tables=FINAL_TABLES, schema="desk")
    assert drift.in_sync
    print(f"batched={batched} live in_sync={drift.in_sync}")
    # => batched=3 live in_sync=True


async def setup(pool: pg.Pool) -> None:
    await pgm.ensure_pgdorm_schema(pool)
    await pgm.sync_schema(pool, BASE_TABLES, title="init_guests")
    await pool.execute(
        pg.insert_many(
            Guest,
            [
                Guest(
                    email="jumbo@savanna.org",
                    first_name="Jumbo",
                    last_name="Kalahari",
                    phone="+267 71-555-010",
                ),
                Guest(
                    email="bram@mammoth.org",
                    first_name="Bram",
                    last_name="Pleistocene",
                    phone="351 91-555-020",
                ),
                Guest(
                    email="pip@borneo.org",
                    first_name="Pip",
                    last_name="Kinabatangan",
                    phone="+60 89-555-030",
                ),
            ],
        )
    )


async def run(pool: pg.Pool) -> None:
    await expand_backfill_enforce_contract(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await setup(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
