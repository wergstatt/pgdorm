"""Live PG 18 verification for Field Note 4 (Legacy Assimilation, DISTINCT ON & PostgresError)."""

from datetime import UTC, datetime, timedelta

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Col
from pgdorm.testing import TestDB


class _TuskV1:
    class FnTuskStay(pg.Table, schema="public"):
        fn_tusk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str] = pg.col()
        room_code: Col[str] = pg.col()
        stay_duration: Col[timedelta] = pg.col()
        checked_in_at: Col[datetime] = pg.col()

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (pg.Index(cls.guest_email, cls.checked_in_at),)


class _TuskV2:
    class FnTuskStay(pg.Table, schema="public"):
        fn_tusk_stay_id: Col[int] = pg.pk(default=pg.identity())
        guest_email: Col[str] = pg.col()
        room_code: Col[str] = pg.col()
        stay_duration: Col[timedelta] = pg.col()
        checked_in_at: Col[datetime] = pg.col()
        folio_ref: Col[str | None] = pg.col(
            default=None, unique=True, nulls=pg.enums.UniqueNulls.DISTINCT
        )

        @classmethod
        def __constraints__(cls) -> tuple[pg.TableConstraint, ...]:
            return (
                pg.Index(cls.guest_email, cls.checked_in_at),
                pg.Check(cls.stay_duration > timedelta(seconds=0)),
            )


@pytest.mark.pg("==18")
async def test_field_note_legacy_assimilation_invariants(pg_db: TestDB) -> None:
    await pg_db.create_all(_TuskV1.FnTuskStay)

    # 1. audit_schema + scaffold_from_db(mode=ASSIMILATE, assimilate_enums=True).
    report = await pgm.audit_schema(pg_db)
    assert len(report.blockers) == 0
    scaf = await pgm.scaffold_from_db(
        pg_db, mode=pgm.enums.ScaffoldMode.ASSIMILATE, assimilate_enums=True
    )
    assert "class FnTuskStay(pg.Table, schema='public'):" in scaf.code
    assert "timedelta" in scaf.code

    # 2. Online plan emits CONCURRENTLY + NOT VALID + VALIDATE CONSTRAINT.
    plan = await pgm.plan_migration(pg_db, (_TuskV2.FnTuskStay,))
    sqls = [step.sql for step in plan.steps if step.sql]
    assert any("CONCURRENTLY" in s for s in sqls)
    assert any("NOT VALID" in s for s in sqls)
    assert any("VALIDATE CONSTRAINT" in s for s in sqls)
    await pgm.sync_schema(pg_db, (_TuskV2.FnTuskStay,), title="fn_harden_tusk")

    # 3. SELECT DISTINCT ON deduplicates latest stay per guest in 1 RTT.
    t1 = datetime(2026, 9, 1, 14, 0, tzinfo=UTC)
    t2 = datetime(2026, 10, 1, 15, 0, tzinfo=UTC)
    await pg_db.execute(
        pg.insert_many(
            _TuskV2.FnTuskStay,
            [
                _TuskV2.FnTuskStay(
                    guest_email="jumbo@savanna.org",
                    room_code="T-101",
                    stay_duration=timedelta(days=2),
                    checked_in_at=t1,
                    folio_ref="TUSK-001",
                ),
                _TuskV2.FnTuskStay(
                    guest_email="jumbo@savanna.org",
                    room_code="T-204",
                    stay_duration=timedelta(days=3),
                    checked_in_at=t2,
                    folio_ref="TUSK-002",
                ),
                _TuskV2.FnTuskStay(
                    guest_email="pip@borneo.org",
                    room_code="T-102",
                    stay_duration=timedelta(days=1),
                    checked_in_at=t1,
                    folio_ref="TUSK-003",
                ),
            ],
        )
    )
    async with pg_db.trace() as tr:
        latest = await pg_db.all(
            pg.select(_TuskV2.FnTuskStay)
            .distinct(_TuskV2.FnTuskStay.guest_email)
            .order_by(
                _TuskV2.FnTuskStay.guest_email.asc(),
                _TuskV2.FnTuskStay.checked_in_at.desc(),
            )
        )
    assert tr.rtts == 1
    assert [(r.guest_email, r.room_code) for r in latest] == [
        ("jumbo@savanna.org", "T-204"),
        ("pip@borneo.org", "T-102"),
    ]

    # 4. Structured PostgresError fields on CheckViolationError.
    with pytest.raises(pg.CheckViolationError) as exc_info:
        await pg_db.execute(
            pg.insert(_TuskV2.FnTuskStay).values(
                _TuskV2.FnTuskStay(
                    guest_email="bram@tundra.org",
                    room_code="T-301",
                    stay_duration=timedelta(seconds=0),
                    checked_in_at=t2,
                    folio_ref="TUSK-004",
                )
            )
        )
    assert exc_info.value.sqlstate == "23514"
    assert exc_info.value.table_name == "fn_tusk_stay"
    assert exc_info.value.constraint_name == _TuskV2.FnTuskStay.__pg_resolved_checks__[0].name
