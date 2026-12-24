from typing import Any

import pytest

import pgdorm as pgd
from pgdorm.testing import TestDB
from tests.test_support.dorm import SecurityShift


async def test_on_conflict_do_select_or_pg18_capability_guard(
    pg_db: TestDB, pg_snapshot: Any
) -> None:
    await pg_db.create_all(SecurityShift)

    stmt = (
        pgd.insert(SecurityShift)
        .values(SecurityShift(shift_code="NIGHT-1"))
        .on_conflict_do_select(SecurityShift.shift_code, for_lock=pgd.enums.RowLockMode.UPDATE)
        .returning(SecurityShift)
        .tag("pg19.get_or_create_shift")
    )

    if not pg_db.is_pg19:
        # On PG 18, pgdorm fails fast before touching the network with a clear capability error!
        with pytest.raises(RuntimeError, match="requires PostgreSQL 19"):
            await pg_db.one(stmt)
        # Meanwhile `ON CONFLICT DO NOTHING` works cleanly on PG 18+:
        first = await pg_db.one(
            pgd.insert(SecurityShift)
            .values(SecurityShift(shift_code="NIGHT-1"))
            .on_conflict_do_nothing(SecurityShift.shift_code)
            .returning(SecurityShift)
        )
        dup = await pg_db.one_or_none(
            pgd.insert(SecurityShift)
            .values(SecurityShift(shift_code="NIGHT-1"))
            .on_conflict_do_nothing(SecurityShift.shift_code)
            .returning(SecurityShift)
        )
        assert first == pg_snapshot(name="shift_get_or_create")
        assert dup is None
        return

    # On PostgreSQL 19+: atomic get-or-create in 1 RTT with ZERO dead tuples!
    created = await pg_db.one(stmt)
    existing = await pg_db.one(stmt)
    assert created == existing
    assert created == pg_snapshot(name="shift_get_or_create")
