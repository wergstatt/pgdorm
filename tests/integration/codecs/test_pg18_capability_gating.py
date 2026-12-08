"""PostgreSQL 18 vs 19 client-side capability gating invariants."""

import pytest

import pgdorm.migrate as pgm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = pytest.mark.integration


@pytest.mark.pg("==18")
@pytest.mark.xfail(
    strict=True,
    reason=(
        "RepackTable bypasses client-side PG 19 capability gating on PG 18, sending "
        "'REPACK' over the wire and failing with raw PostgresError [42601]"
    ),
)
async def test_repack_table_rejected_before_wire_on_pg18(pg_db: TestDB) -> None:
    assert not pg_db.is_pg19
    await pg_db.create_all(Region)
    mig = pgm.Migration(
        version="20260101_000001",
        title="repack_region",
        ops=(
            pgm.RepackTable(
                table="region",
                schema="core",
                concurrently=False,
                analyze=False,
            ),
        ),
    )

    with pytest.raises(RuntimeError, match="PostgreSQL 19"):
        await pgm.upgrade_schema(pg_db, [mig], schema="core")
