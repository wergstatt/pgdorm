# The Internship: grow the Elephant Dormitory schema from its first table, one migration per step.

import asyncio
from collections import Counter

import pgdorm as pgd
import pgdorm.migrate as pgdm
from schema import DATABASE_URL, INTERNSHIP_STEPS

SCHEMA = "ex_mig_internship"


async def first_table(pool: pgd.Pool) -> None:
    # Step 1: one table. Ask for a plan first, read it, then apply it.
    title, tables = INTERNSHIP_STEPS[0]
    plan = await pgdm.plan_migration(pool, tables, title=title)
    print(f"plan: {[op.op_kind for op in plan.ops]}")
    # => plan: ['create_schema', 'create_table']
    for step in plan.steps:
        print(f"  {(step.sql or step.description).splitlines()[0].split(' (')[0]}")
    # =>   CREATE SCHEMA IF NOT EXISTS core
    # =>   CREATE TABLE IF NOT EXISTS core.region
    # =>   CREATE INDEX IF NOT EXISTS ix__region__parent_region_id__oplurk
    rec = await pgdm.sync_schema(pool, tables, title=title)
    assert rec is not None
    replan = await pgdm.plan_migration(pool, tables)
    print(f"applied {rec.slug}; re-plan empty: {replan.is_empty}")
    # => applied <UTC_VER>_first_table; re-plan empty: True


async def grow_step_by_step(pool: pgd.Pool) -> None:
    # Steps 2-7: every migration targets *all* tables so far; pgdorm plans only the difference.
    so_far: tuple[pgd.AnyTable, ...] = INTERNSHIP_STEPS[0][1]
    for n, (title, new_tables) in enumerate(INTERNSHIP_STEPS[1:], start=2):
        so_far = (*so_far, *new_tables)
        rec = await pgdm.sync_schema(
            pool, so_far, title=title, policy=pgdm.MigrationPolicy(allow_drift=True)
        )
        assert rec is not None
        steps = await pgdm.migration_steps(pool, migration_record_id=rec.migration_record_id)
        kinds = Counter(
            s.op_kind for s in steps if s.op_kind not in {"create_extension", "create_index"}
        )
        print(f"step {n} {title} (+{len(new_tables)}): {dict(sorted(kinds.items()))}")
        # Extensions the schema needs from here on; pgdorm installs any that are missing.
        if needs := pgdm.snapshot_from_tables(*so_far, schema=SCHEMA).extensions:
            print(f"  needs extensions: {list(needs)}")
    # => step 2 lookups (+3): {'create_table': 3, 'sync_type_table': 3}
    # => step 3 buildings (+2): {'create_schema': 1, 'create_table': 5}
    # => step 4 guests (+1): {'create_schema': 1, 'create_table': 5, 'set_comment': 2}
    # =>   needs extensions: ['pg_trgm']
    # => step 5 bookings (+8): {'create_table': 20, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']
    # => step 6 money (+4): {'create_table': 8, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']
    # => step 7 operations (+14): {'create_schema': 1, 'create_table': 25, 'sync_type_table': 1}
    # =>   needs extensions: ['btree_gist', 'pg_trgm']


async def read_the_ledger(pool: pgd.Pool) -> None:
    # Every step is recorded in pgdorm's own ledger, so the history is queryable.
    history = await pgdm.migration_history(pool)
    print(f"ledger: {len(history)} migrations, {history[0].slug} … {history[-1].slug}")
    # => ledger: 7 migrations, <UTC_VER>_first_table … <UTC_VER>_operations
    everything = tuple(t for _, step in INTERNSHIP_STEPS for t in step)
    report = await pgdm.check_drift(pool, tables=everything)
    print(f"in sync: {report.in_sync}")
    # => in sync: True


async def run(pool: pgd.Pool) -> None:
    await first_table(pool)
    await grow_step_by_step(pool)
    await read_the_ledger(pool)


async def main() -> None:
    pool = await pgd.Pool.connect(DATABASE_URL, search_path=SCHEMA)
    try:
        await pool.drop_schema(SCHEMA, cascade=True)
        await pool.create_schema(SCHEMA)
        await pgdm.ensure_pgdorm_schema(pool)
        await run(pool)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
