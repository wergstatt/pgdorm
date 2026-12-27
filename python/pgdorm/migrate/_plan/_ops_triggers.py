"""Append-only immutability trigger migration operations."""

from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    OperationDependency,
    TableRef,
    check_ident_length,
    dep,
    resolve_op_target,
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
class CreateAppendOnlyTrigger:
    """Create a BEFORE UPDATE OR DELETE trigger enforcing append-only immutability."""

    op_kind: ClassVar[str] = "create_append_only_trigger"
    table: str
    schema: str | None = None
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            *check_ident_length(self.name, table=self.table),
            *check_ident_length(self.function_name, table=self.table),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("append_only_trigger", sch, bare, self.name)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        return frozenset(
            {
                dep("table", sch, bare),
                dep("append_only_trigger", sch, bare, self.name, DependencyState.ABSENT),
            }
        )

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        fn_ddl = CompiledDdl.create_append_only_function(
            sch,
            function_name=self.function_name,
            message=self.message or f"table {bare} is append-only",
        )
        trg_ddl = CompiledDdl.create_append_only_trigger(
            sch, bare, trigger_name=self.name, function_name=self.function_name
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create append-only trigger function {self.function_name}",
                action=DdlAction(ddl=fn_ddl),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Create append-only trigger {self.name} on {bare}",
                action=DdlAction(ddl=trg_ddl),
                lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE if is_new_table else HazardLevel.LOCK_SENSITIVE,
                transactional=True,
                retry_on_lock_timeout=not is_new_table,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class DropAppendOnlyTrigger:
    """Drop an append-only trigger (and optional trigger function)."""

    op_kind: ClassVar[str] = "drop_append_only_trigger"
    table: str
    schema: str | None = None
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="drop_append_only_trigger",
                message=f"Dropping append-only trigger on '{self.table}' allows row mutation",
                table=self.table,
            ),
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("append_only_trigger", sch, bare, self.name, DependencyState.ABSENT)})

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        return frozenset({dep("table", sch, bare)})

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop append-only trigger {self.name} on {bare}",
                action=DdlAction(
                    ddl=CompiledDdl.drop_append_only_trigger(
                        sch, bare, trigger_name=self.name, if_exists=self.if_exists
                    )
                ),
                lock_mode=LockMode.ACCESS_EXCLUSIVE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=True,
                idempotent_if_exists=self.if_exists,
                target_table=self.table,
                target_schema=sch,
            ),
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Drop trigger function {self.function_name}",
                action=DdlAction(
                    ddl=CompiledDdl.drop_function(sch, self.function_name, if_exists=self.if_exists)
                ),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.BREAKING,
                transactional=True,
                retry_on_lock_timeout=False,
                idempotent_if_exists=self.if_exists,
                target_table=self.table,
                target_schema=sch,
            ),
        )
