from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.enums import TriggerEvent, TriggerLevel, TriggerTiming, _require_enum
from pgdorm.model import AnyTable, ColBase, Expr, QueryBuildError, SchemaLintError
from pgdorm.trigger._function import TriggerFunction


@dataclass(frozen=True, kw_only=True, slots=True)
class CreateTriggerSpec:
    schema: str
    table: str
    name: str
    timing: TriggerTiming
    events: tuple[TriggerEvent, ...]
    update_of: tuple[str, ...] = ()
    for_each: TriggerLevel = TriggerLevel.ROW
    when_sql: str | None = None
    function_schema: str
    function_name: str
    or_replace: bool = True


@dataclass(frozen=True, kw_only=True, slots=True)
class Trigger:
    """Declarative PostgreSQL trigger attachment (`CREATE OR REPLACE TRIGGER`)."""

    fn: TriggerFunction[Any]  # typing-boundary: heterogeneous trigger functions on a table
    timing: TriggerTiming
    events: tuple[TriggerEvent, ...]
    for_each: TriggerLevel = TriggerLevel.ROW
    name: str = ""
    update_of: tuple[str, ...] = ()
    when: Expr[bool] | None = None

    def __post_init__(self) -> None:
        _require_enum(self.timing, TriggerTiming, param="timing")
        _require_enum(self.for_each, TriggerLevel, param="for_each")
        if not self.events:
            raise QueryBuildError("Trigger requires at least one TriggerEvent.")
        for ev in self.events:
            _require_enum(ev, TriggerEvent, param="events")
        if not self.name:
            object.__setattr__(self, "name", f"tr_{self.fn.name}")

    @property
    def function_name(self) -> str:
        return self.fn.name

    @property
    def when_sql(self) -> str | None:
        return self.when._rust.to_plpgsql_sql() if self.when is not None else None

    def validate_for_table(self, table_cls: object) -> None:
        """Verify that `table_cls` carries every column referenced by this trigger."""
        if not isinstance(table_cls, type) or not hasattr(table_cls, "__pg_columns__"):
            return  # pragma: no cover - defensive guard for protocol compatibility
        _, accessed = self.fn.build_body(table_cls=table_cls)  # ty: ignore[invalid-argument-type]
        table_cols = set(getattr(table_cls, "__pg_columns__", ()))
        missing = sorted((accessed | set(self.update_of)) - table_cols)
        if missing:
            raise SchemaLintError(
                f"Table {table_cls.__name__!r}: trigger {self.name!r} references "
                f"missing column(s): {', '.join(missing)}."
            )

    def compile_ddl(
        self,
        table_cls: AnyTable,
        *,
        default_schema: str | None = None,
        or_replace: bool = True,
    ) -> tuple[RustCompiledDdl, RustCompiledDdl]:
        """Compile `(CREATE OR REPLACE FUNCTION, CREATE OR REPLACE TRIGGER)` for `table_cls`."""
        self.validate_for_table(table_cls)
        fn_ddl = self.fn.compile_ddl(
            table_cls=table_cls,
            default_schema=default_schema,
            or_replace=or_replace,
        )
        tbl_schema = table_cls.__pg_schema__ or default_schema or "public"
        spec = CreateTriggerSpec(
            schema=tbl_schema,
            table=table_cls.__pg_table__,
            name=self.name,
            timing=self.timing,
            events=self.events,
            update_of=self.update_of,
            for_each=self.for_each,
            when_sql=self.when_sql,
            function_schema=self.fn.resolve_schema(
                table_cls=table_cls, default_schema=default_schema
            ),
            function_name=self.fn.resolve_name(table_cls=table_cls),
            or_replace=or_replace,
        )
        return fn_ddl, RustCompiledDdl.create_trigger(spec)

    def drop_ddl(
        self,
        table_cls: AnyTable,
        *,
        default_schema: str | None = None,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> RustCompiledDdl:
        tbl_schema = table_cls.__pg_schema__ or default_schema or "public"
        return RustCompiledDdl.drop_trigger(
            tbl_schema,
            table_cls.__pg_table__,
            self.name,
            if_exists=if_exists,
            cascade=cascade,
        )


def make_trigger(
    fn: TriggerFunction[Any],  # typing-boundary: heterogeneous trigger function
    *,
    timing: TriggerTiming = TriggerTiming.BEFORE,
    events: Sequence[TriggerEvent],
    for_each: TriggerLevel = TriggerLevel.ROW,
    name: str = "",
    update_of: Sequence[ColBase | str] = (),
    when: Expr[bool] | None = None,
) -> Trigger:
    """Construct a `Trigger` from a `TriggerFunction` and event/timing options."""
    col_names = tuple(c.name if isinstance(c, ColBase) else c for c in update_of)
    return Trigger(
        fn=fn,
        timing=timing,
        events=tuple(events),
        for_each=for_each,
        name=name,
        update_of=col_names,
        when=when,
    )
