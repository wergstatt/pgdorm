# Online DDL choreography, NOT NULL NOT VALID, lock modes, safe widenings, and hazard guards.

import asyncio
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL

SCHEMA = "ex_mig_online_ddl_and_hazards"


class V1:
    class Suitcase(pg.Table):
        suitcase_id: pg.Col[int] = pg.pk(default=pg.identity())
        tag: pg.Col[str] = pg.col(max_len=16)
        owner_note: pg.Col[str | None] = pg.col(default=None)
        fee: pg.Col[Decimal] = pg.col(precision=8, scale=2)
        weight_kg: pg.Col[pg.Int4]
        legacy_sticker: pg.Col[str | None] = pg.col(default=None)


class V2Online:
    class Suitcase(pg.Table):
        suitcase_id: pg.Col[int] = pg.pk(default=pg.identity())
        tag: pg.Col[str] = pg.col(unique=True)
        owner_note: pg.Col[str]
        fee: pg.Col[Decimal] = pg.col(precision=12, scale=2)
        weight_kg: pg.Col[pg.Int4]
        legacy_sticker: pg.Col[str | None] = pg.col(default=None)
        heavy_flag: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.weight_kg > 0),)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_flag, cls.weight_kg > 500),)


class V3RewriteBlocked:
    class Suitcase(pg.Table):
        suitcase_id: pg.Col[int] = pg.pk(default=pg.identity())
        tag: pg.Col[str] = pg.col(unique=True)
        owner_note: pg.Col[str]
        fee: pg.Col[Decimal] = pg.col(precision=12, scale=2)
        weight_kg: pg.Col[pg.Int4]
        legacy_sticker: pg.Col[str | None] = pg.col(default=None)
        heavy_flag: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)
        trace_id: pg.Col[UUID] = pg.col(default=pg.uuidv7())
        stored_tax: pg.Col[Annotated[Decimal, pg.Numeric(12, 2)]] = pg.generated(
            mode=pg.enums.GeneratedMode.STORED
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.weight_kg > 0),)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (
                pg.Generated(cls.heavy_flag, cls.weight_kg > 500),
                pg.Generated(cls.stored_tax, cls.fee * Decimal("0.10")),
            )


class V4DropLegacy:
    class Suitcase(pg.Table):
        suitcase_id: pg.Col[int] = pg.pk(default=pg.identity())
        tag: pg.Col[str] = pg.col(unique=True)
        owner_note: pg.Col[str]
        fee: pg.Col[Decimal] = pg.col(precision=12, scale=2)
        weight_kg: pg.Col[int]
        heavy_flag: pg.Col[bool] = pg.generated(mode=pg.enums.GeneratedMode.VIRTUAL)

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Check(cls.weight_kg > 0),)

        @classmethod
        def __generated__(cls) -> tuple[pg.Generated, ...]:
            return (pg.Generated(cls.heavy_flag, cls.weight_kg > 500),)


async def online_choreography_and_widenings(pool: pg.Pool) -> None:
    await pgm.sync_schema(pool, (V1.Suitcase,), version="0001_init", name="init_suitcase")
    await pool.execute(
        pg.insert(V1.Suitcase).values(
            V1.Suitcase(
                tag="BRASS-01",
                owner_note="Jumbo Kalahari",
                fee=Decimal("12.50"),
                weight_kg=620,
                legacy_sticker="OLD-A",
            )
        )
    )

    # Plan V1 -> V2Online: widens VARCHAR(16)->TEXT & NUMERIC(8,2)->NUMERIC(12,2), adds a
    # VIRTUAL column, adds a UNIQUE index CONCURRENTLY, and enforces NOT NULL + CHECK online.
    plan = await pgm.plan_migration(
        pool, (V2Online.Suitcase,), version="0002_online", name="online_hardening"
    )
    print(f"v2 hazards: breaking={plan.has_breaking} destructive={plan.has_destructive}")
    # => v2 hazards: breaking=False destructive=False

    step_summary = [
        (s.op_kind, s.lock_mode.name, s.transactional, s.separate_tx) for s in plan.steps
    ]
    print(f"v2 step count={len(step_summary)}")
    # => v2 step count=9
    has_nn_not_valid = any(
        s.sql and "NOT NULL" in s.sql and "NOT VALID" in s.sql for s in plan.steps
    )
    has_concurrent_uniq = any(
        s.sql and "CREATE UNIQUE INDEX CONCURRENTLY" in s.sql and not s.transactional
        for s in plan.steps
    )
    has_separate_validate = any(
        s.sql and "VALIDATE CONSTRAINT" in s.sql and s.separate_tx for s in plan.steps
    )
    print(
        f"online steps: nn_not_valid={has_nn_not_valid} "
        f"concurrent_uniq={has_concurrent_uniq} separate_validate={has_separate_validate}"
    )
    # => online steps: nn_not_valid=True concurrent_uniq=True separate_validate=True

    await pgm.sync_schema(
        pool, (V2Online.Suitcase,), version="0002_online", name="online_hardening"
    )
    row = await pool.one(pg.select(V2Online.Suitcase).where(V2Online.Suitcase.tag == "BRASS-01"))
    print(f"preserved row: tag={row.tag} heavy_flag={row.heavy_flag}")
    # => preserved row: tag=BRASS-01 heavy_flag=True


async def hazard_guardrails_and_opt_ins(pool: pg.Pool) -> None:
    # Volatile defaults (uuidv7) and STORED generated columns force a full table rewrite.
    try:
        await pgm.sync_schema(pool, (V3RewriteBlocked.Suitcase,), version="0003_rewrite")
    except pgm.UnsafeMigrationError as exc:
        codes = ", ".join(sorted(h.code for h in exc.hazards))
        print(f"rewrite hazards: {codes}")
        # => rewrite hazards: stored_generated_column_rewrite, volatile_column_default_rewrite

    # Dropping a column + INT4->INT8 rewrite both fail closed as DESTRUCTIVE hazards.
    try:
        await pgm.sync_schema(pool, (V4DropLegacy.Suitcase,), version="0004_cleanup")
    except pgm.UnsafeMigrationError as exc:
        pairs = ", ".join(sorted({f"{h.level.name}:{h.code}" for h in exc.hazards}))
        print(f"drop+rewrite: {pairs}")
        # => drop+rewrite: DESTRUCTIVE:alter_column_type_rewrite, DESTRUCTIVE:drop_column

    # Once reviewed for a maintenance window, explicit opt-in flags allow execution.
    rec = await pgm.sync_schema(
        pool,
        (V4DropLegacy.Suitcase,),
        version="0004_cleanup",
        name="drop_legacy_and_widen_int8",
        allow_breaking=True,
        allow_destructive=True,
    )
    assert rec is not None
    drift = await pgm.check_drift(pool, tables=(V4DropLegacy.Suitcase,))
    print(f"opted-in migration={rec.version} in_sync={drift.in_sync}")
    # => opted-in migration=0004_cleanup in_sync=True


async def run(pool: pg.Pool) -> None:
    await online_choreography_and_widenings(pool)
    await hazard_guardrails_and_opt_ins(pool)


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
