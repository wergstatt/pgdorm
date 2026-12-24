"""Registry of benchmark ORM adapters (lazy-imported so each subprocess loads only its ORM)."""

from collections.abc import Callable

from bench.base import OrmAdapter

ADAPTER_ORDER: tuple[str, ...] = (
    "pgdorm",
    "seaorm",
    "oxyde",
    "iceaxe",
    "sqlalchemy",
    "sqlmodel",
    "django",
)


def load_adapter(name: str) -> OrmAdapter:
    loaders: dict[str, Callable[[], OrmAdapter]] = {
        "pgdorm": _load_pgdorm,
        "seaorm": _load_seaorm,
        "oxyde": _load_oxyde,
        "iceaxe": _load_iceaxe,
        "sqlalchemy": _load_sqlalchemy,
        "sqlmodel": _load_sqlmodel,
        "django": _load_django,
    }
    if name not in loaders:
        raise KeyError(f"Unknown adapter {name!r}; expected one of {', '.join(ADAPTER_ORDER)}")
    return loaders[name]()


def _load_pgdorm() -> OrmAdapter:
    from bench.adapters.pgdorm_adapter import PgdormAdapter

    return PgdormAdapter()


def _load_seaorm() -> OrmAdapter:
    from bench.adapters.seaorm_adapter import SeaOrmAdapter

    return SeaOrmAdapter()


def _load_oxyde() -> OrmAdapter:
    from bench.adapters.oxyde_adapter import OxydeAdapter

    return OxydeAdapter()


def _load_iceaxe() -> OrmAdapter:
    from bench.adapters.iceaxe_adapter import IceaxeAdapter

    return IceaxeAdapter()


def _load_sqlalchemy() -> OrmAdapter:
    from bench.adapters.sqlalchemy_adapter import SqlAlchemyAdapter

    return SqlAlchemyAdapter()


def _load_sqlmodel() -> OrmAdapter:
    from bench.adapters.sqlmodel_adapter import SqlModelAdapter

    return SqlModelAdapter()


def _load_django() -> OrmAdapter:
    from bench.adapters.django_adapter import DjangoAdapter

    return DjangoAdapter()
