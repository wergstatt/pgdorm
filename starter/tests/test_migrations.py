"""Verify versioned migrations upgrade cleanly and leave zero drift."""

import pgdorm as pgd
from dorm.db import APP


async def test_migrations_upgrade_cleanly(db: pgd.Pool) -> None:
    await APP.upgrade(db)
    drift = await APP.check_drift(db)
    assert drift.in_sync
