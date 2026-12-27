"""Partition DDL and keyed-fixpoint (`iterate_keyed`) plan compilation helpers."""

from collections.abc import Sequence

from pgdorm.enums import OnCommit, PoolMode
from pgdorm.model import PartitionBounds, QueryBuildError, Table, TableMeta
from pgdorm.query._ast import (
    Executable,
    KeyedSeed,
    KeyedStepInput,
    Select,
    insert,
    is_concrete_table,
    truncate,
    unwrap_table_cls,
)
from pgdorm.query._clauses import raise_value_error
from pgdorm.query._compile._compile import target_table_of
from pgdorm.query._compile._compiled import KeyedFixpointPlan
from pgdorm.query._compile._ddl import CompiledDdl


def resolve_partition_target(
    target: str | type[Table], default_schema: str | None
) -> tuple[str | None, str]:
    """Resolve a partition name or Table class into `(schema, table_name)`."""
    if is_concrete_table(target):
        tbl = unwrap_table_cls(target)
        return (
            getattr(tbl, "__pg_schema__", None) or default_schema,
            str(getattr(tbl, "__pg_table__", tbl.__name__.lower())),
        )
    if not isinstance(target, str) or not target.strip():
        raise QueryBuildError(f"Invalid partition target: {target!r}")
    if "." in target:
        sc, nm = target.split(".", 1)
        return sc.strip(), nm.strip()
    return default_schema, target.strip()


def compile_create_partition(
    parent: type[Table],
    *,
    name: str,
    bounds: PartitionBounds,
    if_not_exists: bool = True,
) -> CompiledDdl:
    """Compile `CREATE TABLE [IF NOT EXISTS] <part> PARTITION OF <parent> ...`."""
    if not isinstance(bounds, PartitionBounds):
        raise QueryBuildError(f"bounds= must be a PartitionBounds, got {type(bounds).__name__}")
    part_by = getattr(parent, "__pg_partition_by__", None)
    strategy = str(getattr(part_by, "strategy", "")) if part_by is not None else None
    for_values, is_default = bounds.to_sql(expected_strategy=strategy)
    p_schema = getattr(parent, "__pg_schema__", None)
    p_table = str(getattr(parent, "__pg_table__", parent.__name__.lower()))
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.create_partition(
        p_schema,
        p_table,
        part_name,
        for_values=for_values,
        is_default=is_default,
        if_not_exists=if_not_exists,
        part_schema=part_schema,
    )


def compile_create_partitions(
    parent: type[Table],
    specs: Sequence[tuple[str, PartitionBounds]],
    *,
    if_not_exists: bool = True,
) -> list[CompiledDdl]:
    """Compile a batch of `CREATE TABLE ... PARTITION OF ...` DDL statements."""
    return [
        compile_create_partition(parent, name=nm, bounds=b, if_not_exists=if_not_exists)
        for nm, b in specs
    ]


def compile_attach_partition(
    parent: type[Table],
    name: str | type[Table],
    *,
    bounds: PartitionBounds,
) -> CompiledDdl:
    """Compile `ALTER TABLE <parent> ATTACH PARTITION <part> ...`."""
    if not isinstance(bounds, PartitionBounds):
        raise QueryBuildError(f"bounds= must be a PartitionBounds, got {type(bounds).__name__}")
    part_by = getattr(parent, "__pg_partition_by__", None)
    strategy = str(getattr(part_by, "strategy", "")) if part_by is not None else None
    for_values, is_default = bounds.to_sql(expected_strategy=strategy)
    p_schema = getattr(parent, "__pg_schema__", None)
    p_table = str(getattr(parent, "__pg_table__", parent.__name__.lower()))
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.attach_partition(
        p_schema,
        p_table,
        part_name,
        for_values=for_values,
        is_default=is_default,
        part_schema=part_schema,
    )


def compile_detach_partition(
    parent: type[Table],
    name: str | type[Table],
    *,
    concurrently: bool = False,
    finalize: bool = False,
) -> CompiledDdl:
    """Compile `ALTER TABLE <parent> DETACH PARTITION <part> [CONCURRENTLY|FINALIZE]`."""
    if concurrently and finalize:
        raise_value_error(
            "compile_detach_partition() cannot combine concurrently=True and finalize=True"
        )
    p_schema = getattr(parent, "__pg_schema__", None)
    p_table = str(getattr(parent, "__pg_table__", parent.__name__.lower()))
    part_schema, part_name = resolve_partition_target(name, p_schema)
    return CompiledDdl.detach_partition(
        p_schema,
        p_table,
        part_name,
        concurrently=concurrently,
        finalize=finalize,
        part_schema=part_schema,
    )


