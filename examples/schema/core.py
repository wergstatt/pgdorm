from datetime import date, time
from decimal import Decimal

import pgdorm as pgd
from pgdorm import Col
from schema._types import Code, CoreTable, Country, Money


class Region(CoreTable):
    region_id: Col[int] = pgd.pk()
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    parent_region_id: Col[int | None] = pgd.self_fk(
        on_delete=pgd.enums.OnDelete.SET_NULL,
        defer=pgd.enums.DeferMode.DEFERRED,
        default=None,
    )


class Dormitory(CoreTable):
    dormitory_id: Col[int] = pgd.pk()
    region_id: Col[int | None] = pgd.fk(Region, on_delete=pgd.enums.OnDelete.SET_NULL, default=None)
    code: Col[Code] = pgd.col(unique=True)
    name: Col[str]
    city: Col[str]
    country: Col[Country]
    timezone: Col[str]
    check_in: Col[time] = pgd.col(default=time(15, 0))
    check_out: Col[time] = pgd.col(default=time(11, 0))
    city_tax: Col[Money] = pgd.col(default=Decimal("2.50"))
    opened_on: Col[date]


class StageRegionDepth(pgd.Table, temp=pgd.enums.OnCommit.DROP):
    """Keyed `pg_temp` state table (`USING KEY (region_id)`) for region-tree depth recursion."""

    region_id: Col[int] = pgd.pk()
    depth: Col[int] = pgd.col()


class StageRegionDepthSession(pgd.Table, temp=pgd.enums.OnCommit.DELETE_ROWS):
    """Direct-pool `ON COMMIT DELETE ROWS` variant of `StageRegionDepth`."""

    region_id: Col[int] = pgd.pk()
    depth: Col[int] = pgd.col()
