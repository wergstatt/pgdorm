# Act II — Full House

<!-- dorm:comic scene=closet -->
> *Week 2. Word got out. Every room in Lisbon is booked, half the guests brought relatives, and two elephants claim they reserved the penthouse for Friday.*
>
> **👩‍💻 Maya (worried):** Last week we had one guest and a brass suitcase. Tonight we have group bookings, three payment methods, and a housekeeping riot.
>
> **🦀 Ferris (happy):** Good news: PostgreSQL was built for full houses. Let's make the schema carry the weight.

**Week 2, Monday to Sunday.** Act I put guests and rooms on disk. Act II connects them: group bookings and line-item folios, PostgreSQL temporal keys that make double bookings impossible, polymorphic payments and maintenance tasks backed by real foreign keys, and a transactional work queue with zero external brokers.

## This week's shifts

<!-- dorm:chapters 2 -->
| Ch. | Renovation | What you'll get | Superpowers |
| :---: | :--- | :--- | :--- |
| 0 | [The Internship](../../migrations/00_internship.md) | Build the Dormitory schema from its first table, one reviewed migration per step, with a diagram of where you are after each one. | `plan_migration()` `sync_schema()` `migration_history()` |
| 1 | [Opening the Blueprints](../../migrations/01_blueprints_and_sync.md) | Query pg_catalog with typed models, baseline an existing schema, sync declaratively, and catch out-of-band drift. | `baseline_schema()` `plan_migration()` `sync_schema()` |
| 2 | [Knocking Down Walls Safely](../../migrations/02_online_ddl_and_hazards.md) | Expand DDL into CONCURRENTLY and NOT VALID steps, block table rewrites and drops, and guard dependent views. | `LockMode` `HazardLevel` `UnsafeMigrationError` |
| 3 | [Signed Work Orders](../../migrations/03_versioned_migrations.md) | Ship code-reviewed Python migrations with explicit renames, MD5 UUID checksums, and history-divergence guards. | `Migration` `MigrationApp` `upgrade_schema()` |
| 4 | [Moving Elephants Mid-Renovation](../../migrations/04_backfills_expand_contract.md) | Split columns zero-downtime via Expand -> RunPython Backfill -> Enforce -> Contract and replay ops in memory. | `RunPython` `add_column() / set_not_null()` `Expand-Contract` |
| 5 | [Hard Hats, Locks & Power Cuts](../../migrations/05_locks_pgbouncer_recovery.md) | Survive lock queues, PgBouncer transaction pooling, and interrupted CONCURRENTLY indexes with self-healing recovery. | `lock_timeout / lock_retries` `MigrationLockError` `PgBouncer leases` |
| 6 | [Wings, Policies & Living Lookups](../../migrations/06_advanced_pg_evolution.md) | Evolve TypeTables lock-free, manage RLS policies and deferrable FK graphs, and introspect partitioned tables. | `SyncTypeTable` `DEFERRABLE FKs` `enable_rls() / create_policy()` |
| 7 | [The Foreman's Toolkit](../../migrations/07_cli_and_ci_gates.md) | Drive migrations from the pgdorm CLI in CI/CD with --json plans, exit-code-2 drift alarms, and static ReadPool checks. | `pgdorm doctor` `plan / render / sync` `pgdorm drift (exit 2)` |
| 8 | [Buying the Building Next Door](../../migrations/08_adopting_legacy_schemas.md) | Audit legacy schemas, plan a full assimilation with an AdoptionMap, and migrate in place with zero data loss. | `audit_schema()` `scaffold_from_db()` `AdoptionMap` |
| 19 | [Renovating While Open](../19_online_migrations.md) | Schema changes planned into lock-friendly steps, applied while the lobby stays open. | `plan_migration()` `sync_schema()` `check_drift()` |
<!-- /dorm:chapters -->

## The Act II schema

Six core tables join the building from [`examples/schema/__init__.py`](../../../examples/schema/__init__.py): `Booking` and `BookingGuest` for group stays, `Charge` for line-item bills, `RoomAssignment` and `Rate` with temporal constraints, `Payment` (single-table inheritance), and `Task` (class-table inheritance).

<!-- dorm:schema Booking, BookingGuest, Charge, RoomAssignment -->
```python title="examples/schema/ · Booking, BookingGuest, Charge, RoomAssignment"
class Booking(FrontDeskTable):
    booking_id: Col[int] = pg.pk(default=pg.identity())
    dormitory_id: Col[int] = pg.fk(Dormitory, on_delete=pg.enums.OnDelete.CASCADE)
    primary_guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)
    booking_status_type_id: Col[BookingStatus] = pg.col(default=BookingStatus.CONFIRMED)
    booking_channel_type_id: Col[BookingChannel] = pg.col(default=BookingChannel.DIRECT)
    stay: Col[Range[date]]
    reference_code: Col[str] = pg.col(unique=True)
    created_at: Col[datetime] = pg.created_at()
    updated_at: Col[datetime] = pg.updated_at()

    @classmethod
    def __triggers__(cls) -> tuple[pg.Trigger, ...]:
        return (
            pg.triggers.immutable_columns(cls.reference_code, cls.created_at),
            pg.triggers.stamp(
                cls.updated_at,
                on=(pg.enums.TriggerEvent.INSERT, pg.enums.TriggerEvent.UPDATE),
            ),
        )


class BookingGuest(FrontDeskTable):
    booking_guest_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    guest_id: Col[int] = pg.fk(Guest, on_delete=pg.enums.OnDelete.RESTRICT)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.Unique(cls.booking_id, cls.guest_id),)


class Charge(FrontDeskTable):
    charge_id: Col[int] = pg.pk(default=pg.identity())
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)
    charge_kind_type_id: Col[ChargeKind]
    description: Col[str]
    quantity: Col[pg.Int2] = pg.col(default=1)
    unit_price: Col[Money]
    amount: Col[Money] = pg.generated(mode=pg.enums.GeneratedMode.STORED)

    @classmethod
    def __generated__(cls) -> tuple[pg.Generated, ...]:
        return (pg.Generated(cls.amount, cls.quantity * cls.unit_price),)


class RoomAssignment(FrontDeskTable):
    room_id: Col[int] = pg.fk(Room, on_delete=pg.enums.OnDelete.CASCADE)
    stay: Col[Range[date]]
    booking_id: Col[int] = pg.fk(Booking, on_delete=pg.enums.OnDelete.CASCADE)

    @classmethod
    def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
        return (pg.TemporalPrimaryKey(cls.room_id, cls.stay),)
```
<!-- /dorm:schema -->

Here is the full Act II data model rendered directly from those classes:

<!-- dorm:erd act2 -->
[![Entity-relationship diagram of Act 2, generated by pg.to_svg_erd()](../../assets/erd/schema_act2.svg)](../../assets/erd/schema_act2.svg)
<!-- /dorm:erd -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← Chapter 21 · Views, Functions & Triggers](../21_programmable_postgres.md) | [Chapter 5 · Group Bookings & Folios →](../05_joins_and_folios.md) |
<!-- /dorm:nav -->
