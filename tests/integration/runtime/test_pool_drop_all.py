from enum import IntEnum

import pytest

import pgdorm as pg
from pgdorm.testing import TestDB
from tests.test_support.dorm import Dormitory, Region, Room, RoomCategoryType


class DropStiKind(IntEnum):
    PRIMARY = 1


class DropStiKindType(pg.TypeTable, enum=DropStiKind):
    drop_sti_kind_type_id: pg.Col[DropStiKind] = pg.pk()


class DropStiRoot(pg.Table):
    drop_sti_root_id: pg.Col[int] = pg.pk(default=pg.identity())
    drop_sti_kind_type_id: pg.Col[DropStiKind] = pg.discriminator(
        DropStiKindType.drop_sti_kind_type_id
    )


class DropStiVariant(DropStiRoot, variant=DropStiKind.PRIMARY):
    label: pg.Col[str | None] = pg.col(default=None)


@pytest.mark.integration
async def test_pool_drop_all_reverses_create_all(pg_db: TestDB) -> None:
    # Arbitrary / reversed order: create_all topologically sorts parents first;
    # drop_all drops children first without needing CASCADE.
    shuffled = (Room, Dormitory, RoomCategoryType, Region)
    await pg_db.create_all(*shuffled)

    dropped = await pg_db.drop_all(*shuffled)
    assert len(dropped) == 4
    assert dropped[0].startswith("DROP TABLE IF EXISTS ")
    assert '"room"' in dropped[0]
    assert '"dormitory"' in dropped[1]
    assert '"region"' in dropped[2]
    assert '"room_category_type"' in dropped[3]

    # Idempotent re-drop and cascade=True both succeed cleanly.
    dropped_again = await pg_db.drop_all(*shuffled, cascade=True)
    assert all("CASCADE" in sql for sql in dropped_again)

    # Tables can be cleanly recreated afterwards regardless of argument order.
    await pg_db.create_all(*shuffled)


@pytest.mark.integration
async def test_pool_create_and_drop_all_deduplicates_sti_variants(pg_db: TestDB) -> None:
    # Passing STI variant alongside its root (and before its TypeTable) succeeds cleanly.
    created = await pg_db.create_all(DropStiVariant, DropStiRoot, DropStiKindType)
    assert sum("CREATE TABLE" in sql for sql in created) == 2

    dropped = await pg_db.drop_all(DropStiKindType, DropStiVariant, DropStiRoot)
    assert len(dropped) == 2
    assert '"drop_sti_root"' in dropped[0]
    assert '"drop_sti_kind_type"' in dropped[1]
