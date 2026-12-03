"""Contenders of the footprint benchmark: required roots and opt-in runtime extras."""

from dataclasses import dataclass


@dataclass(frozen=True, kw_only=True, slots=True)
class ContenderSpec:
    key: str
    label: str
    orm_pkg: str
    driver_label: str
    roots: tuple[tuple[str, tuple[str, ...]], ...]
    # The ORM's own opt-in runtime extras (no other-database drivers, dev, docs or REPL
    # extras): measured as the "extended" install, never counted in the required install.
    extras: tuple[tuple[str, tuple[str, ...]], ...] = ()


CONTENDERS: tuple[ContenderSpec, ...] = (
    ContenderSpec(
        key="pgdorm",
        label="pgdorm",
        orm_pkg="pgdorm",
        driver_label="built-in Rust wire",
        roots=(("pgdorm", ()),),
        extras=(("pgdorm", ("all",)),),
    ),
    ContenderSpec(
        key="sqlalchemy",
        label="SQLAlchemy 2",
        orm_pkg="sqlalchemy",
        driver_label="asyncpg",
        roots=(("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="sqlmodel",
        label="SQLModel",
        orm_pkg="sqlmodel",
        driver_label="asyncpg",
        roots=(("sqlmodel", ()), ("sqlalchemy", ("asyncio",)), ("asyncpg", ())),
    ),
    ContenderSpec(
        key="sqldataclass",
        label="SQLDataclass",
        orm_pkg="sqldataclass",
        driver_label="psycopg[binary]",
        roots=(("sqldataclass", ()), ("psycopg", ("binary",))),
    ),
    ContenderSpec(
        key="django",
        label="Django ORM",
        orm_pkg="django",
        driver_label="psycopg[binary]",
        roots=(("django", ()), ("psycopg", ("binary",))),
        extras=(("django", ("argon2", "bcrypt")),),
    ),
    ContenderSpec(
        key="tortoise",
        label="Tortoise ORM",
        orm_pkg="tortoise-orm",
        driver_label="asyncpg",
        roots=(("tortoise-orm", ()), ("asyncpg", ())),
        extras=(("tortoise-orm", ("accel",)),),
    ),
    ContenderSpec(
        key="piccolo",
        label="Piccolo ORM",
        orm_pkg="piccolo",
        driver_label="asyncpg",
        roots=(("piccolo", ()), ("asyncpg", ())),
        extras=(("piccolo", ("orjson", "uvloop")),),
    ),
    ContenderSpec(
        key="peewee",
        label="Peewee",
        orm_pkg="peewee",
        driver_label="psycopg[binary]",
        roots=(("peewee", ()), ("psycopg", ("binary",))),
    ),
)
