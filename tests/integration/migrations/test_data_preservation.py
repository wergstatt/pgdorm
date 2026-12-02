from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import IntEnum
from typing import Annotated
from uuid import UUID

import pytest

import pgdorm as pg
import pgdorm.migrate as pgm
from pgdorm import Check, Col, Index, Table, TypeTable
from pgdorm.testing import TestDB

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


async def _init_and_seed_v1(pg_db: TestDB) -> tuple[pgm.Migration, list[_SeedExpected]]:
    class EntryStatusType(TypeTable, enum=StatusCodeV1):
        entry_status_type_id: Col[StatusCodeV1] = pg.pk()
        code: Col[str] = pg.col(unique=True)

    class LedgerEntry(Table):
        ledger_entry_id: Col[int] = pg.pk(default=pg.identity())
        entry_status_type_id: Col[StatusCodeV1] = pg.fk(EntryStatusType.entry_status_type_id)
        external_id: Col[UUID]
        amount: Col[Annotated[Decimal, pg.Numeric(precision=18, scale=4)]]
        qty: Col[pg.Int4]
        label: Col[Annotated[str, pg.MaxLen(length=64)]]
        note: Col[str | None] = pg.col(default=None)
        created_at: Col[datetime]

        __constraints__ = (Check(expr_sql="qty >= 0", name="ck_ledger_entry_qty_nonneg"),)
        __indexes__ = (
            Index(
                "note",
                name="ix_ledger_entry_note_present",
                where="note IS NOT NULL",
            ),
        )

    p0001 = await pgm.plan_migration(
        pg_db, (EntryStatusType, LedgerEntry), version="0001", name="init_ledger"
    )
    m0001 = pgm.Migration(version="0001", name="init_ledger", ops=p0001.ops)
    applied1 = await pgm.upgrade_schema(pg_db, [m0001])
    assert len(applied1) == 1

    seed_rows = [
        LedgerEntry(
            entry_status_type_id=StatusCodeV1.DRAFT,
            external_id=UUID("00000000-0000-4000-8000-000000000001"),
            amount=Decimal("999999999999.9999"),
            qty=0,
            label="max-decimal-boundary",
            note=None,
            created_at=datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC),
        ),
        LedgerEntry(
            entry_status_type_id=StatusCodeV1.ACTIVE,
            external_id=UUID("ffffffff-ffff-4fff-bfff-ffffffffffff"),
            amount=Decimal("-0.0001"),
            qty=42,
            label="unicode-🐘-café-日本語",
            note="non-null-note-é",
            created_at=datetime(2026, 6, 15, 12, 30, 45, tzinfo=UTC),
        ),
        LedgerEntry(
            entry_status_type_id=StatusCodeV1.ACTIVE,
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
    m0001, expected_rows = await _init_and_seed_v1(pg_db)

    m0002 = pgm.Migration(
        version="0002",
        name="rename_note_to_memo",
        ops=(pgm.rename_column("ledger_entry", old="note", new="memo"),),
    )
    applied2 = await pgm.upgrade_schema(pg_db, [m0001, m0002], allow_breaking=True)
    assert [m.version for m in applied2] == ["0002"]

    class EntryStatusType(TypeTable, enum=StatusCodeV2):
        entry_status_type_id: Col[StatusCodeV2] = pg.pk()
        code: Col[str] = pg.col(unique=True)

    class LedgerEntry(Table):
        ledger_entry_id: Col[int] = pg.pk(default=pg.identity())
        entry_status_type_id: Col[StatusCodeV2] = pg.fk(EntryStatusType.entry_status_type_id)
        external_id: Col[UUID]
        amount: Col[Annotated[Decimal, pg.Numeric(precision=18, scale=4)]]
        qty: Col[int]
        label: Col[str]
        memo: Col[str | None] = pg.col(default=None)
        created_at: Col[datetime]
        reviewer: Col[str | None] = pg.col(default=None)
        priority: Col[int] = pg.col(default=pg.default_literal(1))

        __constraints__ = (Check(expr_sql="qty >= 0", name="ck_ledger_entry_qty_nonneg"),)
        __indexes__ = (
            Index(
                "memo",
                name="ix_ledger_entry_memo_present",
                where="memo IS NOT NULL",
            ),
        )

    class LedgerTag(Table):
        ledger_tag_id: Col[int] = pg.pk(default=pg.identity())
        ledger_entry_id: Col[int] = pg.fk(LedgerEntry.ledger_entry_id)
        tag_key: Col[str]
        tag_val: Col[str]

        __indexes__ = (
            Index(
                "ledger_entry_id",
                "tag_key",
                name="uq_ledger_tag_entry_key",
                unique=True,
            ),
        )

    v2_tables = (EntryStatusType, LedgerEntry, LedgerTag)
    p0003 = await pgm.plan_migration(pg_db, v2_tables, version="0003", name="evolve_ledger")
    m0003 = pgm.Migration(version="0003", name="evolve_ledger", ops=p0003.ops)
    applied3 = await pgm.upgrade_schema(
        pg_db,
        [m0001, m0002, m0003],
        allow_breaking=True,
        allow_destructive=True,
    )
    assert [m.version for m in applied3] == ["0003"]

    persisted = await pg_db.all(pg.select(LedgerEntry).order_by(LedgerEntry.ledger_entry_id.asc()))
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
        pg.insert(LedgerEntry).values(
            LedgerEntry(
                entry_status_type_id=StatusCodeV2.ARCHIVED,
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
        pg.insert(LedgerTag).values(
            LedgerTag(
                ledger_entry_id=persisted[0].ledger_entry_id,
                tag_key="env",
                tag_val="prod",
            )
        )
    )

    live_snap = await pgm.introspect_schema(pg_db, schema=pg_db.schema)
    target_snap = pgm.snapshot_from_tables(*v2_tables, schema=pg_db.schema)
    ddl_drift = tuple(
        op
        for op in pgm.diff_snapshots(live_snap, target_snap)
        if not isinstance(op, pgm.SyncTypeTable)
    )
    assert ddl_drift == ()
    noop_plan = await pgm.plan_migration(pg_db, v2_tables, version="0004", name="noop")
    assert noop_plan.ops == ()
