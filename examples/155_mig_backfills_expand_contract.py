# Zero-downtime Expand -> RunPython Backfill -> Enforce -> Contract + in-memory apply_ops.

import asyncio

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_backfills_expand_contract"


class V1:
    class GuestCard(pg.Table):
        guest_card_id: pg.Col[int] = pg.pk(default=pg.identity())
        full_name: pg.Col[str] = pg.col()


class V2Expanded:
    class GuestCard(pg.Table):
        guest_card_id: pg.Col[int] = pg.pk(default=pg.identity())
        full_name: pg.Col[str] = pg.col()
        given_name: pg.Col[str | None] = pg.col(default=None)
        family_name: pg.Col[str | None] = pg.col(default=None)


class V3Final:
    class GuestCard(pg.Table):
        guest_card_id: pg.Col[int] = pg.pk(default=pg.identity())
        given_name: pg.Col[str] = pg.col()
        family_name: pg.Col[str] = pg.col()

        __constraints__ = (
            pg.Check(expr_sql="length(given_name) > 0", name="guest_card_given_nonempty"),
            pg.Index(family_name, name="idx_guest_card_family"),
        )


async def backfill_split_names(tx: pg.Transaction) -> None:
    # 100% typed pgdorm queries inside RunPython — zero raw SQL strings, idempotent on re-run!
    pending = await tx.all(
        pg.select(V2Expanded.GuestCard)
        .where(V2Expanded.GuestCard.given_name.is_null())
        .order_by(V2Expanded.GuestCard.guest_card_id.asc())
    )
    for row in pending:
        given, _, family = row.full_name.partition(" ")
        await tx.execute(
            pg.update(V2Expanded.GuestCard)
            .set(given_name=given, family_name=family or given)
            .where(V2Expanded.GuestCard.guest_card_id == row.guest_card_id)
        )


async def expand_backfill_enforce_contract(pool: pg.Pool) -> None:
    # Seed V1 live data before starting the 4-stage rollout.
    await pgm.sync_schema(pool, (V1.GuestCard,), version="0001_init", name="init_cards")
    await pool.execute(
        pg.insert_many(
            V1.GuestCard,
            [
                V1.GuestCard(full_name="Jumbo Kalahari"),
                V1.GuestCard(full_name="Bram Pleistocene"),
                V1.GuestCard(full_name="Pip Kinabatangan"),
            ],
        )
    )

    # Stage 1 (Expand) + Stage 2 (Backfill) + Stage 3 (Enforce) — zero breaking/destructive ops!
    m_expand = pgm.Migration(
        version="0002_expand",
        name="add_split_name_cols",
        ops=(
            pgm.add_column(V2Expanded.GuestCard.given_name),
            pgm.add_column(V2Expanded.GuestCard.family_name),
        ),
    )
    m_backfill = pgm.Migration(
        version="0003_backfill",
        name="backfill_split_names",
        ops=(pgm.RunPython(name="split_full_name", fn=backfill_split_names),),
    )
    m_enforce = pgm.Migration(
        version="0004_enforce",
        name="enforce_split_names",
        ops=(
            pgm.set_not_null(V2Expanded.GuestCard.given_name),
            pgm.set_not_null(V2Expanded.GuestCard.family_name),
            pgm.add_check(
                V2Expanded.GuestCard,
                name="guest_card_given_nonempty",
                expr_sql="length(given_name) > 0",
            ),
            pgm.create_index(
                V2Expanded.GuestCard,
                V2Expanded.GuestCard.family_name,
                name="idx_guest_card_family",
            ),
            pgm.analyze_table(V2Expanded.GuestCard),
        ),
    )
    applied = await pgm.upgrade_schema(pool, (m_expand, m_backfill, m_enforce))
    print(f"stages 1-3 applied: {[r.version for r in applied]}")
    # => stages 1-3 applied: ['0002_expand', '0003_backfill', '0004_enforce']

    # Stage 4 (Contract): drop legacy column after all app pods read given_name/family_name.
    m_contract = pgm.Migration(
        version="0005_contract",
        name="drop_full_name",
        ops=(pgm.drop_column(V1.GuestCard, V1.GuestCard.full_name),),
    )
    contracted = await pgm.upgrade_schema(
        pool,
        (m_expand, m_backfill, m_enforce, m_contract),
        tables=(V3Final.GuestCard,),
        allow_destructive=True,
    )
    rows = await pool.all(
        pg.select(V3Final.GuestCard)
        .columns(V3Final.GuestCard.given_name, V3Final.GuestCard.family_name)
        .order_by(V3Final.GuestCard.guest_card_id.asc())
    )
    print(f"stage 4={[r.version for r in contracted]}")
    # => stage 4=['0005_contract']
    print(f"rows={rows}")
    # => rows=[('Jumbo', 'Kalahari'), ('Bram', 'Pleistocene'), ('Pip', 'Kinabatangan')]

    # Untracked targeted DDL helper (does not write a ledger revision) + 0-ms snapshot replay!
    await pgm.apply_ddl(pool, pgm.analyze_table(V3Final.GuestCard))
    replayed = pgm.apply_ops(
        pgm.snapshot_from_tables(V1.GuestCard, schema="public"),
        (*m_expand.ops, *m_enforce.ops, *m_contract.ops),
    )
    final_cols = [c.name for c in replayed.tables["guest_card"].columns]
    drift = await pgm.check_drift(pool, tables=(V3Final.GuestCard,))
    print(f"replay cols={final_cols} live in_sync={drift.in_sync}")
    # => replay cols=['guest_card_id', 'given_name', 'family_name'] live in_sync=True


async def run(pool: pg.Pool) -> None:
    await expand_backfill_enforce_contract(pool)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
