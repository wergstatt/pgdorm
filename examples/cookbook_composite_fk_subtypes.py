# Cookbook: Composite-FK 1:1 subtype composition vs. STI with 1-RTT pipelines and MERGE CTEs.

import asyncio
from dataclasses import dataclass

import pgdorm as pgd
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory

SCHEMA = "ex_cookbook_composite_fk_subtypes"


class ConciergeEntryType(pgd.TypeTable, schema="desk"):
    INCIDENT = 1
    SHUTTLE = 2


class ConciergeEntry(pgd.Table, schema="desk"):
    concierge_entry_id: pgd.Col[int] = pgd.pk()
    dormitory_id: pgd.Col[int] = pgd.fk(Dormitory, on_delete=pgd.enums.OnDelete.CASCADE)
    concierge_entry_type_id: pgd.Col[ConciergeEntryType] = pgd.col()
    summary: pgd.Col[str] = pgd.col()

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        # Composite UNIQUE target enables database-enforced subtype exclusivity on extension FKs.
        return (pgd.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),)


class IncidentDetail(pgd.Table, schema="desk"):
    incident_detail_id: pgd.Col[int] = pgd.pk()
    concierge_entry_id: pgd.Col[int] = pgd.col()
    concierge_entry_type_id: pgd.Col[ConciergeEntryType] = pgd.generated(
        mode=pgd.enums.GeneratedMode.STORED
    )
    severity: pgd.Col[int] = pgd.col()
    notes: pgd.Col[str] = pgd.col()

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.concierge_entry_type_id, pgd.lit(ConciergeEntryType.INCIDENT)),)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),
            pgd.ForeignKey(
                (cls.concierge_entry_id, cls.concierge_entry_type_id),
                (ConciergeEntry.concierge_entry_id, ConciergeEntry.concierge_entry_type_id),
                on_delete=pgd.enums.OnDelete.CASCADE,
            ),
        )


class ShuttleDetail(pgd.Table, schema="desk"):
    shuttle_detail_id: pgd.Col[int] = pgd.pk()
    concierge_entry_id: pgd.Col[int] = pgd.col()
    concierge_entry_type_id: pgd.Col[ConciergeEntryType] = pgd.generated(
        mode=pgd.enums.GeneratedMode.STORED
    )
    vehicle_code: pgd.Col[str] = pgd.col()
    pickup_gate: pgd.Col[str] = pgd.col()

    @classmethod
    def __generated__(cls) -> tuple[pgd.Generated, ...]:
        return (pgd.Generated(cls.concierge_entry_type_id, pgd.lit(ConciergeEntryType.SHUTTLE)),)

    @classmethod
    def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
        return (
            pgd.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),
            pgd.ForeignKey(
                (cls.concierge_entry_id, cls.concierge_entry_type_id),
                (ConciergeEntry.concierge_entry_id, ConciergeEntry.concierge_entry_type_id),
                on_delete=pgd.enums.OnDelete.CASCADE,
            ),
        )


SUBTYPE_TABLES: tuple[pgd.AnyTable, ...] = (
    ConciergeEntryType,
    ConciergeEntry,
    IncidentDetail,
    ShuttleDetail,
)


@dataclass(frozen=True, kw_only=True, slots=True)
class EntryView:
    entry: ConciergeEntry
    incident: IncidentDetail | None
    shuttle: ShuttleDetail | None


async def insert_single_subtype_1rtt(pool: pgd.Pool, dorm: Dormitory) -> ConciergeEntry:
    # Insert a parent entry and its 1:1 IncidentDetail in 1 RTT using tx.pipeline + currval.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_entry = pipe.add(
            pgd.insert(ConciergeEntry)
            .values(
                ConciergeEntry(
                    dormitory_id=dorm.dormitory_id,
                    concierge_entry_type_id=ConciergeEntryType.INCIDENT,
                    summary="Loose brass valve in mud spa",
                )
            )
            .returning(ConciergeEntry)
        )
        h_detail = pipe.add(
            pgd.insert(IncidentDetail)
            .values(
                concierge_entry_id=pgd.fn.currval(ConciergeEntry.concierge_entry_id),
                severity=2,
                notes="Maintenance notified before morning rush",
            )
            .returning(IncidentDetail)
        )
    assert tr.rtts == 1
    entry = h_entry.one()
    detail = h_detail.one()
    print(f"single-row insert ({tr.rtts} RTT): {entry.summary} [severity={detail.severity}]")
    # => single-row insert (1 RTT): Loose brass valve in mud spa [severity=2]
    return entry


