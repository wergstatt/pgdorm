"""Static type reveals for single-site schema declarations and unified insert vocabulary."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.enums import GeneratedMode, OnDelete, PartitionStrategy
from tests.test_support.dorm import Guest, Region


@dataclass(frozen=True, kw_only=True, slots=True)
class RegionCard:
    region_id: int
    code: str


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


async def check_unified_insert_vocabulary(pool: pgd.Pool, tx: pgd.Transaction) -> None:
    r = Region(code="EU", name="Europe")
    c = pgd.Create(Region, code="NA", name="North America")
    mixed: list[Region | pgd.Create[Region]] = [r, c]

    assert_type(pgd.insert(Region).values(r), pgt.Insert[Region])
    assert_type(pgd.insert(Region).values([r, c]), pgt.InsertMany[Region])
    assert_type(pgd.insert([r]), pgt.InsertMany[Region])
    assert_type(pgd.insert([c]), pgt.InsertMany[Region])
    assert_type(pgd.insert(mixed), pgt.InsertMany[Region])
    assert_type(await pool.insert(r), Region)
    assert_type(await pool.insert([r]), list[Region])
    assert_type(await pool.insert([c]), list[Region])
    assert_type(await pool.insert(mixed), list[Region])
    assert_type(await pool.insert(mixed, into=RegionCard), list[RegionCard])
    assert_type(await tx.insert([r]), list[Region])
    assert_type(await tx.insert(mixed, into=RegionCard), list[RegionCard])

    async with pool.pipeline() as pipe:
        h_one = pipe.insert(r)
        h_many = pipe.insert([r])
        h_mixed = pipe.insert(mixed)
        h_dto = pipe.insert(mixed, into=RegionCard)
    assert_type(h_one, pgt.PipeHandle[Region])
    assert_type(h_many, pgt.PipeHandle[Region])
    assert_type(h_mixed, pgt.PipeHandle[Region])
    assert_type(h_dto, pgt.PipeHandle[RegionCard])
