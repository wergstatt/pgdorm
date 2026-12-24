"""PostgreSQL 18 vs 19 client-side capability gating invariants."""

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = pytest.mark.integration


@pytest.mark.pg("==18")
async def test_on_conflict_do_select_rejected_before_wire_on_pg18(pg_db: TestDB) -> None:
    assert not pg_db.is_pg19
    await pg_db.create_all(Region)
    stmt = (
        pgd.insert(Region)
        .values(Region(code="EU", name="Europe"))
        .on_conflict_do_select(Region.code)
        .returning(Region)
    )
    with pytest.raises(RuntimeError, match="PostgreSQL 19"):
        await pg_db.one(stmt)


@pytest.mark.pg("==18")
async def test_repack_table_rejected_before_wire_on_pg18(pg_db: TestDB) -> None:
    assert not pg_db.is_pg19
    await pg_db.create_all(Region)
    with pytest.raises(RuntimeError, match="PostgreSQL 19"):
        await pgdm.apply_ddl(
            pg_db,
            pgdm.RepackTable(table=Region, concurrently=True, analyze=True),
            schema="core",
        )
