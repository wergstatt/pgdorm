"""Single-step execution, transactional step grouping, and migration hazard enforcement."""

from collections.abc import Awaitable, Callable
from typing import assert_never
from typing import cast as typing_cast

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    DdlAction,
    HazardLevel,
    MigrationError,
    MigrationStep,
    PgClass,
    PgIndex,
    PgNamespace,
    PythonAction,
    QueryAction,
    UnsafeMigrationError,
)
from pgdorm.migrate._exec._batch import (
    SKIPPED_NN_CONSTRAINTS,
    parse_add_nn_nv,
    parse_validate_con,
    run_idempotent_create_role,
    run_idempotent_not_null,
)
from pgdorm.migrate._plan import MigrationPlan
from pgdorm.query import select
from pgdorm.runtime import Pool, Transaction

type StepGroup = tuple[bool, list[tuple[int, MigrationStep]]]


async def _drop_invalid_concurrent_index(
    conn: Pool | Transaction,
    schema: str,
    index_name: str,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Drop a leftover `INVALID` index before `CREATE INDEX CONCURRENTLY IF NOT EXISTS`."""
    if known_invalid_indexes is not None and (schema, index_name) not in known_invalid_indexes:
        return
    row = await conn.one_or_none(
        select(PgIndex)
        .columns(PgIndex.indisvalid)
        .join(PgClass, via=PgIndex.indexrelid)
        .join(PgNamespace)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == index_name))
    )
    if row is not None and not row[0]:
        await conn._execute_ddl(RustCompiledDdl.drop_index(schema, index_name, concurrently=True))


async def _execute_ddl_step(
    conn: Pool | Transaction,
    step: MigrationStep,
    action: DdlAction,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    if action.concurrent_index is not None:
        await _drop_invalid_concurrent_index(
            conn, *action.concurrent_index, known_invalid_indexes=known_invalid_indexes
        )
    skipped = SKIPPED_NN_CONSTRAINTS.get()
    if (
        skipped
        and step.op_kind == "validate_constraint"
        and (parsed_val := parse_validate_con(action.ddl.sql)) is not None
        and parsed_val in skipped
    ):
        return
    if step.op_kind == "create_role":
        await run_idempotent_create_role(conn, action.ddl)
        return
    if step.op_kind == "set_not_null" and (parsed := parse_add_nn_nv(action.ddl.sql)) is not None:
        await run_idempotent_not_null(conn, action.ddl, parsed)
        return
    await conn._execute_ddl(action.ddl)


async def execute_step(
    conn: Pool | Transaction,
    step: MigrationStep,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Execute one compiler-produced `MigrationStep` (sealed Rust DDL, binary query, or Python)."""
    match step.action:
        case DdlAction() as action:
            await _execute_ddl_step(conn, step, action, known_invalid_indexes=known_invalid_indexes)
        case QueryAction(query=q):
            await conn._execute_compiled(q)
        case PythonAction(fn=fn, atomic=atomic):
            if not atomic:
                if not isinstance(conn, Pool):
                    raise MigrationError(
                        "RunPython(atomic=False) requires a Pool and cannot run inside Transaction"
                    )
                # typing-boundary: atomic=False dispatches Pool to PythonMigrationFn
                pool_fn = typing_cast(Callable[[Pool], Awaitable[None]], fn)
                await pool_fn(conn)
                return
            # typing-boundary: atomic=True dispatches Transaction to PythonMigrationFn
            tx_fn = typing_cast(Callable[[Transaction], Awaitable[None]], fn)
            if isinstance(conn, Transaction):
                await tx_fn(conn)
            else:
                async with conn.transaction() as tx:
                    await tx_fn(tx)
        case _:
            assert_never(step.action)


def _flush_segment(
    groups: list[StepGroup],
    seg_tx: list[tuple[int, MigrationStep]],
    seg_post: list[StepGroup],
) -> None:
    if seg_tx:
        groups.append((True, list(seg_tx)))
        seg_tx.clear()
    if seg_post:
        groups.extend(seg_post)
        seg_post.clear()


_STRUCTURAL_BARRIERS = frozenset(
    {
        "drop_table",
        "drop_column",
        "rename_table",
        "rename_column",
        "alter_column_type",
        "drop_schema",
    }
)
_POST_UNIQUE_BARRIERS = (
    frozenset({"add_foreign_key", "rename_constraint", "drop_constraint"}) | _STRUCTURAL_BARRIERS
)
_POST_CREATE_INDEX_BARRIERS = frozenset({"rename_index"}) | _STRUCTURAL_BARRIERS
_POST_VALIDATE_BARRIERS = (
    frozenset({"drop_constraint", "rename_constraint", "alter_constraint_enforced"})
    | _STRUCTURAL_BARRIERS
)


def _needs_post_flush(post_kinds: set[str], op_kind: str) -> bool:
    if "drop_index" in post_kinds:
        return True
    if "add_unique" in post_kinds and op_kind in _POST_UNIQUE_BARRIERS:
        return True
    if "create_index" in post_kinds and op_kind in _POST_CREATE_INDEX_BARRIERS:
        return True
    return "validate_constraint" in post_kinds and op_kind in _POST_VALIDATE_BARRIERS


def group_steps(steps: tuple[MigrationStep, ...]) -> list[StepGroup]:
    """Batch transactional DDL before post steps, flushing before Python/dependency barriers."""
    groups: list[StepGroup] = []
    seg_tx: list[tuple[int, MigrationStep]] = []
    seg_post: list[StepGroup] = []
    post_kinds: set[str] = set()
    for idx, step in enumerate(steps):
        if isinstance(step.action, PythonAction):
            _flush_segment(groups, seg_tx, seg_post)
            post_kinds.clear()
            groups.append((step.action.atomic, [(idx, step)]))
        elif not step.transactional or step.separate_tx:
            seg_post.append((step.transactional, [(idx, step)]))
            post_kinds.add(step.op_kind)
        else:
            if post_kinds and _needs_post_flush(post_kinds, step.op_kind):
                _flush_segment(groups, seg_tx, seg_post)
                post_kinds.clear()
            seg_tx.append((idx, step))
    _flush_segment(groups, seg_tx, seg_post)
    return groups


def enforce_hazards(plan: MigrationPlan, *, allow_destructive: bool, allow_breaking: bool) -> None:
    blocked = tuple(
        h
        for h in plan.hazards
        if (h.level is HazardLevel.DESTRUCTIVE and not allow_destructive)
        or (h.level is HazardLevel.BREAKING and not allow_breaking)
    )
    if blocked:
        lines = [f"Migration {plan.slug!r} ({plan.title}) blocked by safety hazards:"]
        for h in blocked:
            hint = f" ({h.suggestion})" if h.suggestion else ""
            lines.append(f"  - [{h.level.label.upper()}] {h.code}: {h.message}{hint}")
        raise UnsafeMigrationError("\n".join(lines), hazards=blocked)
