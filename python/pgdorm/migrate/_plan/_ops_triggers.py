"""Append-only immutability trigger migration operations."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    OpContext,
    OperationDependency,
    TableRef,
    _TableOp,
    check_ident_length,
    dep,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import DependencyState, HazardLevel, LockMode
from pgdorm.query._internal import CompiledDdl


def _validate_trigger_ident(
    value: str | None, *, default: str, cls_name: str, field_name: str
) -> str:
    if value is None:
        return default
    if not value.strip() or "\x00" in value:
        raise ValueError(f"{cls_name} `{field_name}` must be a non-empty PostgreSQL identifier")
    return value


def _normalize_trigger_args(
    table: TableRef,
    schema: str | None,
    name: str | None,
    function_name: str | None,
    *,
    cls_name: str,
) -> tuple[str, str, str]:
    tbl = resolve_table_ref(table)
    bare = tbl.split(".", 1)[-1]
    if schema is not None and (not schema.strip() or "\x00" in schema):
        raise ValueError(f"{cls_name} requires a non-empty schema name")
    trg = _validate_trigger_ident(
        name, default=f"trg_{bare}_append_only", cls_name=cls_name, field_name="name"
    )
    fn = _validate_trigger_ident(
        function_name,
        default=f"fn_{bare}_append_only",
        cls_name=cls_name,
        field_name="function_name",
    )
    return tbl, trg, fn


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreateAppendOnlyTrigger(_TableOp):
    """Create a BEFORE UPDATE OR DELETE trigger enforcing append-only immutability."""

    op_kind: ClassVar[str] = "create_append_only_trigger"
    schema: str | None = field(default=None, metadata={"omit_default": True})
    name: str = ""
    function_name: str = ""
    message: str | None = None

    def __init__(
        self,
        *,
        table: TableRef,
        schema: str | None = None,
        name: str | None = None,
        function_name: str | None = None,
        message: str | None = None,
    ) -> None:
        tbl, trg, fn = _normalize_trigger_args(
            table, schema, name, function_name, cls_name="CreateAppendOnlyTrigger"
        )
        if message is not None and (not message.strip() or "\x00" in message):
            raise ValueError(
                "CreateAppendOnlyTrigger `message` must be a non-empty string without NUL bytes"
            )
        set_fields(self, table=tbl, schema=schema, name=trg, function_name=fn, message=message)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            *check_ident_length(self.name, table=self.table),
            *check_ident_length(self.function_name, table=self.table),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("append_only_trigger", ctx.schema, ctx.table, self.name)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {
                dep("table", ctx.schema, ctx.table),
                dep(
                    "append_only_trigger",
                    ctx.schema,
                    ctx.table,
                    self.name,
                    DependencyState.ABSENT,
                ),
            }
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        fn_ddl = CompiledDdl.create_append_only_function(
            ctx.schema,
            function_name=self.function_name,
            message=self.message or f"table {ctx.table} is append-only",
        )
        trg_ddl = CompiledDdl.create_append_only_trigger(
            ctx.schema, ctx.table, trigger_name=self.name, function_name=self.function_name
        )
        yield ctx.step(
            fn_ddl,
            f"Create append-only trigger function {self.function_name}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
        )
        yield ctx.step(
            trg_ddl,
            f"Create append-only trigger {self.name} on {ctx.table}",
            lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
            hazard_level=HazardLevel.SAFE if ctx.is_new_table else HazardLevel.LOCK_SENSITIVE,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropAppendOnlyTrigger(_TableOp):
    """Drop an append-only trigger (and optional trigger function)."""

    op_kind: ClassVar[str] = "drop_append_only_trigger"
    schema: str | None = field(default=None, metadata={"omit_default": True})
    name: str = ""
    function_name: str = ""
    if_exists: bool = True

    def __init__(
        self,
        *,
        table: TableRef,
        schema: str | None = None,
        name: str | None = None,
        function_name: str | None = None,
        if_exists: bool = True,
    ) -> None:
        tbl, trg, fn = _normalize_trigger_args(
            table, schema, name, function_name, cls_name="DropAppendOnlyTrigger"
        )
        set_fields(self, table=tbl, schema=schema, name=trg, function_name=fn, if_exists=if_exists)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="drop_append_only_trigger",
                message=f"Dropping append-only trigger on '{self.table}' allows row mutation",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset(
            {dep("append_only_trigger", ctx.schema, ctx.table, self.name, DependencyState.ABSENT)}
        )

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.drop_append_only_trigger(
                ctx.schema, ctx.table, trigger_name=self.name, if_exists=self.if_exists
            ),
            f"Drop append-only trigger {self.name} on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
            idempotent_if_exists=self.if_exists,
        )
        yield ctx.step(
            CompiledDdl.drop_function(ctx.schema, self.function_name, if_exists=self.if_exists),
            f"Drop trigger function {self.function_name}",
            lock_mode=LockMode.NONE,
            hazard_level=HazardLevel.BREAKING,
            retry_on_lock_timeout=False,
            idempotent_if_exists=self.if_exists,
        )
