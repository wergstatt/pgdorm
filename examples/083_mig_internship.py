# The Internship: grow the Elephant Dormitory schema from its first table, one migration per step.

import asyncio
from collections import Counter

import pgdorm as pg
import pgdorm.migrate as pgm
from schema import DATABASE_URL, INTERNSHIP_STEPS

SCHEMA = "ex_mig_internship"


async def first_table(pool: pg.Pool) -> None:
    # Step 1: one table. Ask for a plan first, read it, then apply it.
    name, tables = INTERNSHIP_STEPS[0]
    plan = await pgm.plan_migration(pool, tables, version="0001_first_table", name=name)
    print(f"plan: {[op.op_kind for op in plan.ops]}")
    # => plan: ['create_table']
    for step in plan.steps:
        print(f"  {(step.sql or step.description).split(' (')[0].split(' ON ')[0]}")
    # =>   CREATE TABLE IF NOT EXISTS "region"
    # =>   CREATE INDEX IF NOT EXISTS "ix_knrqdjrl"
    rec = await pgm.sync_schema(pool, tables, version="0001_first_table", name=name)
    assert rec is not None
    replan = await pgm.plan_migration(pool, tables)
    print(f"applied {rec.version}; re-plan empty: {replan.is_empty}")
    # => applied 0001_first_table; re-plan empty: True


async def grow_step_by_step(pool: pg.Pool) -> None:
    # Steps 2-7: every migration targets *all* tables so far; pgdorm plans only the difference.
    so_far: tuple[type[pg.Table], ...] = INTERNSHIP_STEPS[0][1]
    for n, (name, new_tables) in enumerate(INTERNSHIP_STEPS[1:], start=2):
        so_far = (*so_far, *new_tables)
        version = f"{n:04d}_{name}"
        plan = await pgm.plan_migration(pool, so_far, version=version, name=name)
        kinds = Counter(op.op_kind for op in plan.ops if op.op_kind != "create_extension")
        print(f"step {n} {name}: +{len(new_tables)} tables {dict(sorted(kinds.items()))}")
        # Extensions the schema needs from here on; pgdorm installs any that are missing.
        if needs := pgm.snapshot_from_tables(*so_far, schema=SCHEMA).extensions:
            print(f"  needs extensions: {list(needs)}")
        await pgm.sync_schema(pool, so_far, version=version, name=name)
    # => step 2 lookups: +3 tables {'create_table': 3, 'sync_type_table': 3}
    # => step 3 buildings: +2 tables {'create_table': 2}
    # => step 4 guests: +1 tables {'create_table': 1}
    # => step 5 bookings: +6 tables {'create_table': 6, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist']
    # => step 6 money: +4 tables {'create_table': 4, 'sync_type_table': 2}
    # =>   needs extensions: ['btree_gist']
    # => step 7 operations: +7 tables {'create_table': 7, 'sync_type_table': 1}
    # =>   needs extensions: ['btree_gist']


async def read_the_ledger(pool: pg.Pool) -> None:
    # Every step is recorded in pgdorm's own ledger, so the history is queryable.
    history = await pgm.migration_history(pool)
    print(f"ledger: {len(history)} migrations, {history[0].version} … {history[-1].version}")
    # => ledger: 7 migrations, 0001_first_table … 0007_operations
    everything = tuple(t for _, step in INTERNSHIP_STEPS for t in step)
    report = await pgm.check_drift(pool, tables=everything)
    print(f"in sync: {report.in_sync}")
    # => in sync: True


async def run(pool: pg.Pool) -> None:
    await first_table(pool)
    await grow_step_by_step(pool)
    await read_the_ledger(pool)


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
