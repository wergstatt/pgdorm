"""Compact snapshot, dependency, and step-expectation builders for migrate plan unit tests."""

from collections.abc import Sequence
from dataclasses import dataclass

import pgdorm.migrate as pgdm
from pgdorm.migrate._plan import OperationDependency
from pgdorm.migrate.enums import DependencyState

AE = pgdm.LockMode.ACCESS_EXCLUSIVE
SRE = pgdm.LockMode.SHARE_ROW_EXCLUSIVE
SUE = pgdm.LockMode.SHARE_UPDATE_EXCLUSIVE
NONE = pgdm.LockMode.NONE
SAFE = pgdm.HazardLevel.SAFE
SENS = pgdm.HazardLevel.LOCK_SENSITIVE
BRK = pgdm.HazardLevel.BREAKING
DEST = pgdm.HazardLevel.DESTRUCTIVE
PRESENT = DependencyState.PRESENT
ABSENT = DependencyState.ABSENT

type HazardSpec = tuple[pgdm.HazardLevel, str, str | None]


@dataclass(frozen=True, kw_only=True, slots=True)
class StepSpec:
    """Expected contract for a compiled `MigrationStep`."""

    lock: pgdm.LockMode
    hazard: pgdm.HazardLevel
    sql: str
    kind: str | None = None
    retry: bool = False
    sep_tx: bool = False
    tx: bool | None = None


def dep(
    kind: str,
    schema: str,
    table: str,
    name: str = "",
    state: DependencyState = PRESENT,
) -> OperationDependency:
    return OperationDependency(kind=kind, schema=schema, table=table, name=name, state=state)


def absent(kind: str, schema: str, table: str, name: str = "") -> OperationDependency:
    return dep(kind, schema, table, name, ABSENT)


def col(
    name: str,
    pg_type: str = "bigint",
    *,
    nullable: bool | None = None,
    primary_key: bool = False,
    identity: bool = False,
    default_sql: str | None = None,
    generated_expr: str | None = None,
    generated_stored: bool = False,
) -> pgdm.ColumnSnapshot:
    return pgdm.ColumnSnapshot(
        name=name,
        pg_type=pg_type,
        nullable=(not primary_key) if nullable is None else nullable,
        primary_key=primary_key,
        identity=identity,
        default_sql=default_sql,
        generated_expr=generated_expr,
        generated_stored=generated_stored,
    )


def base_tbl(
    name: str = "item",
    *extra_cols: pgdm.ColumnSnapshot,
    schema: str = "app",
    include_code: bool = True,
    type_seeds: tuple[tuple[str, str], ...] = (),
) -> pgdm.TableSnapshot:
    cols = (
        (col(f"{name}_id", primary_key=True), col("code", "text"), *extra_cols)
        if include_code
        else (col(f"{name}_id", primary_key=True), *extra_cols)
    )
    return pgdm.TableSnapshot(
        name=name,
        schema=schema,
        columns=cols,
        primary_key_columns=(f"{name}_id",),
        type_seeds=type_seeds,
    )


def step(
    lock: pgdm.LockMode,
    hazard: pgdm.HazardLevel,
    sql: str,
    *,
    kind: str | None = None,
    retry: bool = False,
    sep_tx: bool = False,
    tx: bool | None = None,
) -> StepSpec:
    return StepSpec(lock=lock, hazard=hazard, sql=sql, kind=kind, retry=retry, sep_tx=sep_tx, tx=tx)


def hz_tuples(op: pgdm.MigrationOp, *, is_new_table: bool = False) -> tuple[HazardSpec, ...]:
    return tuple((h.level, h.code, h.table) for h in op.hazards(is_new_table=is_new_table))


def assert_steps(actual: Sequence[object], expected: Sequence[StepSpec]) -> None:
    assert len(actual) == len(expected)
    for st, exp in zip(actual, expected, strict=True):
        assert isinstance(st, pgdm.MigrationStep)
        if exp.kind is not None:
            assert st.op_kind == exp.kind
        assert st.lock_mode is exp.lock
        assert st.hazard_level is exp.hazard
        assert st.retry_on_lock_timeout is exp.retry
        assert st.separate_tx is exp.sep_tx
        if exp.tx is not None:
            assert st.transactional is exp.tx
        assert st.sql is not None
        assert exp.sql in st.sql


def replay_ops(ops: tuple[pgdm.MigrationOp, ...], *, schema: str = "app") -> pgdm.SchemaSnapshot:
    return pgdm.replay_migrations_to_snapshot(
        (pgdm.Migration(version="20261201_000001", title="replay_case", ops=ops),),
        schema=schema,
    )
