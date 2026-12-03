# Multi-dormitory Row-Level Security (RLS) with 1-RTT transaction-scoped local_settings.
# Note: requires role `pgdorm_rls_user` (`CREATE ROLE pgdorm_rls_user NOLOGIN NOBYPASSRLS`).

import asyncio
from datetime import date

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory, FrontDeskNote

SCHEMA = "ex_multitenancy_rls"
RLS_ROLE = "pgdorm_rls_user"


async def configure_rls(pool: pg.Pool) -> tuple[int, int]:
    await pool.create_all(*ACT1_TABLES, FrontDeskNote)
    lis, opo = await pool.all(
        pg.insert_many(
            Dormitory,
            [
                Dormitory(
                    code="LIS",
                    name="The Elephant Dormitory — Lisbon",
                    city="Lisbon",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 5, 1),
                ),
                Dormitory(
                    code="OPO",
                    name="The Elephant Dormitory — Porto",
                    city="Porto",
                    country="PT",
                    timezone="Europe/Lisbon",
                    opened_on=date(2024, 6, 1),
                ),
            ],
        ).returning(Dormitory)
    )
    schema_name = str((await pool.one(pg.select_expr(pg.func("current_schema"))))[0])
    tenant_id = pg.cast(
        pg.func("current_setting", "app.dormitory_id", True, returns=str), "bigint", returns=int
    )

    # Typed DDL ops: grant schema privileges, FORCE RLS, and bind policy to `app.dormitory_id`.
    await pgm.apply_ddl(
        pool,
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.SCHEMA_USAGE),
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_TABLES),
        pgm.grant_schema(schema_name, role=RLS_ROLE, scope=pgm.enums.GrantScope.ALL_SEQUENCES),
        pgm.enable_rls(FrontDeskNote, force=True),
        pgm.create_policy(
            FrontDeskNote,
            name="dorm_isolation",
            using=FrontDeskNote.dormitory_id == tenant_id,
            with_check=FrontDeskNote.dormitory_id == tenant_id,
        ),
    )
    return lis.dormitory_id, opo.dormitory_id


async def exercise_tenant_isolation(pool: pg.Pool, lis_id: int, opo_id: int) -> None:
    # `local_settings` fuses `BEGIN` + `set_config(..., true)` + DML + `COMMIT` in 1 RTT
    # and stays 100% safe under PgBouncer transaction pooling (settings reset at COMMIT).
    async with (
        pool.trace() as tr,
        pool.transaction(local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}) as tx,
        tx.pipeline(commit=True) as pipe,
    ):
        pipe.add(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=lis_id, message="Extra peanuts for Jumbo")
            )
        )
    print(f"Lisbon write fused with set_config in {tr.rtts} RTT")
    # => Lisbon write fused with set_config in 1 RTT

    async with pool.transaction(
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)}
    ) as tx:
        await tx.execute(
            pg.insert(FrontDeskNote).values(
                FrontDeskNote(dormitory_id=opo_id, message="Warm mud bath for Bram")
            )
        )

    # Lisbon front desk sees ONLY Lisbon rows; Porto sees ONLY Porto rows.
    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)},
    ) as tx_lis:
        lis_notes = await tx_lis.all(pg.select(FrontDeskNote))
    print("Lisbon sees:", [(n.dormitory_id, n.message) for n in lis_notes])
    # => Lisbon sees: [(1, 'Extra peanuts for Jumbo')]

    async with pool.transaction(
        read_only=True,
        local_settings={"role": RLS_ROLE, "app.dormitory_id": str(opo_id)},
    ) as tx_opo:
        opo_notes = await tx_opo.all(pg.select(FrontDeskNote))
    print("Porto sees:", [(n.dormitory_id, n.message) for n in opo_notes])
    # => Porto sees: [(2, 'Warm mud bath for Bram')]

    # Cross-tenant write attempt is blocked by PostgreSQL RLS WITH CHECK (SQLSTATE 42501).
    try:
        async with pool.transaction(
            local_settings={"role": RLS_ROLE, "app.dormitory_id": str(lis_id)}
        ) as tx_bad:
            await tx_bad.execute(
                pg.insert(FrontDeskNote).values(
                    FrontDeskNote(dormitory_id=opo_id, message="Sneaky cross-tenant note")
                )
            )
    except pg.PostgresError as err:
        print(f"cross-tenant insert blocked by RLS: sqlstate={err.sqlstate}")
        # => cross-tenant insert blocked by RLS: sqlstate=42501


async def run(pool: pg.Pool) -> None:
    lis_id, opo_id = await configure_rls(pool)
    await exercise_tenant_isolation(pool, lis_id, opo_id)


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