async def bulk_insert_subtypes_1rtt(pool: pgd.Pool, dorm: Dormitory) -> list[ShuttleDetail]:
    # Bulk-insert N parent entries + N ShuttleDetail rows in 1 RTT via MERGE ... ON FALSE CTE.
    batch = [
        ("Airport pickup — Jumbo", "TRUNK-01", "Gate A"),
        ("Station transfer — Pip", "TRUNK-02", "Gate C"),
        ("Harbor tour — Barnaby", "TRUNK-03", "Pier 4"),
    ]
    u = pgd.unnest(
        dormitory_id=[dorm.dormitory_id] * len(batch),
        concierge_entry_type_id=[int(ConciergeEntryType.SHUTTLE)] * len(batch),
        summary=[r[0] for r in batch],
        vehicle_code=[r[1] for r in batch],
        pickup_gate=[r[2] for r in batch],
    )
    inp = pgd.cte("input", pgd.select(u))
    ins_parent = pgd.cte(
        "ins_parent",
        pgd.merge(ConciergeEntry)
        .using(inp)
        .on_never()
        .when_not_matched_insert(
            dormitory_id=inp[ConciergeEntry.dormitory_id],
            concierge_entry_type_id=inp[ConciergeEntry.concierge_entry_type_id],
            summary=inp[ConciergeEntry.summary],
        )
        .returning(
            ConciergeEntry.concierge_entry_id,
            inp[ShuttleDetail.vehicle_code],
            inp[ShuttleDetail.pickup_gate],
        ),
    )
    bulk_stmt = pgd.with_(
        inp,
        ins_parent,
        query=pgd.insert(ShuttleDetail)
        .from_select(
            pgd.select(ins_parent).columns(
                ins_parent[ConciergeEntry.concierge_entry_id],
                ins_parent[ShuttleDetail.vehicle_code],
                ins_parent[ShuttleDetail.pickup_gate],
            ),
            columns=[
                ShuttleDetail.concierge_entry_id,
                ShuttleDetail.vehicle_code,
                ShuttleDetail.pickup_gate,
            ],
        )
        .returning(ShuttleDetail),
    )
    async with pool.trace() as tr:
        shuttles = await pool.all(bulk_stmt)
    assert tr.rtts == 1
    codes = sorted(s.vehicle_code for s in shuttles)
    print(f"bulk-insert ({tr.rtts} RTT): {len(shuttles)} shuttles {codes}")
    # => bulk-insert (1 RTT): 3 shuttles ['TRUNK-01', 'TRUNK-02', 'TRUNK-03']
    return shuttles


async def hydrate_composed_entries_1rtt(pool: pgd.Pool) -> None:
    # Hydrate ConciergeEntry plus optional IncidentDetail and ShuttleDetail slices in 1 RTT.
    q = (
        pgd.select(ConciergeEntry)
        .left_join(IncidentDetail)
        .left_join(ShuttleDetail)
        .order_by(ConciergeEntry.concierge_entry_id.asc())
        .into(EntryView)
    )
    async with pool.trace() as tr:
        views = await pool.all(q)
    assert tr.rtts == 1
    print(f"hydrated {len(views)} composed entries ({tr.rtts} RTT):")
    # => hydrated 4 composed entries (1 RTT):
    for view in views:
        if view.incident is not None:
            print(f"  INCIDENT: {view.entry.summary} -> sev={view.incident.severity}")
            # =>   INCIDENT: Loose brass valve in mud spa -> sev=2
        elif view.shuttle is not None:
            print(
                f"  SHUTTLE: {view.entry.summary} -> "
                f"{view.shuttle.vehicle_code} @ {view.shuttle.pickup_gate}"
            )
            # =>   SHUTTLE: Airport pickup — Jumbo -> TRUNK-01 @ Gate A
            # =>   SHUTTLE: Station transfer — Pip -> TRUNK-02 @ Gate C
            # =>   SHUTTLE: Harbor tour — Barnaby -> TRUNK-03 @ Pier 4


async def verify_db_enforced_exclusivity(
    pool: pgd.Pool, incident_entry: ConciergeEntry, shuttle: ShuttleDetail
) -> None:
    # Prove PostgreSQL rejects wrong subtypes, parent type mutations, duplicates, and cascades.
    try:
        await pool.execute(
            pgd.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=shuttle.concierge_entry_id,
                    severity=5,
                    notes="Wrong subtype table",
                )
            )
        )
    except pgd.errors.ForeignKeyViolationError:
        print("wrong subtype blocked by composite FK: ForeignKeyViolationError")
        # => wrong subtype blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pgd.update(ConciergeEntry)
            .set(concierge_entry_type_id=ConciergeEntryType.SHUTTLE)
            .where(ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id)
        )
    except pgd.errors.ForeignKeyViolationError:
        print("parent type mutation blocked by composite FK: ForeignKeyViolationError")
        # => parent type mutation blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pgd.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=incident_entry.concierge_entry_id,
                    severity=1,
                    notes="Duplicate 1:1 child",
                )
            )
        )
    except pgd.errors.UniqueViolationError:
        print("duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError")
        # => duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError

    await pool.execute(
        pgd.delete(ConciergeEntry).where(
            ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id
        )
    )
    remaining = await pool.scalar(pgd.select(IncidentDetail).columns(pgd.fn.count()))
    print(f"after parent delete (ON DELETE CASCADE): remaining incidents={remaining}")
    # => after parent delete (ON DELETE CASCADE): remaining incidents=0


async def setup(pool: pgd.Pool) -> Dormitory:
    await pool.create_all(*ACT1_TABLES, *SUBTYPE_TABLES)
    lisbon, _, _ = await seed_lisbon_dorm(pool)
    return lisbon


async def run(pool: pgd.Pool, dorm: Dormitory) -> None:
    incident_entry = await insert_single_subtype_1rtt(pool, dorm)
    shuttles = await bulk_insert_subtypes_1rtt(pool, dorm)
    await hydrate_composed_entries_1rtt(pool)
    await verify_db_enforced_exclusivity(pool, incident_entry, shuttles[0])


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        dorm = await setup(pool)
        await run(pool, dorm)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
