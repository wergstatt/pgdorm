from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import IntEnum
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pgd
import pgdorm.migrate as pgdm
from pgdorm import Check, Col, Index, Table, TypeTable
from pgdorm.testing import TestDB
from tests.test_support.dorm import Region

pytestmark = [pytest.mark.integration, pytest.mark.pg(">=18")]


class StatusCodeV1(IntEnum):
    DRAFT = 1
    ACTIVE = 2


class StatusCodeV2(IntEnum):
    DRAFT = 1
    ACTIVE = 2
    ARCHIVED = 3


@dataclass(frozen=True, kw_only=True, slots=True)
class _SeedExpected:
    status_id: int
    external_id: UUID
    amount: Decimal
    qty: int
    label: str
    note: str | None
    created_at: datetime


async def _init_and_seed_v1(pg_db: TestDB) -> tuple[pgdm.Migration, list[_SeedExpected]]:
    class EntryStatusType(TypeTable, schema="public"):
        DRAFT = 1
        ACTIVE = 2

    class LedgerEntry(Table, schema="public"):
        ledger_entry_id: Col[int] = pgd.pk()
        entry_status_type_id: Col[EntryStatusType]
        external_id: Col[UUID]
        amount: Col[Annotated[Decimal, pgd.types.Numeric(precision=18, scale=4)]]
        qty: Col[pgd.types.Int4]
        label: Col[Annotated[str, pgd.types.MaxLen(length=64)]]
        note: Col[str | None] = pgd.col(default=None)
        created_at: Col[datetime]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                Check(cls.qty >= 0),
                Index(cls.note, where=cls.note.is_not_null()),
            )

    p0001 = await pgdm.plan_migration(pg_db, (EntryStatusType, LedgerEntry), title="init_ledger")
    m0001 = pgdm.Migration(version=p0001.version, title=p0001.title, ops=p0001.ops)
    applied1 = await pgdm.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1

    seed_rows = [
        LedgerEntry(
            entry_status_type_id=EntryStatusType.DRAFT,
            external_id=UUID("00000000-0000-4000-8000-000000000001"),
            amount=Decimal("999999999999.9999"),
            qty=0,
            label="max-decimal-boundary",
            note=None,
            created_at=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
        ),
        LedgerEntry(
            entry_status_type_id=EntryStatusType.ACTIVE,
            external_id=UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"),
            amount=Decimal("-0.0001"),
            qty=42,
            label="unicode-🐘-café-日本語",
            note="non-null-note-é",
            created_at=datetime(2026, 6, 15, 12, 30, 45, tzinfo=UTC),
        ),
        LedgerEntry(
            entry_status_type_id=EntryStatusType.ACTIVE,
            external_id=UUID("12345678-1234-4567-89ab-123456789abc"),
            amount=Decimal("0.0000"),
            qty=2_147_483_647,
            label="",
            note="",
            created_at=datetime(2026, 12, 31, 23, 59, 59, tzinfo=UTC),
        ),
    ]
    await pg_db.insert_many(seed_rows)
    expected = [
        _SeedExpected(
            status_id=r.entry_status_type_id.value,
            external_id=r.external_id,
            amount=r.amount,
            qty=r.qty,
            label=r.label,
            note=r.note,
            created_at=r.created_at,
        )
        for r in seed_rows
    ]
    return m0001, expected


