"""DDL and TypeTable seed helpers shared by `query/_compile` and `runtime/`."""

from collections.abc import Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import RustCompiledDdl, RustCompiledQuery
from pgdorm.model import AnyTable, PartitionBounds, QueryBuildError, Table


def resolve_schema(tbl: AnyTable, search_path: str | None) -> str | None:
    return "pg_temp" if tbl.__pg_temp_mode__ is not None else (tbl.__pg_schema__ or search_path)


def compile_type_table_seed(
    tbl: AnyTable, *, search_path: str | None = None
) -> tuple[str, RustCompiledQuery]:
    pk_name = f"{tbl.__pg_table__}_id"
    compiled = RustCompiledQuery.compile_type_table_seed(
        tbl.__pg_schema__ or search_path,
        tbl.__pg_table__,
        pk_name,
        tbl.__pg_columns__[pk_name].rust_pg_type,
        list(tbl.__pg_type_seeds__),
    )
    return compiled.sql, compiled


@dataclass(frozen=True, kw_only=True, slots=True)
class AttachPartitionDdlSpec:
    schema: str | None
    parent: str
    partition_schema: str | None
    partition: str
    for_values: str | None
    is_default: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class DetachPartitionDdlSpec:
    schema: str | None
    parent: str
    partition_schema: str | None
    partition: str
    concurrently: bool
    finalize: bool


def _resolve_partition_bounds(
    parent: type[Table], bounds: PartitionBounds
) -> tuple[str | None, bool]:
    if not isinstance(bounds, PartitionBounds):
        raise QueryBuildError(
            f"partition bounds must be a PartitionBounds instance, got {type(bounds).__name__}"
        )
    parent_part = parent.__pg_partition_by__
    expected = parent_part.strategy if parent_part is not None else None
    return bounds.to_sql(expected_strategy=expected)


def resolve_partition_target(
    partition: type[Table] | str, default_schema: str | None
) -> tuple[str | None, str]:
    if isinstance(partition, str):
        if "." in partition:
            p_schema, p_name = partition.split(".", 1)
            return p_schema, p_name
        return default_schema, partition
    return partition.__pg_schema__ or default_schema, partition.__pg_table__


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    bounds: PartitionBounds,
    if_not_exists: bool = True,
    search_path: str | None = None,
) -> RustCompiledDdl:
    eff_values, eff_default = _resolve_partition_bounds(parent, bounds)
    return RustCompiledDdl.create_partition(
        parent.__pg_schema__ or search_path,
        parent.__pg_table__,
        name,
        for_values=eff_values,
        is_default=eff_default,
        if_not_exists=if_not_exists,
    )


def compile_create_partitions(
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    if_not_exists: bool = True,
    search_path: str | None = None,
) -> list[RustCompiledDdl]:
    """Compile a batch of `CREATE TABLE ... PARTITION OF` statements sharing `parent`."""
    return [
        compile_create_partition(
            parent,
            name=name,
            bounds=bounds,
            if_not_exists=if_not_exists,
            search_path=search_path,
        )
        for name, bounds in specs
    ]


def compile_attach_partition(
    parent: type[Table],
    partition: type[Table] | str,
    *,
    bounds: PartitionBounds,
    search_path: str | None = None,
) -> RustCompiledDdl:
    eff_values, eff_default = _resolve_partition_bounds(parent, bounds)
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = resolve_partition_target(partition, parent_schema)
    return RustCompiledDdl.attach_partition(
        AttachPartitionDdlSpec(
            schema=parent_schema,
            parent=parent.__pg_table__,
            partition_schema=part_schema,
            partition=part_name,
            for_values=eff_values,
            is_default=eff_default,
        )
    )


def compile_detach_partition(
    parent: type[Table],
    partition: type[Table] | str,
    *,
    concurrently: bool = True,
    finalize: bool = False,
    search_path: str | None = None,
) -> RustCompiledDdl:
    parent_schema = parent.__pg_schema__ or search_path
    part_schema, part_name = resolve_partition_target(partition, parent_schema)
    return RustCompiledDdl.detach_partition(
        DetachPartitionDdlSpec(
            schema=parent_schema,
            parent=parent.__pg_table__,
            partition_schema=part_schema,
            partition=part_name,
            concurrently=concurrently,
            finalize=finalize,
        )
    )
