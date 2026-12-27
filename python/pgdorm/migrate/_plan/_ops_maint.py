"""Maintenance, partition, and comment migration operations."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from pgdorm.migrate._catalog import DdlAction, MigrationHazard, MigrationStep, SchemaSnapshot
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    PartitionSpec,
    TableRef,
    _raise_schema_lint,
    check_ident_length,
    ddl_obj,
    dep,
    format_ident,
    qual_table,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import HazardLevel, LockMode, PartitionStrategy
from pgdorm.model import PartitionBounds, TableInfo
from pgdorm.query._internal import CompiledDdl

type PartitionEntry = PartitionSpec | tuple[str, str | PartitionBounds]


@dataclass(frozen=True, kw_only=True, slots=True)
class ReindexIndex:
    """Rebuild an index (`REINDEX INDEX [CONCURRENTLY]`)."""

    op_kind: ClassVar[str] = "reindex_index"
    name: str
    schema: str | None = None
    concurrently: bool = True

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if not self.concurrently:
            return (
                MigrationHazard(
                    level=HazardLevel.LOCK_SENSITIVE,
                    code="blocking_reindex",
                    message=f"Blocking REINDEX INDEX '{self.name}' acquires SHARE lock",
                ),
            )
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

    def compile_steps(
        self,
        default_schema: str,
        *,
        online: bool = True,
        is_new_table: bool = False,
        current: SchemaSnapshot | None = None,
        target: SchemaSnapshot | None = None,
    ) -> tuple[MigrationStep, ...]:
        del online, is_new_table, current, target
        sch = self.schema or default_schema
        ddl = CompiledDdl.reindex_index(sch, self.name, concurrently=self.concurrently)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Reindex {sch}.{self.name}",
                action=DdlAction(ddl=ddl),
                lock_mode=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE if self.concurrently else LockMode.SHARE
                ),
                hazard_level=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
                transactional=not self.concurrently,
                retry_on_lock_timeout=not self.concurrently,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RepackTable:
    """Online PG 19 `REPACK` table compaction."""

    op_kind: ClassVar[str] = "repack_table"
    table: str
    concurrently: bool = True
    analyze: bool = False
    using_index: str | None = None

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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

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
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.repack_table(
            sch,
            bare,
            concurrently=self.concurrently,
            analyze=self.analyze,
            using_index=self.using_index,
        )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Repack table {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=(
                    LockMode.SHARE_UPDATE_EXCLUSIVE
                    if self.concurrently
                    else LockMode.ACCESS_EXCLUSIVE
                ),
                hazard_level=HazardLevel.SAFE if self.concurrently else HazardLevel.LOCK_SENSITIVE,
                transactional=False,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            ),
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
class CreatePartitions:
    """Create declarative child partitions for a partitioned parent table."""

    op_kind: ClassVar[str] = "create_partitions"
    table: str
    partitions: tuple[PartitionSpec, ...]
    schema: str | None = None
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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return tuple(
            h for part in self.partitions for h in check_ident_length(part.name, table=self.table)
        )

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("partition", sch, bare, p.name) for p in self.partitions})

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
        del online
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        steps: list[MigrationStep] = []
        for part in self.partitions:
            if len(part.name.encode("utf-8")) > 63:
                raise ValueError(
                    f"Partition name {part.name!r} exceeds PostgreSQL's 63-byte identifier limit"
                )
            ddl = CompiledDdl.create_partition(
                sch,
                bare,
                part.name,
                for_values=part.for_values,
                is_default=part.is_default,
                if_not_exists=self.if_not_exists,
            )
            steps.append(
                MigrationStep(
                    op_kind=self.op_kind,
                    description=f"Create partition {part.name} of {bare}",
                    action=DdlAction(ddl=ddl),
                    lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                    hazard_level=HazardLevel.SAFE,
                    transactional=True,
                    retry_on_lock_timeout=not is_new_table,
                    idempotent_if_exists=self.if_not_exists,
                    target_table=self.table,
                    target_schema=sch,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class AnalyzeTable:
    """Run `ANALYZE` on a table."""

    op_kind: ClassVar[str] = "analyze_table"
    table: str

    def __init__(self, *, table: TableRef) -> None:
        set_fields(self, table=resolve_table_ref(table))

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del default_schema, known_cols_by_table
        return frozenset()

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
        sch, bare = resolve_op_target(self.table, default_schema, current=current, target=target)
        ddl = CompiledDdl.analyze_table(sch, bare)
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Analyze table {bare}",
                action=DdlAction(ddl=ddl),
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SetComment:
    """Set or clear a PostgreSQL `COMMENT ON TABLE` or `COMMENT ON COLUMN`."""

    op_kind: ClassVar[str] = "set_comment"
    table: str
    comment: str | None
    column: str | None = None
    schema: str | None = None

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

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        del default_schema, current
        return frozenset()

    def requires(
        self, default_schema: str, *, known_cols_by_table: dict[str, set[str]]
    ) -> frozenset[OperationDependency]:
        del known_cols_by_table
        sch, bare = resolve_op_target(self.table, default_schema, explicit_schema=self.schema)
        deps = {dep("table", sch, bare)}
        if self.column is not None:
            deps.add(dep("col", sch, bare, self.column))
        return frozenset(deps)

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
        lit_val = "NULL" if self.comment is None else "'" + self.comment.replace("'", "''") + "'"
        verb = "Clear" if self.comment is None else "Set"
        if self.column is not None:
            target_sql = f"{qual_table(sch, bare)}.{format_ident(self.column)}"
            sql = f"COMMENT ON COLUMN {target_sql} IS {lit_val}"
            desc = f"{verb} comment on {bare}.{self.column}"
        else:
            sql = f"COMMENT ON TABLE {qual_table(sch, bare)} IS {lit_val}"
            desc = f"{verb} comment on {bare}"
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=desc,
                action=DdlAction(ddl=ddl_obj(sql)),
                lock_mode=LockMode.SHARE_UPDATE_EXCLUSIVE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=True,
                target_table=self.table,
                target_schema=sch,
            ),
        )
