from typing import assert_type

import pgdorm as pgd
from pgdorm import typing as pgt
from pgdorm.query import StageOptions
from tests.test_support.dorm import Guest, Species, StageGuestFeed


async def verify_staging_and_merge_types(pool: pgd.Pool) -> None:
    stmt = (
        pgd.merge(Guest)
        .using(StageGuestFeed)
        .on(Guest.email)
        .when_matched_update(
            first_name=StageGuestFeed.first_name,
            peanut_points=StageGuestFeed.peanut_points,
        )
        .when_not_matched_insert(
            email=StageGuestFeed.email,
            first_name=StageGuestFeed.first_name,
            last_name=StageGuestFeed.last_name,
            species_type_id=StageGuestFeed.species_type_id,
            peanut_points=StageGuestFeed.peanut_points,
        )
        .returning(
            pgd.fn.merge_action(),
            Guest.email,
            pgd.old(Guest.peanut_points),
            pgd.new(Guest.peanut_points),
        )
    )
    assert_type(stmt, pgt.Returning[tuple[str, str, int, int]])

    async with pool.transaction() as tx, tx.pipeline(commit=True) as pipe:
        pipe.stage(
            StageGuestFeed,
            [
                StageGuestFeed(
                    email="a@herd.org",
                    first_name="Alpha",
                    last_name="Herd",
                    species_type_id=Species.SAVANNA,
                    peanut_points=10,
                )
            ],
            StageOptions(index_on=(StageGuestFeed.email,), analyze=True),
        )
        h = pipe.add(stmt)
        assert_type(h, pgt.PipeHandle[tuple[str, str, int, int]])
