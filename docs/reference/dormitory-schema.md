# Dormitory Schema (Full Example)

Every chapter, cookbook recipe, benchmark projection, and feature guide in `pgdorm` shares one canonical 4-schema PostgreSQL data model in [`examples/schema/`](../../examples/schema/__init__.py) (`core`, `desk`, `ops`, `security`). Rather than inventing disconnected `users` and `posts` toys per page, this single schema demonstrates how `pgdorm` models lookups, hierarchies, temporal constraints, single-table inheritance, 1:1 composition, multi-tenant composite foreign keys, partitioning, `pg_temp` staging, and `UNLOGGED` caches in pure typed Python.

**4 schemas** (`core`, `desk`, `ops`, `security`) · **33 permanent tables** (8 `TypeTable` lookups + 25 relational tables) + **3 special tables** (`pg_temp`, `UNLOGGED`, `read_only`) · **40 foreign keys** · **35 indexes** · **3 partitioned tables** (`RANGE`, `LIST`, `HASH`) · **2 generated columns** (`VIRTUAL` + `STORED`)

<!-- dorm:erd full -->
<!-- /dorm:erd -->

## Table → PostgreSQL Feature → Chapter / Guide

| Schema & Table | Key PostgreSQL / `pgdorm` Features | Where to See It |
| :--- | :--- | :--- |
| `core.*Type` (8 tables) | `pgd.TypeTable` (`IntEnum`, manual `INTEGER` PK + unique `code`, lock-free `SyncTypeTable`) | [Ch. 4 · Column Types & DDL](../story/04_column_types_and_ddl.md) · [TypeTable vs. ENUM Evolution](../story/field_notes_type_tables_and_enums.md) |
| `core.Region` | Self-referential `pgd.self_fk(...)`, `DEFERRABLE INITIALLY DEFERRED`, recursive CTEs | [Ch. 12 · Mapping the Empire](../story/12_hierarchy_regions_cte.md) · [Renovations Ch. 6](../migrations/06_advanced_pg_evolution.md) |
| `core.Dormitory` | `Annotated` domain aliases (`Code`, `Country`, `Money`), typed `time` / `date` defaults | [Ch. 1 · First Check-In](../story/01_hello_dorm.md) · [Quickstart](../guide/first-shift.md) |
| `desk.Guest` | `pgd.pk()` identity, `pgd.public_id()` UUIDv7, `LowerEmail` `TypeDecorator`, `VIRTUAL` generated `full_name`, GIN `gin_trgm_ops` expression index | [Ch. 1](../story/01_hello_dorm.md) · [Ch. 4](../story/04_column_types_and_ddl.md) · [Ch. 9 · Keyset & EXPLAIN](../story/09_keyset_pagination_plans.md) |
| `desk.Booking` / `BookingGuest` | `Range[date]`, role-named FK (`primary_guest_id`), symmetric `JOIN … USING`, 1-RTT `Select.include(..., through=)` | [Ch. 5 · Group Bookings & Folios](../story/05_joins_and_folios.md) · [Nested Hydration](../story/field_notes_nested_hydration.md) |
| `desk.Charge` | `STORED` generated `amount` (`quantity * unit_price`), `ROLLUP` & `FILTER` analytics | [Ch. 5](../story/05_joins_and_folios.md) · [Ch. 11 · Revenue Digest](../story/11_analytics_revenue_report.md) |
| `desk.RoomAssignment` / `Rate` | Temporal `pgd.TemporalUnique` (`WITHOUT OVERLAPS` exclusion constraint) | [Ch. 6 · No Double Bookings](../story/06_temporal_bookings.md) |
| `desk.RatePlan` / `StayQuote` | Composite tenant-scoped FK with partial `ON DELETE SET NULL (rate_plan_id)` | [Ch. 14 · Multi-Tenancy & RLS](../story/14_multitenancy_rls.md) |
| `desk.Payment` (STI) | `pgd.discriminator(PaymentMethodType)` + `CardPayment`, `BankTransfer` (`secret=True`), `VoucherPayment` | [Ch. 7 · Payments & Chores](../story/07_inheritance_payments_tasks.md) |
| `desk.GuestReview*` | Full-text search (`ts_match`/`ts_rank`), 1:N tag `Select.include()`, `auto_index=False` archive | [Search, LATERAL & DML](../story/field_notes_search_json_and_dml.md) |
| `ops.Room` | `CHECK` constraints, `TEXT[]` array default, partial B-tree index (`WHERE out_of_service IS FALSE`) | [Ch. 4](../story/04_column_types_and_ddl.md) · [Renovations Ch. 2](../migrations/02_online_ddl_and_hazards.md) |
| `ops.Task` (STI) | Single-table inheritance (`CleaningTask`, `MaintenanceTask`) + `FOR UPDATE SKIP LOCKED` queue | [Ch. 7](../story/07_inheritance_payments_tasks.md) · [Ch. 8 · Task Board](../story/08_transactions_locks_queue.md) |
| `ops.FrontDeskNote` | `optimistic_lock=True` + Row-Level Security policies behind PgBouncer | [Ch. 14 · Multi-Tenancy & RLS](../story/14_multitenancy_rls.md) · [Renovations Ch. 6](../migrations/06_advanced_pg_evolution.md) |
| `ops.RoomFixture` / `Bath` / `MudBath` / `TrunkShower` | Composable 1:1 role hierarchy via unique foreign keys (`unique=True`) | [Ch. 7 · Payments & Chores](../story/07_inheritance_payments_tasks.md) |
| `security.DoorEvent` / `SecurityAlert` / `KeycardIssue` | `PartitionBy.range`, `PartitionBy.list`, `PartitionBy.hash`, plus abstract mixin `SecurityDeskLog` | [Ch. 15 · Partitioning Door Events](../story/15_partitioning_door_events.md) |
| `StageGuestFeed` / `RoomAvailability` / `DoorEventDefault` | `temp=OnCommit.DROP` 1-RTT `MERGE` staging, `unlogged=True` cache, `read_only=True` partition stub | [Ch. 13 · Staging & MERGE](../story/13_staging_and_merge_import.md) · [Ch. 15](../story/15_partitioning_door_events.md) |

