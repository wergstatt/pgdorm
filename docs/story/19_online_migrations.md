# Act V · Chapter 19 — Zero-Downtime Online Migrations

Peak season in Lisbon: hundreds of elephants are checking in and out every hour, and management wants two new columns on `dorm_badge` — a unique `rfid_tag` and a validated `tusk_span_cm` with a `CHECK` constraint — **without taking an `ACCESS EXCLUSIVE` table lock that stalls the lobby**.

## Online-Safe Schema Evolution (`plan_migration` & `sync_schema`)

`pgdorm`'s migration engine introspects live PostgreSQL 18 catalogs in **2 pipelined RTTs**, diffs them against your Python models, classifies lock hazards (`HazardLevel`), and automatically expands risky operations into lock-free PostgreSQL 18 steps:

- Unique constraints expand to **`CREATE UNIQUE INDEX CONCURRENTLY`** (non-transactional) followed by **`ADD CONSTRAINT ... UNIQUE USING INDEX`**.
- `CHECK` constraints expand to **`ADD CONSTRAINT ... NOT VALID`** followed by **`VALIDATE CONSTRAINT`** (which takes only a `SHARE UPDATE EXCLUSIVE` lock while reading existing rows!).
- Every step is audited in `pgdorm`'s own self-hosted `_pgdorm` ledger schema.

{{code: online_migrations#DormBadgeV1}}

{{code: online_migrations#DormBadgeV2}}

{{code: online_migrations#evolve_schema_online}}

!!! note "Deep Dive"
    See `tests/migrations/README.md` for CLI workflows (`pgdorm migrate ...`), rename detection, checksum verification, and hazard-gating specs.
