"""Registry of benchmark ORM adapters (lazy-imported so each subprocess loads only its ORM)."""

from collections.abc import Callable

from bench.base import OrmAdapter

ADAPTER_ORDER: tuple[str, ...] = (
    "pgdorm",
    "sqlalchemy",
    "sqlmodel",
    "sqldataclass",
    "django",
    "tortoise",
    "piccolo",
    "peewee",
)


def load_adapter(name: str) -> OrmAdapter:
    loaders: dict[str, Callable[[], OrmAdapter]] = {
        "pgdorm": _load_pgdorm,
        "sqlalchemy": _load_sqlalchemy,
        "sqlmodel": _load_sqlmodel,
        "sqldataclass": _load_sqldataclass,
        "django": _load_django,
        "tortoise": _load_tortoise,
        "piccolo": _load_piccolo,
        "peewee": _load_peewee,
    }
    if name not in loaders:
        raise KeyError(f"Unknown adapter {name!r}; expected one of {', '.join(ADAPTER_ORDER)}")
    return loaders[name]()


def _load_pgdorm() -> OrmAdapter:
    from bench.adapters.pgdorm_adapter import PgdormAdapter

    return PgdormAdapter()


def _load_sqlalchemy() -> OrmAdapter:
    from bench.adapters.sqlalchemy_adapter import SqlAlchemyAdapter

    return SqlAlchemyAdapter()


def _load_sqlmodel() -> OrmAdapter:
    from bench.adapters.sqlmodel_adapter import SqlModelAdapter

    return SqlModelAdapter()


def _load_sqldataclass() -> OrmAdapter:
    from bench.adapters.sqldataclass_adapter import SqlDataclassAdapter

    return SqlDataclassAdapter()


def _load_django() -> OrmAdapter:
    from bench.adapters.django_adapter import DjangoAdapter

    return DjangoAdapter()


def _load_tortoise() -> OrmAdapter:
    from bench.adapters.tortoise_adapter import TortoiseAdapter

    return TortoiseAdapter()


def _load_piccolo() -> OrmAdapter:
    from bench.adapters.piccolo_adapter import PiccoloAdapter

    return PiccoloAdapter()


def _load_peewee() -> OrmAdapter:
    from bench.adapters.peewee_adapter import PeeweeAdapter

    return PeeweeAdapter()
