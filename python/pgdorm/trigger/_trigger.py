import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from pgdorm._pgdorm import RustCompiledDdl, RustExpr
from pgdorm.enums import TriggerEvent, TriggerLevel, TriggerTiming, _require_enum
from pgdorm.model import (
    AnyTable,
    ColBase,
    Expr,
    QueryBuildError,
    SchemaLintError,
    validate_reserved_schema,
)
from pgdorm.plpgsql import Body, RecordRef, compile_trigger_function

_WHEN_IDENT_RE = re.compile(r'(?:"([^"]+)"|\b([a-z_][a-z0-9_]*)\b)(?!\s*\()', re.IGNORECASE)
_WHEN_KEYWORDS = frozenset(
    {
        "and",
        "as",
        "between",
        "case",
        "cast",
        "distinct",
        "else",
        "end",
        "false",
        "from",
        "ilike",
        "in",
        "is",
        "like",
        "new",
        "not",
        "null",
        "old",
        "or",
        "tg_op",
        "tg_table_name",
        "tg_table_schema",
        "then",
        "true",
        "when",
    }
)


def _when_referenced_cols(when_sql: str | None) -> set[str]:
    if when_sql is None:
        return set()
    no_str = re.sub(r"'(?:''|[^'])*'", "", when_sql)
    return {
        ident
        for m in _WHEN_IDENT_RE.finditer(no_str)
        if (ident := m.group(1) or m.group(2)).lower() not in _WHEN_KEYWORDS
    }


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerContext[M]:
    """Typed PL/pgSQL trigger execution context (`NEW`, `OLD`, `TG_OP`, `TG_TABLE_NAME`)."""

    table: AnyTable | None = None
    accessed_cols: set[str] = field(default_factory=set)

    @property
    def new(self) -> RecordRef[M]:
        return RecordRef(qualifier="NEW", accessed_cols=self.accessed_cols)

    @property
    def old(self) -> RecordRef[M]:
        return RecordRef(qualifier="OLD", accessed_cols=self.accessed_cols)

    @property
    def op(self) -> Expr[str]:
        return Expr(RustExpr.column("TG_OP", "__plpgsql_var__"))

    @property
    def table_name(self) -> Expr[str]:
        return Expr(RustExpr.column("TG_TABLE_NAME", "__plpgsql_var__"))

    @property
    def table_schema(self) -> Expr[str]:
        return Expr(RustExpr.column("TG_TABLE_SCHEMA", "__plpgsql_var__"))

    def is_delete(self) -> Expr[bool]:
        return self.op == "DELETE"

    def is_insert(self) -> Expr[bool]:
        return self.op == "INSERT"

    def is_update(self) -> Expr[bool]:
        return self.op == "UPDATE"


def make_trigger_context(
    table: AnyTable | None = None,
) -> TriggerContext[Any]:  # typing-boundary: erased table generic
    return TriggerContext(table=table)


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerFunction[M]:
    """Typed PL/pgSQL trigger function descriptor (`RETURNS trigger LANGUAGE plpgsql`)."""

    name: str
    fn: Callable[[TriggerContext[M]], Body]
    schema: str | None = None
    security_definer: bool = False
    per_table_name: bool = False

    def __post_init__(self) -> None:
        validate_reserved_schema(f"@pg.trigger_function {self.name!r}", self.schema)

    def resolve_name(self, table_cls: AnyTable | None = None) -> str:
        return (
            f"{self.name}_{table_cls.__pg_table__}"
            if self.per_table_name and table_cls is not None
            else self.name
        )

    def resolve_schema(
        self, table_cls: AnyTable | None = None, default_schema: str | None = None
    ) -> str:
        tbl_schema = table_cls.__pg_schema__ if table_cls is not None else None
        return self.schema or tbl_schema or default_schema or "public"

    def build_body(self, table_cls: AnyTable | None = None) -> tuple[Body, frozenset[str]]:
        ctx = make_trigger_context(table=table_cls)
        body = self.fn(ctx)
        if not isinstance(body, Body):
            raise QueryBuildError(
                f"Trigger function {self.name!r} must return a pg.plpgsql.Body, "
                f"got {type(body).__name__}."
            )
        return body, frozenset(ctx.accessed_cols)

    def compile_ddl(
        self,
        *,
        table_cls: AnyTable | None = None,
        default_schema: str | None = None,
        or_replace: bool = True,
    ) -> RustCompiledDdl:
        body, _ = self.build_body(table_cls=table_cls)
        return compile_trigger_function(
            schema=self.resolve_schema(table_cls=table_cls, default_schema=default_schema),
            name=self.resolve_name(table_cls=table_cls),
            body=body,
            or_replace=or_replace,
            security_definer=self.security_definer,
        )

    def drop_ddl(
        self,
        *,
        table_cls: AnyTable | None = None,
        default_schema: str | None = None,
        if_exists: bool = True,
        cascade: bool = False,
    ) -> RustCompiledDdl:
        return RustCompiledDdl.drop_trigger_function(
            self.resolve_schema(table_cls=table_cls, default_schema=default_schema),
            self.resolve_name(table_cls=table_cls),
            if_exists=if_exists,
            cascade=cascade,
        )


def trigger_function[M](
    fn: Callable[[TriggerContext[M]], Body] | None = None,
    *,
    schema: str | None = None,
    name: str | None = None,
    security_definer: bool = False,
) -> Any:  # typing-boundary: supports both @trigger_function and @trigger_function(...)
    """Decorate a typed PL/pgSQL trigger function `def fn(tg: TriggerContext[M]) -> Body`."""

    def decorator(f: Callable[[TriggerContext[M]], Body]) -> TriggerFunction[M]:
        return TriggerFunction(
            name=name or getattr(f, "__name__", "<lambda>"),
            fn=f,
            schema=schema,
            security_definer=security_definer,
        )

    return decorator(fn) if fn is not None else decorator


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
        if TriggerEvent.TRUNCATE in self.events and self.for_each is TriggerLevel.ROW:
            raise SchemaLintError(
                "TRUNCATE triggers require for_each=TriggerLevel.STATEMENT "
                "(PostgreSQL forbids FOR EACH ROW)."
            )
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
        missing = sorted(
            (accessed | set(self.update_of) | _when_referenced_cols(self.when_sql)) - table_cols
        )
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