async def test_multi_step_migration_preserves_boundary_data_and_reaches_zero_drift(
    pg_db: TestDB,
) -> None:
    assert pg_db.schema is not None
    m0001, expected_rows = await _init_and_seed_v1(pg_db)

    v2 = pgdm.new_migration_version()
    m0002 = pgdm.Migration(
        version=v2,
        title="rename_note_to_memo",
        ops=(pgdm.RenameColumn(table="ledger_entry", old_name="note", new_name="memo"),),
    )
    applied2 = await pgdm.upgrade_schema(
        pg_db, [m0001, m0002], policy=pgdm.MigrationPolicy(allow_breaking=True)
    )
    assert [m.version for m in applied2] == [v2]

    class EntryStatusType(TypeTable, schema="public"):
        DRAFT = 1
        ACTIVE = 2
        ARCHIVED = 3

    class LedgerEntry(Table, schema="public"):
        ledger_entry_id: Col[int] = pgd.pk()
        entry_status_type_id: Col[EntryStatusType]
        external_id: Col[UUID]
        amount: Col[Annotated[Decimal, pgd.types.Numeric(precision=18, scale=4)]]
        qty: Col[int]
        label: Col[str]
        memo: Col[str | None] = pgd.col(default=None)
        created_at: Col[datetime]
        reviewer: Col[str | None] = pgd.col(default=None)
        priority: Col[int] = pgd.col(default=1)

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (
                Check(cls.qty >= 0),
                Index(cls.memo, where=cls.memo.is_not_null()),
            )

    class LedgerTag(Table, schema="public"):
        ledger_tag_id: Col[int] = pgd.pk()
        ledger_entry_id: Col[int] = pgd.fk(
            LedgerEntry.ledger_entry_id, on_delete=pgd.enums.OnDelete.NO_ACTION
        )
        tag_key: Col[str]
        tag_val: Col[str]

        @classmethod
        def __constraints__(cls) -> tuple[pgd.TableConstraint, ...]:
            return (Index(cls.ledger_entry_id, cls.tag_key, unique=True),)

    v2_tables = (EntryStatusType, LedgerEntry, LedgerTag)
    p0003 = await pgdm.plan_migration(pg_db, v2_tables, title="evolve_ledger")
    m0003 = pgdm.Migration(version=p0003.version, title=p0003.title, ops=p0003.ops)
    applied3 = await pgdm.upgrade_schema(
        pg_db,
        [m0001, m0002, m0003],
        policy=pgdm.MigrationPolicy(allow_breaking=True, allow_destructive=True),
    )
    assert [m.version for m in applied3] == [p0003.version]

    persisted = await pg_db.all(pgd.select(LedgerEntry).order_by(LedgerEntry.ledger_entry_id.asc()))
    assert len(persisted) == len(expected_rows)
    for orig, evolved in zip(expected_rows, persisted, strict=True):
        assert evolved.entry_status_type_id.value == orig.status_id
        assert evolved.external_id == orig.external_id
        assert evolved.amount == orig.amount
        assert evolved.qty == orig.qty
        assert evolved.label == orig.label
        assert evolved.memo == orig.note
        assert evolved.created_at == orig.created_at
        assert evolved.reviewer is None
        assert evolved.priority == 1

    await pg_db.execute(
        pgd.insert(LedgerEntry).values(
            LedgerEntry(
                entry_status_type_id=EntryStatusType.ARCHIVED,
                external_id=UUID("22222222-2222-4222-8222-222222222222"),
                amount=Decimal("12.3400"),
                qty=3_000_000_000,
                label="widened-text-" + ("x" * 80),
                memo="archived-entry",
                created_at=datetime(2026, 7, 1, 8, 0, 0, tzinfo=UTC),
                reviewer="Ada",
                priority=5,
            )
        )
    )
    await pg_db.execute(
        pgd.insert(LedgerTag).values(
            LedgerTag(
                ledger_entry_id=persisted[0].ledger_entry_id,
                tag_key="env",
                tag_val="prod",
            )
        )
    )

    live_snap = await pgdm.introspect_schema(pg_db, schema=pg_db.schema)
    target_snap = pgdm.snapshot_from_tables(*v2_tables, schema=pg_db.schema)
    ddl_drift = tuple(
        op
        for op in pgdm.diff_snapshots(live_snap, target_snap)
        if not isinstance(op, pgdm.SyncTypeTable)
    )
    assert ddl_drift == ()
    noop_plan = await pgdm.plan_migration(pg_db, v2_tables, title="noop")
    assert noop_plan.ops == ()


@pytest.mark.integration
async def test_apply_ddl_runs_python_steps_inside_the_callers_transaction(pg_db: TestDB) -> None:
    """A RunPython step reuses an open transaction, so it rolls back together with the caller."""
    seen: list[bool] = []

    async def _probe(tx: pgd.Transaction) -> None:
        seen.append(isinstance(tx, pgd.Transaction))
        await tx.execute(pgd.insert(Region).values(Region(code="TX", name="in-tx")))

    async def _apply_then_abort() -> None:
        async with pg_db.transaction() as tx:
            await pgdm.apply_ddl(tx, pgdm.RunPython(name="probe", fn=_probe), schema=pg_db.schema)
            raise RuntimeError("abort")

    await pg_db.create_all(Region)
    with pytest.raises(RuntimeError, match="abort"):
        await _apply_then_abort()
    assert seen == [True]
    assert await pg_db.all(pgd.select(Region)) == []
