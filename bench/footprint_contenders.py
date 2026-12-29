"""Contenders of the footprint benchmark: required PostgreSQL install roots."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class ContenderSpec:
    key: str
    label: str
    orm_pkg: str
    driver_label: str
    roots: tuple[tuple[str, tuple[str, ...]], ...]
    import_stmt: str


CONTENDERS: tuple[ContenderSpec, ...] = (
    ContenderSpec(
        key="pgdorm",
        label="pgdorm",
        orm_pkg="pgdorm",
        driver_label="psycopg[binary]",
        roots=(("pgdorm", ("binary",)),),
        import_stmt="import pgdorm",
    ),
    ContenderSpec(
        key="sqldataclass",
        label="SQLDataclass",
        orm_pkg="sqldataclass",
        driver_label="asyncpg",
        roots=(("sqldataclass", ()), ("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
        import_stmt="import sqldataclass, asyncpg",
    ),
    ContenderSpec(
        key="oxyde",
        label="Oxyde",
        orm_pkg="oxyde",
        driver_label="oxyde-core (sqlx)",
        roots=(("oxyde", ()),),
        import_stmt="import oxyde",
    ),
    ContenderSpec(
        key="iceaxe",
        label="Iceaxe",
        orm_pkg="iceaxe",
        driver_label="asyncpg",
        roots=(("iceaxe", ()),),
        import_stmt="import iceaxe",
    ),
    ContenderSpec(
        key="sqlalchemy",
        label="SQLAlchemy 2",
        orm_pkg="sqlalchemy",
        driver_label="asyncpg",
        roots=(("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
        import_stmt="import sqlalchemy, sqlalchemy.orm, sqlalchemy.ext.asyncio, asyncpg",
    ),
    ContenderSpec(
        key="sqlmodel",
        label="SQLModel",
        orm_pkg="sqlmodel",
        driver_label="asyncpg",
        roots=(("sqlmodel", ()), ("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
        import_stmt="import sqlmodel, asyncpg",
    ),
    ContenderSpec(
        key="django",
        label="Django ORM",
        orm_pkg="django",
        driver_label="psycopg[binary]",
        roots=(("django", ()), ("psycopg", ("binary",))),
        import_stmt="import django, psycopg",
    ),
)
