"""Declarative PostgreSQL schema models."""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated
from uuid import UUID

import pgdorm as pgd
from pgdorm import Col


class Region(pgd.Table, schema="public"):
    region_id: Col[int] = pgd.pk()
    code: Col[str] = pgd.col(unique=True)
    name: Col[str]


class Dormitory(pgd.Table, schema="public"):
    dormitory_id: Col[int] = pgd.pk()
    region_id: Col[int | None] = pgd.fk(
        Region, default=None, on_delete=pgd.enums.OnDelete.SET_NULL
    )
    code: Col[str] = pgd.col(unique=True)
    name: Col[str]
    city: Col[str]
    timezone: Col[str]
    check_in: Col[time] = pgd.col(default=time(15, 0))
    check_out: Col[time] = pgd.col(default=time(11, 0))
    city_tax: Col[Annotated[Decimal, pgd.types.Numeric(10, 2)]] = pgd.col(
        default=Decimal("2.50")
    )
    opened_on: Col[date]


class Guest(pgd.Table, schema="public"):
    guest_id: Col[int] = pgd.pk()
    public_id: Col[UUID] = pgd.public_id()
    email: Col[str] = pgd.col(unique=True)
    first_name: Col[str]
    last_name: Col[str]
    phone: Col[str | None] = pgd.col(default=None)
    created_at: Col[datetime] = pgd.col(
        default=pgd.fn.now(), server_managed=True
    )


SCHEMA = pgd.Registry(Region, Dormitory, Guest)
