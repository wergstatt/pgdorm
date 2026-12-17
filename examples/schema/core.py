from datetime import date, time
from decimal import Decimal

import pgdorm as pg
from pgdorm import Col
from schema._types import Code, CoreTable, Country, Money


class Region(CoreTable):
    region_id: Col[int] = pg.pk()
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pg.self_fk(
        on_delete=pg.enums.OnDelete.SET_NULL,
        deferrable=True,
        initially_deferred=True,
        default=None,
    )


class Dormitory(CoreTable):
    dormitory_id: Col[int] = pg.pk()
    region_id: Col[int | None] = pg.fk(Region, on_delete=pg.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Money] = pg.col(default=Decimal("2.50"))
    opened_on: Col[date]


class StageRegionDepth(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DROP):
    """Keyed `pg_temp` state table (`USING KEY (region_id)`) for region-tree depth recursion."""

    region_id: Col[int] = pg.pk()
    depth: Col[int] = pg.col()


class StageRegionDepthSession(pg.Table, temp=True, on_commit=pg.enums.OnCommit.DELETE_ROWS):
    """Direct-pool `ON COMMIT DELETE ROWS` variant of `StageRegionDepth`."""

    region_id: Col[int] = pg.pk()
    depth: Col[int] = pg.col()
