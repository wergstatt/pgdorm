from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.model import AnyTable, QueryBuildError
from pgdorm.plpgsql import Body, compile_trigger_function
from pgdorm.trigger._context import TriggerContext, make_trigger_context


@dataclass(frozen=True, kw_only=True, slots=True)
class TriggerFunction[M]:
    """Typed PL/pgSQL trigger function descriptor (`RETURNS trigger LANGUAGE plpgsql`)."""

    name: str
    fn: Callable[[TriggerContext[M]], Body]
    schema: str | None = None
    security_definer: bool = False
    per_table_name: bool = False

    def resolve_name(self, table_cls: AnyTable | None = None) -> str:
        if self.per_table_name and table_cls is not None:
            return f"{self.name}_{table_cls.__pg_table__}"
        return self.name

    def resolve_schema(
        self, table_cls: AnyTable | None = None, default_schema: str | None = None
    ) -> str:
        if self.schema is not None:
            return self.schema
        if table_cls is not None and table_cls.__pg_schema__ is not None:
            return table_cls.__pg_schema__
        return default_schema or "public"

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
