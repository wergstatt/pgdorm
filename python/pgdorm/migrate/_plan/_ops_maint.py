"""Maintenance, partition, and comment migration operations."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from pgdorm.migrate._catalog import MigrationHazard, MigrationStep, QueryAction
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
from pgdorm.query._internal import CompiledDdl, compile_sync_identity_sequence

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


def _validate_opt_schema(value: str | None, label: str) -> None:
    if value is not None and (not value.strip() or "\x00" in value):
        raise ValueError(f"AttachPartition requires a non-empty {label} name")


def _resolve_attach_bounds(
    for_values: str | None, bounds: PartitionBounds | None, *, is_default: bool
) -> tuple[str | None, bool]:
    if bounds is not None:
        if for_values is not None or is_default:
            raise ValueError("Pass either `bounds=` or `for_values=`/`is_default=`, not both")
        if bounds.kind == "default":
            return None, True
        return bounds.values_sql, False
    if is_default and for_values is not None:
        raise ValueError("AttachPartition cannot specify both is_default=True and for_values")
    if not is_default and not (for_values and for_values.strip()):
        raise ValueError(
            "AttachPartition requires either `for_values=`, `bounds=`, or `is_default=True`"
        )
    return for_values, is_default


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AttachPartition(_TableOp):
    """Attach a standalone table as a child partition (`ALTER TABLE ... ATTACH PARTITION`)."""

    op_kind: ClassVar[str] = "attach_partition"
    partition: str
    for_values: str | None = field(default=None, metadata={"omit_default": True})
    is_default: bool = field(default=False, metadata={"omit_default": True})
    schema: str | None = field(default=None, metadata={"omit_default": True})
    part_schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        partition: TableRef,
        for_values: str | None = None,
        bounds: PartitionBounds | None = None,
        is_default: bool = False,
        schema: str | None = None,
        part_schema: str | None = None,
    ) -> None:
        eff_values, eff_default = _resolve_attach_bounds(for_values, bounds, is_default=is_default)
        _validate_opt_schema(schema, "schema")
        _validate_opt_schema(part_schema, "part_schema")
        part_ref = resolve_table_ref(partition)
        if "." in part_ref and part_schema is None:
            part_schema, part_ref = part_ref.split(".", 1)
        set_fields(
            self,
            table=resolve_table_ref(table),
            partition=part_ref,
            for_values=eff_values,
            is_default=eff_default,
            schema=schema,
            part_schema=part_schema,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        p_sch = self.part_schema or ctx.schema
        return frozenset({dep("table", ctx.schema, ctx.table), dep("table", p_sch, self.partition)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        ddl = CompiledDdl.attach_partition(
            ctx.schema,
            ctx.table,
            self.partition,
            for_values=self.for_values,
            is_default=self.is_default,
            part_schema=self.part_schema,
        )
        yield ctx.step(
            ddl,
            f"Attach partition {self.partition} to {ctx.table}",
            lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
            retry_on_lock_timeout=not ctx.is_new_table,
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SyncIdentitySequence(_TableOp):
    """Advance a table's identity sequence past `MAX(column)` of a source table."""

    op_kind: ClassVar[str] = "sync_identity_sequence"
    column: str
    source_table: str | None = field(default=None, metadata={"omit_default": True})
    schema: str | None = field(default=None, metadata={"omit_default": True})

    def __init__(
        self,
        *,
        table: TableRef,
        column: ColRef,
        source_table: TableRef | None = None,
        schema: str | None = None,
    ) -> None:
        tbl = resolve_table_ref(table)
        src = resolve_table_ref(source_table) if source_table is not None else None
        set_fields(
            self,
            table=tbl,
            column=resolve_col_ref(column, table_ref=tbl),
            source_table=src,
            schema=schema,
        )

    def _explicit_schema(self) -> str | None:
        return self.schema

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        deps = {dep("table", ctx.schema, ctx.table), dep("col", ctx.schema, ctx.table, self.column)}
        if self.source_table is not None:
            src_sch, src_tbl = (
                self.source_table.split(".", 1)
                if "." in self.source_table
                else (ctx.schema, self.source_table)
            )
            deps.add(dep("table", src_sch, src_tbl))
        return frozenset(deps)

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        src_sch: str | None = ctx.schema
        src_tbl = ctx.table
        if self.source_table is not None:
            if "." in self.source_table:
                src_sch, src_tbl = self.source_table.split(".", 1)
            else:
                src_tbl = self.source_table
        cq = compile_sync_identity_sequence(
            ctx.schema,
            ctx.table,
            self.column,
            source_schema=src_sch,
            source_table=src_tbl,
        )
        yield ctx.step(
            QueryAction(query=cq),
            f"Sync identity sequence on {ctx.table}.{self.column} from {src_tbl}",
            lock_mode=LockMode.ACCESS_SHARE,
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
