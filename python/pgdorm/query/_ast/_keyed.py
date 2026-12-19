from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pgdorm._pgdorm import RustCompiledQuery
from pgdorm.enums import PoolMode
from pgdorm.model import QueryBuildError, Table
from pgdorm.query._ast._compose import (
    SetOpBase,
    WithQuery,
    WriteWithQuery,
)
from pgdorm.query._ast._dml_delete_merge import (
    Delete,
    Merge,
    Truncate,
    delete,
)
from pgdorm.query._ast._dml_insert_update import (
    Insert,
    InsertMany,
    Update,
)
from pgdorm.query._ast._dml_insert_update import insert as build_insert
from pgdorm.query._ast._insert_select import InsertFromSelect
from pgdorm.query._ast._select import Select
from pgdorm.query._clauses import (
    Executable,
    Returning,
    validate_temp_table_for_pool_mode,
)

type KeyedSeed = Select[object] | SetOpBase | WithQuery[object] | Executable[object]
type KeyedStepResult = Executable[object] | Sequence[Executable[object]]
type KeyedStepInput[T: Table] = Callable[[type[T]], KeyedStepResult] | KeyedStepResult

_DML_TARGET_CLASSES = (Insert, InsertFromSelect, InsertMany, Update, Delete, Merge, Truncate)


def target_table_of(stmt: Executable[object]) -> type[Table] | None:
    """Return the target `Table` mutated by `stmt`, or `None` for read-only statements."""
    inner: object = stmt
    if isinstance(inner, Returning):
        inner = inner._stmt
    if isinstance(inner, WriteWithQuery):
        inner = inner._main
    if isinstance(inner, _DML_TARGET_CLASSES):
        return inner._table
    return None


def validate_keyed_state_table(table: type[Table], pool_mode: PoolMode) -> None:
    """Validate that `table` is a keyed `pg_temp` table safe for `pool_mode`."""
    if not (isinstance(table, type) and issubclass(table, Table)) or table.__pg_abstract__:
        raise QueryBuildError("iterate_keyed() requires a concrete pg.Table subclass")
    validate_temp_table_for_pool_mode(table, pool_mode, context="iterate_keyed()", kind="state")
    if not any(c.primary_key for c in table.__pg_columns__.values()):
        raise QueryBuildError(
            f"{table.__name__} must declare at least one `pg.pk()` column for iterate_keyed() "
            "(the USING KEY columns)"
        )


def _normalize_seed[T: Table](
    state_table: type[T], seed: KeyedSeed | None
) -> Executable[object] | None:
    if seed is None:
        return None
    if isinstance(seed, (Select, SetOpBase, WithQuery)):
        return build_insert(state_table).from_select(seed)
    if isinstance(seed, Executable):
        target = target_table_of(seed)
        if target is not state_table:
            raise QueryBuildError(
                f"iterate_keyed() seed statement must target {state_table.__name__}, "
                f"got {target.__name__ if target is not None else type(seed).__name__}"
            )
        return seed
    raise QueryBuildError(
        f"iterate_keyed() seed must be a Select, SetOp, WithQuery, DML Executable, or None; "
        f"got {type(seed).__name__}"
    )


def _normalize_step_stmts[T: Table](
    state_table: type[T], step: KeyedStepInput[T]
) -> tuple[tuple[Executable[object], ...], tuple[int, ...]]:
    raw = step(state_table) if callable(step) else step
    if isinstance(raw, Executable):
        stmts: tuple[Executable[object], ...] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        stmts = tuple(raw)
    else:
        raise QueryBuildError(
            f"iterate_keyed() step must return an Executable or sequence of Executables, "
            f"got {type(raw).__name__}"
        )
    if not stmts:
        raise QueryBuildError("iterate_keyed() step must contain at least one statement")
    for s in stmts:
        if not isinstance(s, Executable):
            raise QueryBuildError(
                f"iterate_keyed() step entries must be Executable, got {type(s).__name__}"
            )
    tracked = tuple(idx for idx, s in enumerate(stmts) if target_table_of(s) is state_table)
    if not tracked:
        raise QueryBuildError(
            f"iterate_keyed() step must contain at least one DML statement targeting "
            f"{state_table.__name__} so convergence can be detected via rows_affected == 0"
        )
    return stmts, tracked


@dataclass(frozen=True, kw_only=True, slots=True)
class KeyedFixpointPlan[T: Table]:
    """Compiled pure-SQL plan for `Transaction.iterate_keyed()` (`USING KEY` fixpoint)."""

    state_table: type[T]
    ddl: tuple[RustCompiledQuery, ...]
    reset_stmt: Executable[object] | None
    seed_stmt: Executable[object] | None
    step_stmts: tuple[Executable[object], ...]
    tracked_indices: tuple[int, ...]


def build_keyed_fixpoint_plan[T: Table](
    state_table: type[T],
    *,
    seed: KeyedSeed | None = None,
    step: KeyedStepInput[T],
    pool_mode: PoolMode = PoolMode.DIRECT,
    create_ddl: bool = True,
    reset_existing: bool = False,
) -> KeyedFixpointPlan[T]:
    """Validate and build a pure-SQL keyed fixpoint plan over a keyed `pg_temp` table."""
    validate_keyed_state_table(state_table, pool_mode)
    ddl = tuple(RustCompiledQuery.compile_temp_ddl(state_table._to_ir_spec())) if create_ddl else ()
    reset_stmt = (
        delete(state_table).allow_full_table(reason="reset pg_temp keyed fixpoint state table")
        if reset_existing
        else None
    )
    seed_stmt = _normalize_seed(state_table, seed)
    step_stmts, tracked = _normalize_step_stmts(state_table, step)
    return KeyedFixpointPlan(
        state_table=state_table,
        ddl=ddl,
        reset_stmt=reset_stmt,
        seed_stmt=seed_stmt,
        step_stmts=step_stmts,
        tracked_indices=tracked,
    )
