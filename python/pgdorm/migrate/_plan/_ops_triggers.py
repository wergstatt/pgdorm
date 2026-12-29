"""Model-driven append-only immutability trigger migration operation (`SetAppendOnly`)."""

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
from pgdorm.query._internal import (
    APPEND_ONLY_FUNCTION_NAME,
    CompiledDdl,
    append_only_row_trigger_name,
    append_only_truncate_trigger_name,
)


def append_only_enable_steps(
    ctx: OpContext,
    *,
    is_new_table: bool,
    op_kind: str | None = None,
) -> Iterator[MigrationStep]:
    """Yield canonical DDL steps installing the append-only function, row, and truncate triggers."""
    lock_hazard = HazardLevel.SAFE if is_new_table else HazardLevel.LOCK_SENSITIVE
    retry = not is_new_table
    yield ctx.step(
        CompiledDdl.create_append_only_function(ctx.schema),
        f"Create append-only trigger function {APPEND_ONLY_FUNCTION_NAME}",
        op_kind=op_kind,
        lock_mode=LockMode.NONE,
        retry_on_lock_timeout=False,
    )
    row_trg = append_only_row_trigger_name(ctx.table)
    yield ctx.step(
        CompiledDdl.create_append_only_trigger(ctx.schema, ctx.table),
        f"Create append-only row trigger {row_trg} on {ctx.table}",
        op_kind=op_kind,
        lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
        hazard_level=lock_hazard,
        retry_on_lock_timeout=retry,
    )
    trunc_trg = append_only_truncate_trigger_name(ctx.table)
    yield ctx.step(
        CompiledDdl.create_append_only_truncate_trigger(ctx.schema, ctx.table),
        f"Create append-only truncate trigger {trunc_trg} on {ctx.table}",
        op_kind=op_kind,
        lock_mode=LockMode.SHARE_ROW_EXCLUSIVE,
        hazard_level=lock_hazard,
        retry_on_lock_timeout=retry,
    )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetAppendOnly(_TableOp):
    """Enable or disable append-only immutability triggers (`UPDATE`, `DELETE`, `TRUNCATE`)."""

    op_kind: ClassVar[str] = "set_append_only"
    enabled: bool = True
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        enabled: bool = True,
        schema: str | None = None,
    ) -> None:
        if not isinstance(enabled, bool):
            raise TypeError(f"SetAppendOnly `enabled` must be a bool, got {enabled!r}")
        if schema is not None and (not schema.strip() or "\x00" in schema):
            raise ValueError("SetAppendOnly requires a non-empty schema name")
        set_fields(self, table=resolve_table_ref(table), enabled=enabled, schema=schema)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if self.enabled:
            bare = self.table.split(".", 1)[-1]
            return (
                *check_ident_length(append_only_row_trigger_name(bare), table=self.table),
                *check_ident_length(append_only_truncate_trigger_name(bare), table=self.table),
            )
        return (
            MigrationHazard(
                level=HazardLevel.BREAKING,
                code="disable_append_only",
                message=f"Disabling append-only triggers on '{self.table}' allows row mutation",
                table=self.table,
            ),
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        state = DependencyState.PRESENT if self.enabled else DependencyState.ABSENT
        return frozenset({dep("append_only", ctx.schema, ctx.table, "", state)})

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("table", ctx.schema, ctx.table)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if self.enabled:
            yield from append_only_enable_steps(ctx, is_new_table=ctx.is_new_table)
            return
        row_trg = append_only_row_trigger_name(ctx.table)
        trunc_trg = append_only_truncate_trigger_name(ctx.table)
        yield ctx.step(
            CompiledDdl.drop_append_only_trigger(ctx.schema, ctx.table, if_exists=True),
            f"Drop append-only row trigger {row_trg} on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
            idempotent_if_exists=True,
        )
        yield ctx.step(
            CompiledDdl.drop_append_only_truncate_trigger(ctx.schema, ctx.table, if_exists=True),
            f"Drop append-only truncate trigger {trunc_trg} on {ctx.table}",
            hazard_level=HazardLevel.BREAKING,
            idempotent_if_exists=True,
        )