def validate_keyed_state_table(state_table: type[Table], pool_mode: PoolMode) -> None:
    """Validate that `state_table` is a concrete temp Table with `pg.pk()`."""
    if (
        not isinstance(state_table, TableMeta)
        or state_table is Table
        or getattr(state_table, "__pg_abstract__", False)
    ):
        raise QueryBuildError(
            f"iterate_keyed() state_table must be a concrete pg.Table subclass, got {state_table!r}"
        )
    temp_mode = getattr(state_table, "__pg_temp_mode__", None)
    if temp_mode is None:
        raise QueryBuildError(
            f"iterate_keyed() state_table '{state_table.__name__}' must be temp=OnCommit.*"
        )
    if pool_mode is PoolMode.TRANSACTION and temp_mode is not OnCommit.DROP:
        raise QueryBuildError(
            f"iterate_keyed() under PoolMode.TRANSACTION requires temp=OnCommit.DROP "
            f"on '{state_table.__name__}'"
        )
    if not getattr(state_table, "__pg_pk_order__", ()):
        raise QueryBuildError(
            f"iterate_keyed() state_table '{state_table.__name__}' requires a pg.pk() primary key"
        )


def build_keyed_fixpoint_plan[T: Table](
    state_table: type[T],
    *,
    seed: KeyedSeed = None,
    step: KeyedStepInput[T],
    create_ddl: bool = True,
    reset_existing: bool = False,
    pool_mode: PoolMode = PoolMode.DIRECT,
) -> KeyedFixpointPlan:
    """Build a validated `KeyedFixpointPlan` for `iterate_keyed(...)`."""
    validate_keyed_state_table(state_table, pool_mode)
    ddls: tuple[CompiledDdl, ...] = (
        tuple(CompiledDdl.create_table_from_ir(state_table._to_ir_spec(), if_not_exists=True))
        if create_ddl
        else ()
    )
    reset_stmt = truncate(state_table) if reset_existing else None
    seed_stmt = _normalize_keyed_seed(state_table, seed)
    step_stmts = _normalize_keyed_steps(state_table, step)
    tracked = tuple(idx for idx, st in enumerate(step_stmts) if target_table_of(st) is state_table)
    if not tracked:
        raise QueryBuildError(
            f"iterate_keyed() step must contain at least one DML statement targeting "
            f"{state_table.__name__}"
        )
    return KeyedFixpointPlan(
        state_table=state_table,
        ddl=ddls,
        reset_stmt=reset_stmt,
        seed_stmt=seed_stmt,
        step_stmts=step_stmts,
        tracked_indices=tracked,
    )


def _normalize_keyed_seed(state_table: type[Table], seed: KeyedSeed) -> Executable[object] | None:
    if seed is None:
        return None
    if isinstance(seed, Select):
        return insert(state_table).from_select(seed)
    if isinstance(seed, Executable):
        if target_table_of(seed) is not state_table:
            raise QueryBuildError(
                f"iterate_keyed() seed statement must target {state_table.__name__}"
            )
        return seed
    raise QueryBuildError(
        f"iterate_keyed() seed must be a Select or DML Executable, got {type(seed).__name__}"
    )


def _normalize_keyed_steps[T: Table](
    state_table: type[T], step: KeyedStepInput[T]
) -> tuple[Executable[object], ...]:
    raw = step(state_table) if callable(step) else step
    if isinstance(raw, Executable):
        return (raw,)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        if not raw:
            raise QueryBuildError("iterate_keyed() step requires at least one statement")
        out: list[Executable[object]] = []
        for item in raw:
            if not isinstance(item, Executable):
                raise QueryBuildError(
                    f"Every iterate_keyed() step item must be Executable, got {type(item).__name__}"
                )
            out.append(item)
        return tuple(out)
    raise QueryBuildError("iterate_keyed() step expects an Executable or sequence of Executables")
