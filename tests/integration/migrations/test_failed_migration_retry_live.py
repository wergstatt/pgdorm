"""Live PostgreSQL tests for retrying failed migrations after editing the migration file."""

import logging

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


async def _seed_duplicate_region_names(pg_db: TestDB) -> None:
    await pg_db.drop_schema("core", cascade=True)
    await pgdm.sync_schema(pg_db, (Region,), schema="core", title="init_retry_base")
    await pg_db.execute(
        pgd.insert_many(
            Region,
            [
                Region(code="R1", name="Duplicate"),
                Region(code="R2", name="Duplicate"),
            ],
        )
    )


def _failing_mig(version: str) -> pgdm.Migration:
    return pgdm.Migration(
        version=version,
        title="add_note_and_unique_name",
        ops=(
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="note", pg_type="text", nullable=True),
            ),
            pgdm.CreateIndex(
                table="core.region",
                index=pgdm.IndexSnapshot(name="ix_region_note", columns=("note",)),
            ),
            pgdm.CreateIndex(
                table="core.region",
                index=pgdm.IndexSnapshot(name="ux_region_name", columns=("name",), unique=True),
            ),
        ),
    )


async def test_retry_after_fixing_data_and_applied_checksum_enforcement(pg_db: TestDB) -> None:
    """Fixing conflicting data resumes the same migration; modifying an APPLIED file still fails."""
    await _seed_duplicate_region_names(pg_db)
    ver = pgdm.new_migration_version()
    mig = _failing_mig(ver)

    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, (mig,), schema="core")

    await pg_db.execute(pgd.update(Region).set(name="UniqueTwo").where(Region.code == "R2"))
    applied = await pgdm.upgrade_schema(pg_db, (mig,), schema="core")
    assert [r.version for r in applied] == [ver]
    events = await pgdm.migration_events(pg_db, migration_record_id=applied[0].migration_record_id)
    assert any(e.migration_event_type_id is pgdm.MigrationEventType.STEP_SKIP for e in events)
    assert events[-1].detail is None

    # Checksum of an APPLIED migration is still strictly enforced.
    tampered = pgdm.Migration(
        version=ver,
        title="add_note_and_unique_name",
        ops=(pgdm.AnalyzeTable(table="core.region"),),
    )
    with pytest.raises(pgdm.ChecksumMismatchError):
        await pgdm.upgrade_schema(pg_db, (tampered,), schema="core")


async def test_retry_after_removing_failing_step(pg_db: TestDB) -> None:
    """Removing the failing step skips completed steps and completes; invalid index shows drift."""
    await _seed_duplicate_region_names(pg_db)
    ver = pgdm.new_migration_version()
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, (_failing_mig(ver),), schema="core")

    corrected = pgdm.Migration(
        version=ver,
        title="add_note_and_unique_name",
        ops=_failing_mig(ver).ops[:2],
    )
    applied = await pgdm.upgrade_schema(pg_db, (corrected,), schema="core")
    assert [r.version for r in applied] == [ver]

    snap = await pgdm.introspect_schema(pg_db, "core")
    assert "note" in snap.tables["region"].column_map()
    assert any(ix.name == "ix_region_note" and ix.valid for ix in snap.tables["region"].indexes)
    # The failed CONCURRENTLY unique index remains invalid until dropped and is flagged by drift.
    assert any(name == "ux_region_name" for _, name in snap.invalid_indexes)


async def test_retry_after_replacing_and_adding_steps(pg_db: TestDB) -> None:
    """Replacing the failing step and adding a new step skips prior completed steps."""
    await _seed_duplicate_region_names(pg_db)
    ver = pgdm.new_migration_version()
    with pytest.raises(pgd.errors.UniqueViolationError):
        await pgdm.upgrade_schema(pg_db, (_failing_mig(ver),), schema="core")

    corrected = pgdm.Migration(
        version=ver,
        title="add_note_and_unique_name",
        ops=(
            *_failing_mig(ver).ops[:2],
            pgdm.CreateIndex(
                table="core.region",
                index=pgdm.IndexSnapshot(name="ix_region_name_nonuniq", columns=("name",)),
            ),
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="tag", pg_type="text", nullable=True),
            ),
        ),
    )
    applied = await pgdm.upgrade_schema(pg_db, (corrected,), schema="core")
    assert [r.version for r in applied] == [ver]

    snap = await pgdm.introspect_schema(pg_db, "core")
    cols = snap.tables["region"].column_map()
    assert {"note", "tag"} <= set(cols)
    assert any(
        ix.name == "ix_region_name_nonuniq" and ix.valid for ix in snap.tables["region"].indexes
    )


async def test_retry_edited_python_step_and_report_orphaned_completed_steps(
    pg_db: TestDB,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Editing a failed Python step and removing an already-completed step reports orphaned work."""
    await pg_db.drop_schema("core", cascade=True)
    await pgdm.sync_schema(pg_db, (Region,), schema="core", title="init_py_retry")

    calls: list[str] = []

    async def _bad_step(_tx: pgd.Transaction) -> None:
        calls.append("bad")
        raise RuntimeError("boom in python step")

    async def _fixed_step(_tx: pgd.Transaction) -> None:
        calls.append("fixed")

    ver = pgdm.new_migration_version()
    first = pgdm.Migration(
        version=ver,
        title="add_col_then_python",
        ops=(
            pgdm.AddColumn(
                table="core.region",
                column=pgdm.ColumnSnapshot(name="legacy_col", pg_type="text", nullable=True),
            ),
            pgdm.RunPython(name="transform", fn=_bad_step),
        ),
    )
    with pytest.raises(RuntimeError, match="boom in python step"):
        await pgdm.upgrade_schema(pg_db, (first,), schema="core")
    assert calls == ["bad"]

    # Remove the already-completed AddColumn and fix the RunPython step.
    edited = pgdm.Migration(
        version=ver,
        title="add_col_then_python",
        ops=(pgdm.RunPython(name="transform", fn=_fixed_step),),
    )
    with caplog.at_level(logging.WARNING, logger="pgdorm.migrate._exec._runner"):
        applied = await pgdm.upgrade_schema(pg_db, (edited,), schema="core")
    assert [r.version for r in applied] == [ver]
    assert calls == ["bad", "fixed"]

    events = await pgdm.migration_events(pg_db, migration_record_id=applied[0].migration_record_id)
    complete_ev = events[-1]
    assert complete_ev.migration_event_type_id is pgdm.MigrationEventType.COMPLETE
    assert complete_ev.detail is not None
    assert "add_column" in complete_ev.detail
    assert "legacy_col" in complete_ev.detail
    assert any("add_column" in rec.message for rec in caplog.records)
