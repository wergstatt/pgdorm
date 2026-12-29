"""Maintenance, partition, and comment migration operations."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OpContext,
    OperationDependency,
    PartitionSpec,
    TableRef,
    _OpBase,
    _raise_schema_lint,
    _TableOp,
    check_ident_length,
    dep,
    resolve_col_ref,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import HazardLevel, LockMode, PartitionStrategy
from pgdorm.model import PartitionBounds, TableInfo
from pgdorm.query._internal import CompiledDdl

type PartitionEntry = PartitionSpec | tuple[str, str | PartitionBounds]


@dataclass(frozen=True, kw_only=True, slots=True)
class ReindexIndex(_OpBase):
    """Rebuild an index (`REINDEX INDEX [CONCURRENTLY]`)."""

    op_kind: ClassVar[str] = "reindex_index"
    name: str
    schema: str | None = field(default=None, metadata={"omit_default": True})
    concurrently: bool = True

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        if not self.concurrently:
            return (
                MigrationHazard(
                    level=HazardLevel.LOCK_SENSITIVE,
                    code="blocking_reindex",
                    message=f"Blocking REINDEX INDEX '{self.name}' acquires SHARE lock",
                ),
            )
        return ()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.reindex_index(ctx.schema, self.name, concurrently=self.concurrently),
            f"Reindex {ctx.schema}.{self.name}",
            lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE if self.concurrently else LockMode.SHARE,
            hazard_level=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
            transactional=not self.concurrently,
            retry_on_lock_timeout=not self.concurrently,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RepackTable(_TableOp):
    """Online PG 19 `REPACK` table compaction."""

    op_kind: ClassVar[str] = "repack_table"
    concurrently: bool = True
    analyze: bool = False
    using_index: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        concurrently: bool = True,
        analyze: bool = False,
        using_index: str | None = None,
    ) -> None:
        set_fields(
            self,
            table=resolve_table_ref(table),
            concurrently=concurrently,
            analyze=analyze,
            using_index=using_index,
        )

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.repack_table(
            ctx.schema,
            ctx.table,
            concurrently=self.concurrently,
            analyze=self.analyze,
            using_index=self.using_index,
        )
        yield ctx.step(
            ddl,
            f"Repack table {ctx.table}",
            lock_mode=(
                LockMode.SHARE_UPDATE_EXCLUSIVE if self.concurrently else LockMode.ACCESS_EXCLUSIVE
            ),
            hazard_level=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
            transactional=False,
            retry_on_lock_timeout=False,
        )


def _extract_partition_strategy(table: TableRef) -> PartitionStrategy | str | None:
    if not isinstance(table, type):
        return None
    part_by = TableInfo.of(table).partition_by
    if part_by is None:
        _raise_schema_lint(
            f"CreatePartitions target '{table.__name__}' is not declared with `partition_by=`"
        )
    return part_by.strategy


def _coerce_partition_entry(
    entry: object, *, strategy: PartitionStrategy | str | None
) -> PartitionSpec:
    if isinstance(entry, PartitionSpec):
        return entry
    if isinstance(entry, tuple) and len(entry) == 2:
        pname, spec_val = entry
        if isinstance(spec_val, str):
            return PartitionSpec(name=str(pname), for_values=spec_val)
        return PartitionSpec.from_bounds(str(pname), spec_val, strategy=strategy)
    raise TypeError(
        "CreatePartitions `partitions` entries must be PartitionSpec or "
        f"(name, PartitionBounds) pairs, got {type(entry).__name__}"
    )


def _coerce_partitions_seq(
    partitions: Sequence[PartitionEntry], *, strategy: PartitionStrategy | str | None
) -> tuple[PartitionSpec, ...]:
    if isinstance(partitions, (str, bytes)) or not isinstance(partitions, Sequence):
        msg = f"CreatePartitions `partitions` expects a sequence, got {type(partitions).__name__}"
        raise TypeError(msg)
    coerced = [_coerce_partition_entry(entry, strategy=strategy) for entry in partitions]
    if not coerced:
        raise ValueError("CreatePartitions requires at least one partition specification")
    seen_names: set[str] = set()
    for part in coerced:
        if part.name in seen_names:
            raise ValueError(f"Duplicate partition name: {part.name!r}")
        seen_names.add(part.name)
    return tuple(coerced)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class CreatePartitions(_TableOp):
    """Create declarative child partitions for a partitioned parent table."""

    op_kind: ClassVar[str] = "create_partitions"
    partitions: tuple[PartitionSpec, ...]
    schema: str | None = field(default=None, metadata={"omit_default": True})
    if_not_exists: bool = True

    def __init__(
        self,
        *,
        table: TableRef,
        partitions: Sequence[PartitionEntry],
        schema: str | None = None,
        if_not_exists: bool = True,
    ) -> None:
        strategy = _extract_partition_strategy(table)
        if schema is not None and (not schema.strip() or "\x00" in schema):
            raise ValueError("CreatePartitions requires a non-empty schema name")
        set_fields(
            self,
            table=resolve_table_ref(table),
            partitions=_coerce_partitions_seq(partitions, strategy=strategy),
            schema=schema,
            if_not_exists=if_not_exists,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        return tuple(
            h for part in self.partitions for h in check_ident_length(part.name, table=self.table)
        )

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("partition", ctx.schema, ctx.table, p.name) for p in self.partitions})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        for part in self.partitions:
            if len(part.name.encode("utf-8")) > 63:
                raise ValueError(
                    f"Partition name {part.name!r} exceeds PostgreSQL's 63-byte identifier limit"
                )
            ddl = CompiledDdl.create_partition(
                ctx.schema,
                ctx.table,
                part.name,
                for_values=part.for_values,
                is_default=part.is_default,
                if_not_exists=self.if_not_exists,
            )
            yield ctx.step(
                ddl,
                f"Create partition {part.name} of {ctx.table}",
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                retry_on_lock_timeout=not ctx.is_new_table,
                idempotent_if_exists=self.if_not_exists,
            )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AnalyzeTable(_TableOp):
    """Run `ANALYZE` on a table."""

    op_kind: ClassVar[str] = "analyze_table"

    def __init__(self, *, table: TableRef) -> None:
        set_fields(self, table=resolve_table_ref(table))

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield ctx.step(
            CompiledDdl.analyze_table(ctx.schema, ctx.table),
            f"Analyze table {ctx.table}",
            lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetComment(_TableOp):
    """Set or clear a PostgreSQL `COMMENT ON TABLE` or `COMMENT ON COLUMN`."""

    op_kind: ClassVar[str] = "set_comment"
    comment: str | None
    column: str | None = None
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        comment: str | None,
        column: ColRef | None = None,
        schema: str | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        if comment is not None:
            if not comment:
                raise ValueError(
                    "SetComment does not allow empty string comment; use None to clear"
                )
            if "\x00" in comment:
                raise ValueError("SetComment cannot contain NUL bytes")
        resolved_col = None if column is None else resolve_col_ref(column, table_ref=tbl)
        set_fields(self, table=tbl, comment=comment, column=resolved_col, schema=schema)

    def _explicit_schema(self) -> str | None:
        return self.schema

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("table", ctx.schema, ctx.table)}
        if self.column is not None:
            deps.add(dep("col", ctx.schema, ctx.table, self.column))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        verb = "Clear" if self.comment is None else "Set"
        if self.column is not None:
            ddl = CompiledDdl.comment_on_column(ctx.schema, ctx.table, self.column, self.comment)
            desc = f"{verb} comment on {ctx.table}.{self.column}"
        else:
            ddl = CompiledDdl.comment_on_table(ctx.schema, ctx.table, self.comment)
            desc = f"{verb} comment on {ctx.table}"
        yield ctx.step(ddl, desc, lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE)
