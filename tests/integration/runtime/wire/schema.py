import pgdorm as pg
from tests.test_support.dorm import Region


class Transfer(pg.Table, schema="public"):
    """Minimal local table with two FKs to Region for ambiguous-join disambiguation tests."""

    transfer_id: pg.Col[int] = pg.pk(default=pg.identity())
    from_region_id: pg.Col[int] = pg.fk(Region.region_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    to_region_id: pg.Col[int] = pg.fk(Region.region_id, on_delete=pg.enums.OnDelete.NO_ACTION)
    amount: pg.Col[int] = pg.col()
