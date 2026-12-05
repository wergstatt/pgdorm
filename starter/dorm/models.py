from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pgdorm as pg
from pgdorm import Col


class Region(pg.Table, schema="public"):
    region_id: Col[int] = pg.pk(default=pg.identity())
    code: Col[str] = pg.col(unique=True)
    name: Col[str]


class Dormitory(pg.Table, schema="public"):
    dormitory_id: Col[int] = pg.pk(default=pg.identity())
    region_id: Col[int | None] = pg.fk(Region, default=None, on_delete=pg.enums.OnDelete.SET_NULL)
    code: Col[str] = pg.col(unique=True)
    name: Col[str]
    city: Col[str]
    timezone: Col[str]
    check_in: Col[time] = pg.col(default=time(15, 0))
    check_out: Col[time] = pg.col(default=time(11, 0))
    city_tax: Col[Decimal] = pg.col(precision=10, scale=2, default=Decimal("2.50"))
    opened_on: Col[date]


class Guest(pg.Table, schema="public"):
    guest_id: Col[int] = pg.pk(default=pg.identity())
    public_id: Col[UUID] = pg.col(default=pg.uuidv7(), unique=True)
    email: Col[str] = pg.col(unique=True)
    first_name: Col[str]
    last_name: Col[str]
    phone: Col[str | None] = pg.col(default=None)
    created_at: Col[datetime] = pg.col(default=pg.now(), server_managed=True)


TABLES: tuple[type[pg.Table], ...] = (Region, Dormitory, Guest)
