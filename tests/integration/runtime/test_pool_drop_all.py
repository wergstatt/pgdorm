import pytest

from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategoryType


@pytest.mark.integration
async def test_pool_drop_all_reverses_create_all(pg_db: TestDB) -> None:
    tables = (Region, RoomCategoryType, Dormitory, Room)
    await pg_db.create_all(*tables)

    # Reverse-order drop succeeds cleanly without CASCADE despite FKs (Room -> Dormitory -> Region).
    dropped = await pg_db.drop_all(*tables)
    assert len(dropped) == 4
    assert dropped[0].startswith("DROP TABLE IF EXISTS ")
    assert '"room"' in dropped[0]
    assert '"region"' in dropped[-1]

    # Idempotent re-drop and cascade=True both succeed cleanly.
    dropped_again = await pg_db.drop_all(*tables, cascade=True)
    assert all("CASCADE" in sql for sql in dropped_again)

    # Tables can be cleanly recreated afterwards.
    await pg_db.create_all(*tables)
