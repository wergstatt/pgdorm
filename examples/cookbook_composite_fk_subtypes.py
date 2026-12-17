# Cookbook: Composite-FK 1:1 subtype composition vs. STI with 1-RTT pipelines and MERGE CTEs.

import asyncio
from dataclasses import dataclass

import pgdorm as pg
from _seed import seed_lisbon_dorm
from schema import ACT1_TABLES, DATABASE_URL, Dormitory

SCHEMA = "ex_cookbook_composite_fk_subtypes"


class ConciergeEntryType(pg.TypeTable, schema="desk"):
    INCIDENT = 1
    SHUTTLE = 2


class ConciergeEntry(pg.Table, schema="desk"):
    concierge_entry_id: pg.Col[int] = pg.pk()
    dormitory_id: pg.Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    concierge_entry_type_id: pg.Col[ConciergeEntryType] = pg.col()
    summary: pg.Col[str] = pg.col()

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        # Composite UNIQUE target enables database-enforced subtype exclusivity on extension FKs.
        return (pg.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),)


class IncidentDetail(pg.Table, schema="desk"):
    incident_detail_id: pg.Col[int] = pg.pk()
    concierge_entry_id: pg.Col[int] = pg.col()
    concierge_entry_type_id: pg.Col[ConciergeEntryType] = pg.generated(
        mode=pg.enums.GeneratedMode.STORED
    )
    severity: pg.Col[int] = pg.col()
    notes: pg.Col[str] = pg.col()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.concierge_entry_type_id, pg.lit(ConciergeEntryType.INCIDENT)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),
            pg.ForeignKey(
                (cls.concierge_entry_id, cls.concierge_entry_type_id),
                (ConciergeEntry.concierge_entry_id, ConciergeEntry.concierge_entry_type_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


class ShuttleDetail(pg.Table, schema="desk"):
    shuttle_detail_id: pg.Col[int] = pg.pk()
    concierge_entry_id: pg.Col[int] = pg.col()
    concierge_entry_type_id: pg.Col[ConciergeEntryType] = pg.generated(
        mode=pg.enums.GeneratedMode.STORED
    )
    vehicle_code: pg.Col[str] = pg.col()
    pickup_gate: pg.Col[str] = pg.col()

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.concierge_entry_type_id, pg.lit(ConciergeEntryType.SHUTTLE)),)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (
            pg.Unique(cls.concierge_entry_id, cls.concierge_entry_type_id),
            pg.ForeignKey(
                (cls.concierge_entry_id, cls.concierge_entry_type_id),
                (ConciergeEntry.concierge_entry_id, ConciergeEntry.concierge_entry_type_id),
                on_delete=pg.enums.OnDelete.CASCADE,
            ),
        )


SUBTYPE_TABLES: tuple[pg.AnyTable, ...] = (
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


async def insert_single_subtype_1rtt(pool: pg.Pool, dorm: Dormitory) -> ConciergeEntry:
    # Insert a parent entry and its 1:1 IncidentDetail in 1 RTT using tx.pipeline + currval.
    async with pool.trace() as tr, pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        h_entry = pipe.add(
            pg.insert(ConciergeEntry)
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
            pg.insert(IncidentDetail)
            .values(
                concierge_entry_id=pg.currval(ConciergeEntry.concierge_entry_id),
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


async def bulk_insert_subtypes_1rtt(pool: pg.Pool, dorm: Dormitory) -> list[ShuttleDetail]:
    # Bulk-insert N parent entries + N ShuttleDetail rows in 1 RTT via MERGE ... ON FALSE CTE.
    batch = [
        ("Airport pickup — Jumbo", "TRUNK-01", "Gate A"),
        ("Station transfer — Pip", "TRUNK-02", "Gate C"),
        ("Harbor tour — Barnaby", "TRUNK-03", "Pier 4"),
    ]
    u = pg.unnest(
        dormitory_id=[dorm.dormitory_id] * len(batch),
        concierge_entry_type_id=[int(ConciergeEntryType.SHUTTLE)] * len(batch),
        summary=[r[0] for r in batch],
        vehicle_code=[r[1] for r in batch],
        pickup_gate=[r[2] for r in batch],
    )
    inp = pg.cte("input", pg.select(u))
    ins_parent = pg.cte(
        "ins_parent",
        pg.merge(ConciergeEntry)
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
    bulk_stmt = pg.with_(
        inp,
        ins_parent,
        query=pg.insert(ShuttleDetail)
        .from_select(
            pg.select(ins_parent).columns(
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


async def hydrate_composed_entries_1rtt(pool: pg.Pool) -> None:
    # Hydrate ConciergeEntry plus optional IncidentDetail and ShuttleDetail slices in 1 RTT.
    q = (
        pg.select(ConciergeEntry)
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
    pool: pg.Pool, incident_entry: ConciergeEntry, shuttle: ShuttleDetail
) -> None:
    # Prove PostgreSQL rejects wrong subtypes, parent type mutations, duplicates, and cascades.
    try:
        await pool.execute(
            pg.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=shuttle.concierge_entry_id,
                    severity=5,
                    notes="Wrong subtype table",
                )
            )
        )
    except pg.ForeignKeyViolationError:
        print("wrong subtype blocked by composite FK: ForeignKeyViolationError")
        # => wrong subtype blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pg.update(ConciergeEntry)
            .set(concierge_entry_type_id=ConciergeEntryType.SHUTTLE)
            .where(ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id)
        )
    except pg.ForeignKeyViolationError:
        print("parent type mutation blocked by composite FK: ForeignKeyViolationError")
        # => parent type mutation blocked by composite FK: ForeignKeyViolationError

    try:
        await pool.execute(
            pg.insert(IncidentDetail).values(
                IncidentDetail(
                    concierge_entry_id=incident_entry.concierge_entry_id,
                    severity=1,
                    notes="Duplicate 1:1 child",
                )
            )
        )
    except pg.UniqueViolationError:
        print("duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError")
        # => duplicate 1:1 extension blocked by composite UNIQUE: UniqueViolationError

    await pool.execute(
        pg.delete(ConciergeEntry).where(
            ConciergeEntry.concierge_entry_id == incident_entry.concierge_entry_id
        )
    )
    remaining = await pool.scalar(pg.select(IncidentDetail).columns(pg.count()))
    print(f"after parent delete (ON DELETE CASCADE): remaining incidents={remaining}")
    # => after parent delete (ON DELETE CASCADE): remaining incidents=0


async def setup(pool: pg.Pool) -> Dormitory:
    await pool.create_all(*ACT1_TABLES, *SUBTYPE_TABLES)
    lisbon, _, _ = await seed_lisbon_dorm(pool)
    return lisbon


async def run(pool: pg.Pool, dorm: Dormitory) -> None:
    incident_entry = await insert_single_subtype_1rtt(pool, dorm)
    shuttles = await bulk_insert_subtypes_1rtt(pool, dorm)
    await hydrate_composed_entries_1rtt(pool)
    await verify_db_enforced_exclusivity(pool, incident_entry, shuttles[0])


async def main() -> None:
    pool = await pg.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        dorm = await setup(pool)
        await run(pool, dorm)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
