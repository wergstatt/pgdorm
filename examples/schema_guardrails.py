# Field Note 7: Schema guardrails — topological DDL, on_delete, multi-role FKs, UniqueNulls.

import asyncio
from datetime import datetime
from typing import cast

import pgdorm as pgd
from pgdorm import Col
from schema import DATABASE_URL

SCHEMA = "ex_schema_guardrails"


class AccessZoneType(pgd.TypeTable, schema="core"):
    LOBBY = 1
    SPA = 2
    ROOFTOP = 3


class KeycardBatch(pgd.Table, schema="ops"):
    keycard_batch_id: Col[int] = pgd.pk()
    created_at: Col[datetime] = pgd.created_at()


class Keycard(pgd.Table, schema="ops"):
    keycard_id: Col[int] = pgd.pk()
    keycard_batch_id: Col[int] = pgd.fk(KeycardBatch, on_delete=pgd.enums.OnDelete.CASCADE)
    primary_access_zone_type_id: Col[AccessZoneType] = pgd.col(default=AccessZoneType.LOBBY)
    backup_access_zone_type_id: Col[AccessZoneType | None] = pgd.col(default=None)
    nfc_uid: Col[str | None] = pgd.col(default=None, unique=pgd.enums.UniqueNulls.NOT_DISTINCT)
    printed_label: Col[str | None] = pgd.col(default=None, unique=pgd.enums.UniqueNulls.DISTINCT)


async def create_and_insert_defaults(pool: pgd.Pool) -> None:
    # Arbitrary table order: create_all() sorts topologically (parents & TypeTables first).
    await pool.create_all(Keycard, KeycardBatch, AccessZoneType)

    # All columns have defaults -> pgd.insert(Table) works directly without .values().
    batch = await pool.one(pgd.insert(KeycardBatch).returning(KeycardBatch))
    print(f"default-only batch_id={batch.keycard_batch_id}")
    # => default-only batch_id=1

    card = await pool.one(
        pgd.insert(Keycard)
        .values(
            Keycard(
                keycard_batch_id=batch.keycard_batch_id,
                primary_access_zone_type_id=AccessZoneType.SPA,
                backup_access_zone_type_id=AccessZoneType.LOBBY,
                nfc_uid=None,
                printed_label=None,
            )
        )
        .returning(Keycard)
    )
    backup = card.backup_access_zone_type_id
    print(
        f"card={card.keycard_id} primary={card.primary_access_zone_type_id.name} "
        f"backup={backup.name if backup else None}"
    )
    # => card=1 primary=SPA backup=LOBBY


async def enforce_null_safe_uniqueness_and_drop(pool: pgd.Pool) -> None:
    # 1. Second NULL in `nfc_uid` (UNIQUE NULLS NOT DISTINCT) is rejected by PostgreSQL.
    try:
        await pool.execute(
            pgd.insert(Keycard).values(
                Keycard(keycard_batch_id=1, nfc_uid=None, printed_label="SPARE-2")
            )
        )
    except pgd.errors.UniqueViolationError as exc:
        print(f"duplicate NULL blocked: sqlstate={exc.sqlstate}")
        # => duplicate NULL blocked: sqlstate=23505

    # 2. Second NULL in `printed_label` (UNIQUE NULLS DISTINCT) succeeds cleanly.
    second = await pool.one(
        pgd.insert(Keycard)
        .values(Keycard(keycard_batch_id=1, nfc_uid="NFC-002", printed_label=None))
        .returning(Keycard.keycard_id, Keycard.nfc_uid)
    )
    print(f"distinct NULL allowed: id={second[0]} nfc={second[1]}")
    # => distinct NULL allowed: id=3 nfc=NFC-002

    # 3. TypeTables are read-only for application DML (evolve them via pgdorm.migrate).
    try:
        pgd.delete(cast(type[pgd.Table], AccessZoneType)).where(
            AccessZoneType.pk == AccessZoneType.SPA
        )
    except pgd.errors.UnsafeDmlError as exc:
        print(f"TypeTable DML blocked at query build: {type(exc).__name__}")
        # => TypeTable DML blocked at query build: UnsafeDmlError

    # 4. drop_all() drops in reverse topological order (children before parents).
    await pool.drop_all(AccessZoneType, KeycardBatch, Keycard)
    print("dropped cleanly in reverse topological order")
    # => dropped cleanly in reverse topological order


async def run(pool: pgd.Pool) -> None:
    await create_and_insert_defaults(pool)
    await enforce_null_safe_uniqueness_and_drop(pool)


async def main() -> None:
    async with await pgd.Pool.connect(DATABASE_URL) as pool:
        await pool.drop_schema(SCHEMA, if_exists=True, cascade=True)
        await pool.create_schema(SCHEMA)
        async with await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA) as scoped:
            await run(scoped)


if __name__ == "__main__":
    asyncio.run(main())
