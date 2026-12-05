from collections.abc import Mapping
from typing import Protocol

from pgdorm.model._columns import ColBase


class TriggerSpec(Protocol):
    """Lightweight protocol for declarative trigger descriptors attached to a `Table`."""

    @property
    def name(self) -> str: ...

    @property
    def timing(self) -> str: ...

    @property
    def events(self) -> tuple[str, ...]: ...

    @property
    def for_each(self) -> str: ...

    @property
    def function_name(self) -> str: ...

    @property
    def when_sql(self) -> str | None: ...

    def validate_for_table(self, table_cls: object) -> None: ...


class RelationProtocol(Protocol):
    """Lightweight protocol for selectable relations (`Table`, `View`, `MaterializedView`)."""

    __pg_name__: str
    __pg_schema__: str | None
    __pg_columns__: Mapping[str, ColBase]
