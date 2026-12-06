"""Live PG 18 verification for Field Note 4 (Legacy Assimilation, DISTINCT ON & PostgresError)."""

from datetime import UTC, datetime, timedelta

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from assimilating_legacy_hostel import BunkStayV1, BunkStayV2
from pgdorm.testing import TestDB


@pytest.mark.pg("==18")
async def test_field_note_legacy_assimilation_invariants(pg_db: TestDB) -> None:
    await pg_db.create_all(BunkStayV1.BunkStay)

    # 1. audit_schema + scaffold_from_db(mode=ASSIMILATE, assimilate_enums=True).
    report = await pgm.audit_schema(pg_db)
    assert len(report.blockers) == 0
    scaf = await pgm.scaffold_from_db(
        pg_db, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True
    )
    assert "class BunkStay(pg.Table, schema='public'):" in scaf.code
    assert "timedelta" in scaf.code

    # 2. Online plan emits CONCURRENTLY + NOT VALID + VALIDATE CONSTRAINT.
    plan = await pgm.plan_migration(pg_db, (BunkStayV2.BunkStay,))
    sqls = [step.sql for step in plan.steps if step.sql]
    assert any("CONCURRENTLY" in s for s in sqls)
    assert any("NOT VALID" in s for s in sqls)
    assert any("VALIDATE CONSTRAINT" in s for s in sqls)
    await pgm.sync_schema(pg_db, (BunkStayV2.BunkStay,), title="fn_harden_tusk")

    # 3. SELECT DISTINCT ON deduplicates latest stay per guest in 1 RTT.
    t1 = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 15, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            BunkStayV2.BunkStay,
            [
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-101",
                    stay_duration=timedelta(days=2),
                    checked_in_at=t1,
                    folio_ref="TUSK-001",
                ),
                BunkStayV2.BunkStay(
                    guest_email="jumbo@savanna.org",
                    bunk_code="T-204",
                    stay_duration=timedelta(days=3),
                    checked_in_at=t2,
                    folio_ref="TUSK-002",
                ),
                BunkStayV2.BunkStay(
                    guest_email="pip@borneo.org",
                    bunk_code="T-102",
                    stay_duration=timedelta(days=1),
                    checked_in_at=t1,
                    folio_ref="TUSK-003",
                ),
            ],
        )
    )
    async with pg_db.trace() as tr:
        latest = await pg_db.all(
            pg.select(BunkStayV2.BunkStay)
            .distinct(BunkStayV2.BunkStay.guest_email)
            .order_by(
                BunkStayV2.BunkStay.guest_email.asc(),
                BunkStayV2.BunkStay.checked_in_at.desc(),
            )
        )
    assert tr.rtts == 1
    assert [(r.guest_email, r.bunk_code) for r in latest] == [
        ("jumbo@savanna.org", "T-204"),
        ("pip@borneo.org", "T-102"),
    ]

    # 4. Structured PostgresError fields on CheckViolationError.
    with pytest.raises(pg.CheckViolationError) as exc_info:
        await pg_db.execute(
            pg.insert(BunkStayV2.BunkStay).values(
                BunkStayV2.BunkStay(
                    guest_email="bram@tundra.org",
                    bunk_code="T-301",
                    stay_duration=timedelta(seconds=0),
                    checked_in_at=t2,
                    folio_ref="TUSK-004",
                )
            )
        )
    assert exc_info.value.sqlstate == "23514"
    assert exc_info.value.table_name == "bunk_stay"
    assert exc_info.value.constraint_name == BunkStayV2.BunkStay.__pg_resolved_checks__[0].name
