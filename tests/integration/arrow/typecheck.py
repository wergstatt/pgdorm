from typing import assert_type

import pgdorm as pg
from pgdorm import typing as pgt
from tests.test_support.dorm import DoorEvent


async def _check_arrow_types(pool: pg.Pool) -> None:
    stream = await pool.arrow(pg.select(DoorEvent))
    assert_type(stream, pgt.ArrowStream)
    assert_type(stream.num_rows, int)
    assert_type(stream.column_names, list[str])

    stream2 = await pool.copy_to_arrow(DoorEvent, batch_size=1024)
    assert_type(stream2, pgt.ArrowStream)

    inserted = await pool.copy_from_arrow(DoorEvent, stream2, on_error=pg.enums.CopyOnError.STOP)
    assert_type(inserted, int)
