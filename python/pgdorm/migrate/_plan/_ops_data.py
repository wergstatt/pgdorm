"""Data migration operations (`SyncTypeTable` and `RunPython`)."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from pgdorm.migrate._catalog import (
    MigrationHazard,
    MigrationStep,
    PythonAction,
    QueryAction,
    SchemaSnapshot,
    normalize_pg_type,
)
from pgdorm.migrate._plan._op_base import (
    ColRef,
    OperationDependency,
    TableRef,
    dep,
    format_ident,
    qual_table,
    resolve_col_ref,
    resolve_op_target,
    resolve_table_ref,
    set_fields,
)
from pgdorm.migrate.enums import HazardLevel, LockMode
from pgdorm.query import CompiledQuery

_WIRE_PK_TYPE_MAP: dict[str, str] = {
    "smallint": "SMALLINT",
    "int2": "SMALLINT",
    "integer": "INTEGER",
    "int4": "INTEGER",
    "bigint": "BIGINT",
    "int8": "BIGINT",
    "uuid": "UUID",
    "text": "TEXT",
}


def _wire_pk_type(pg_type: str) -> str:
    norm = normalize_pg_type(pg_type)
    return _WIRE_PK_TYPE_MAP.get(norm, norm)


def _coerce_seed_pk(raw: str, pk_wire_type: str) -> int | UUID | str:
    if pk_wire_type in ("SMALLINT", "INTEGER", "BIGINT"):
        return int(raw)
    if pk_wire_type == "UUID":
        return UUID(raw)
    return raw


@dataclass(frozen=True, kw_only=True, slots=True)
class _SimpleCompiledQuery:
    sql: str
    params: tuple[object, ...]
    param_types: tuple[str, ...]
    shape_hash: int = 0
    op_tag: str | None = None
    cacheable: bool = True
    requires_pg19: bool = False
    timeout_ms: int | None = None
    search_path: str | None = None


def _make_query_obj(
    sql: str, params: tuple[object, ...], param_types: tuple[str, ...]
) -> CompiledQuery | _SimpleCompiledQuery:
    try:
        return CompiledQuery(sql=sql, params=params, param_types=param_types, shape_hash=0)
    except TypeError:
        return _SimpleCompiledQuery(sql=sql, params=params, param_types=param_types)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SyncTypeTable:
    """Idempotently upsert (and optionally prune) TypeTable seed rows."""

    op_kind: ClassVar[str] = "sync_type_table"
    table: str
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...] = ()
    schema: str | None = None
    prune: bool = False

    def __init__(
        self,
        *,
        table: TableRef,
        pk_column: ColRef,
        pk_pg_type: str,
        seeds: Sequence[tuple[object, object]] = (),
        schema: str | None = None,
        prune: bool = False,
    ) -> None:
        tbl = resolve_table_ref(table)
        set_fields(
            self,
            table=tbl,
            pk_column=resolve_col_ref(pk_column, table_ref=tbl),
            pk_pg_type=pk_pg_type,
            seeds=tuple((str(k), str(v)) for k, v in seeds),
            schema=schema,
            prune=prune,
        )

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
        del is_new_table
        if self.prune:
            return (
                MigrationHazard(
                    level=HazardLevel.DESTRUCTIVE,
                    code="prune_type_table_rows",
                    message=f"Pruning unlisted TypeTable rows from '{self.table}' deletes data",
                    table=self.table,
                ),
            )
        return ()

    def provides(
        self, default_schema: str, *, current: SchemaSnapshot | None = None
    ) -> frozenset[OperationDependency]:
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current
        )
        return frozenset({dep("type_seeds", sch, bare)})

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
        if not self.seeds:
            return ()
        sch, bare = resolve_op_target(
            self.table, default_schema, explicit_schema=self.schema, current=current, target=target
        )
        pk_wire = _wire_pk_type(self.pk_pg_type)
        pk_vals = [_coerce_seed_pk(k, pk_wire) for k, _ in self.seeds]
        codes = [code for _, code in self.seeds]
        q_tbl = qual_table(sch, bare)
        q_pk = format_ident(self.pk_column)
        steps: list[MigrationStep] = []
        if len(self.seeds) == 1:
            ins_sql = (
                f"INSERT INTO {q_tbl} ({q_pk}, code)\n"
                f"VALUES ($1, $2)\n"
                f"ON CONFLICT ({q_pk}) DO NOTHING"
            )
            ins_q = _make_query_obj(ins_sql, (pk_vals[0], codes[0]), (pk_wire, "TEXT"))
        else:
            ins_sql = (
                f"INSERT INTO {q_tbl} ({q_pk}, code)\n"
                f"SELECT u.{q_pk}, u.code\n"
                f"FROM UNNEST($1::{pk_wire}[], $2::TEXT[]) AS u({q_pk}, code)\n"
                f"ON CONFLICT ({q_pk}) DO NOTHING"
            )
            ins_q = _make_query_obj(ins_sql, (pk_vals, codes), (f"{pk_wire}[]", "TEXT[]"))
        steps.append(
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Sync {len(self.seeds)} TypeTable seed(s) into {bare}",
                action=QueryAction(query=ins_q),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=True,
                retry_on_lock_timeout=False,
                target_table=self.table,
                target_schema=sch,
            )
        )
        if self.prune:
            del_kw = "DELETE"
            del_sql = f"{del_kw} FROM {q_tbl}\nWHERE NOT ({q_pk} = ANY($1))"
            del_q = _make_query_obj(del_sql, (pk_vals,), (f"{pk_wire}[]",))
            steps.append(
                MigrationStep(
                    op_kind=self.op_kind,
                    description=f"Prune unlisted TypeTable rows from {bare}",
                    action=QueryAction(query=del_q),
                    lock_mode=LockMode.NONE,
                    hazard_level=HazardLevel.DESTRUCTIVE,
                    transactional=True,
                    retry_on_lock_timeout=False,
                    target_table=self.table,
                    target_schema=sch,
                )
            )
        return tuple(steps)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RunPython:
    """Execute an async Python data migration step (transactional or non-transactional)."""

    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[..., Awaitable[None]]
    target_table: str | None = None
    atomic: bool = True

    def __init__(
        self,
        *,
        name: str,
        fn: Callable[..., Awaitable[None]],
        target_table: TableRef | None = None,
        atomic: bool = True,
    ) -> None:
        if not name or not name.strip():
            raise ValueError("RunPython requires a non-empty `name`")
        if not callable(fn):
            raise TypeError("RunPython `fn` must be callable")
        resolved = None if target_table is None else resolve_table_ref(target_table)
        set_fields(self, name=name, fn=fn, target_table=resolved, atomic=atomic)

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
        if self.target_table is not None:
            sch, bare = resolve_op_target(self.target_table, default_schema)
            return frozenset({dep("table", sch, bare)})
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
        sch = default_schema
        if self.target_table is not None:
            sch, _ = resolve_op_target(
                self.target_table, default_schema, current=current, target=target
            )
        return (
            MigrationStep(
                op_kind=self.op_kind,
                description=f"Run Python step {self.name}",
                action=PythonAction(name=self.name, fn=self.fn, atomic=self.atomic),
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.SAFE,
                transactional=self.atomic,
                separate_tx=self.atomic,
                retry_on_lock_timeout=False,
                target_table=self.target_table,
                target_schema=sch,
            ),
        )
