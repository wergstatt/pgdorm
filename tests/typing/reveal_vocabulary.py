"""Static type reveals for single-site schema declarations and unified insert vocabulary."""

from datetime import UTC, datetime
from typing import assert_type

import pgdorm as pgd
from pgdorm.enums import GeneratedMode, OnDelete, PartitionStrategy
from tests.test_support.dorm import Guest


class RevealGeneratedItem(pgd.Table, schema="ext"):
    reveal_generated_item_id: pgd.Col[int] = pgd.pk()
    first_name: pgd.Col[str]
    last_name: pgd.Col[str]
    qty: pgd.Col[int]
    unit_cents: pgd.Col[int]
    label_virtual: pgd.Col[str] = pgd.generated(
        lambda t: t.first_name.concat(" ").concat(t.last_name)
    )
    total_stored: pgd.Col[int] = pgd.generated(
        lambda t: t.qty * t.unit_cents, mode=GeneratedMode.STORED
    )


class RevealRangePartLog(pgd.Table, schema="ext"):
    reveal_range_part_log_id: pgd.Col[int] = pgd.pk()
    occurred_at: pgd.Col[datetime] = pgd.partition_key(PartitionStrategy.RANGE)
    message: pgd.Col[str]


class RevealListPartNote(pgd.Table, schema="ext"):
    reveal_list_part_note_id: pgd.Col[int] = pgd.pk()
    region_code: pgd.Col[str] = pgd.partition_key(strategy=PartitionStrategy.LIST)
    body: pgd.Col[str]


class RevealHashFkPartEvent(pgd.Table, schema="ext"):
    reveal_hash_fk_part_event_id: pgd.Col[int] = pgd.pk()
    guest_id: pgd.Col[int] = pgd.partition_key(
        Guest, on_delete=OnDelete.CASCADE, strategy=PartitionStrategy.HASH
    )
    tag: pgd.Col[str]


def check_single_site_schema_declarations() -> None:
    gen_item = RevealGeneratedItem(first_name="Ada", last_name="Lovelace", qty=2, unit_cents=500)
    assert_type(gen_item, RevealGeneratedItem)
    assert_type(gen_item.label_virtual, str)
    assert_type(gen_item.total_stored, int)

    part_log = RevealRangePartLog(occurred_at=datetime(2026, 1, 1, tzinfo=UTC), message="ok")
    assert_type(part_log, RevealRangePartLog)

    part_note = RevealListPartNote(region_code="EU", body="hi")
    assert_type(part_note, RevealListPartNote)

    part_ev = RevealHashFkPartEvent(guest_id=1, tag="badge")
    assert_type(part_ev, RevealHashFkPartEvent)
