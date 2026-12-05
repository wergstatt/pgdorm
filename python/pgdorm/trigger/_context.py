from dataclasses import dataclass, field
from typing import Any

from pgdorm._pgdorm import RustExpr
from pgdorm.model import AnyTable, Expr
from pgdorm.plpgsql import RecordRef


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