## Schema conventions

- **Singular `snake_case` table names** (`OrderItem` → `"order_item"`), derived strictly 1-to-1 from the Python class name.
- **Strict `<table_name>_id` primary keys** on every permanent table (including junction tables like `BookingGuest`), enabling automatic `JOIN … USING (...)`.
- **`TypeTable` lookups** (`INTEGER` PK + unique `code`) instead of free-text strings or PostgreSQL `ENUM` migrations.
- **Automatic foreign-key indexes** (`auto_index_fk = True`) with leftmost-prefix deduplication.
- **Zero raw SQL** — constraints, generated columns, partial indexes, temporal keys, row-level security policies, and partitions are all typed Python.

## Copy-pasteable preamble — Domain types, codecs & schema bases

`Annotated` aliases pick exact PostgreSQL types (`NUMERIC(10, 2)`, `VARCHAR(2)`, `VARCHAR(8)`), `LowerEmail` normalizes email addresses on bind and hydration, and four abstract base classes assign every concrete model to its PostgreSQL schema:

<!-- dorm:schema Money, Country, Code, LowerEmail, Email, CoreTable, DeskTable, OpsTable, SecurityTable -->
<!-- /dorm:schema -->

## `core` schema — Lookups, regions & dormitories

`CORE_TABLES` holds the eight controlled-vocabulary `TypeTable` lookups (every one backed by a Python `IntEnum` and seeded lookup rows) plus the `Region` hierarchy and `Dormitory` master table.

<!-- dorm:erd core -->
<!-- /dorm:erd -->

<!-- dorm:schema SpeciesType, RoomCategoryType, LoyaltyTierType, BookingStatusType, BookingChannelType, ChargeKindType, PaymentMethodType, TaskKindType -->
<!-- /dorm:schema -->

<!-- dorm:schema Region, Dormitory -->
<!-- /dorm:schema -->

## `desk` schema — Guests, bookings, billing & reviews

`DESK_TABLES` owns guest profiles, group bookings, temporal room assignments and rates, tenant-scoped rate plans and quotes, single-table inheritance payments (`CardPayment`, `BankTransfer`, `VoucherPayment`), and guest reviews, tags, and append-only archives.

<!-- dorm:erd desk -->
<!-- /dorm:erd -->

<!-- dorm:schema Guest, Booking, BookingGuest, Charge, RoomAssignment, Rate, RatePlan, StayQuote -->
<!-- /dorm:schema -->

<!-- dorm:schema Payment, CardPayment, BankTransfer, VoucherPayment, GuestReview, GuestReviewTag, GuestReviewArchive -->
<!-- /dorm:schema -->

## `ops` schema — Rooms, tasks, notes & fixtures

`OPS_TABLES` models physical rooms, single-table inheritance tasks (`Task` → `CleaningTask`, `MaintenanceTask`), optimistically locked `FrontDeskNote`s, and 1:1 unique-FK composable room fixtures (`RoomFixture` → `Bath` → `MudBath`, `TrunkShower`).

<!-- dorm:erd ops -->
<!-- /dorm:erd -->

<!-- dorm:schema Room, Task, CleaningTask, MaintenanceTask, FrontDeskNote, RoomFixture, Bath, MudBath, TrunkShower -->
<!-- /dorm:schema -->

## `security` schema — Partitioned telemetry, shifts & alerts

`SECURITY_TABLES` collects range-partitioned `DoorEvent` scans, `SecurityShift` windows, the abstract `SecurityDeskLog` mixin, list-partitioned `SecurityAlert`s, and hash-partitioned `KeycardIssue` records.

<!-- dorm:erd security -->
<!-- /dorm:erd -->

<!-- dorm:schema DoorEvent, SecurityShift, SecurityDeskLog, SecurityAlert, KeycardIssue -->
<!-- /dorm:schema -->

## Special tables — Ephemeral staging, unlogged cache & read-only partitions

Three specialized models live outside `ALL_TABLES` because PostgreSQL manages their lifecycle differently:

- **`StageGuestFeed` (`TEMP_TABLES`, `temp=OnCommit.DROP`):** session-local `pg_temp` staging table for 1-RTT `MERGE` ingestion.
- **`RoomAvailability` (`UNLOGGED_TABLES`, `OpsTable, unlogged=True`):** WAL-free ephemeral availability cache for fast front-desk lookups.
- **`DoorEventDefault` (`READ_ONLY_TABLES`, `SecurityTable, read_only=True`):** read-only model targeting `DoorEvent`'s catch-all default partition.

<!-- dorm:schema StageGuestFeed, RoomAvailability, DoorEventDefault -->
<!-- /dorm:schema -->

## Single-source `pgd.Registry` manifest

Compose per-schema registries into a single validated `SCHEMA` manifest that drives `pool.create_all(SCHEMA)`, `pgdm.MigrationApp(SCHEMA)`, `pgd.to_svg_erd(SCHEMA)`, and `make_db_fixtures(SCHEMA)`:

<!-- dorm:schema CORE_REGISTRY, DESK_REGISTRY, OPS_REGISTRY, SECURITY_REGISTRY, SCHEMA -->
<!-- /dorm:schema -->

<!-- dorm:nav -->
---

| Previous | Next |
| :--- | ---: |
| [← API Overview](index.md) | [Models, Columns & Types →](models-and-types.md) |
<!-- /dorm:nav -->
