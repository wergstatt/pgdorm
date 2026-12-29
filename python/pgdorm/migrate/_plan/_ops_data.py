"""Data migration operations (`SyncTypeTable` and `RunPython`)."""

from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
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
    OpContext,
    OperationDependency,
    TableRef,
    _OpBase,
    _TableOp,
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
from pgdorm.query._internal import Sql, render_sql_template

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


def _make_query_obj(
    sql: str, params: tuple[object, ...], param_types: tuple[str, ...]
) -> CompiledQuery:
    return CompiledQuery(sql=sql, params=params, param_types=param_types, shape_hash=0)


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class SyncTypeTable(_TableOp):
    """Idempotently upsert (and optionally prune) TypeTable seed rows."""

    op_kind: ClassVar[str] = "sync_type_table"
    pk_column: str
    pk_pg_type: str
    seeds: tuple[tuple[str, str], ...] = ()
    schema: str | None = field(default=None, metadata={"omit_default": True})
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

    def _explicit_schema(self) -> str | None:
        return self.schema

    def hazards(self, *, is_new_table: bool = False) -> tuple[MigrationHazard, ...]:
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

    def _provides(self, ctx: OpContext) -> frozenset[OperationDependency]:
        return frozenset({dep("type_seeds", ctx.schema, ctx.table)})

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        if not self.seeds:
            return
        pk_wire = _wire_pk_type(self.pk_pg_type)
        pk_vals = [_coerce_seed_pk(k, pk_wire) for k, _ in self.seeds]
        codes = [code for _, code in self.seeds]
        q_tbl = qual_table(ctx.schema, ctx.table)
        q_pk = format_ident(self.pk_column)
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
        yield ctx.step(
            QueryAction(query=ins_q),
            f"Sync {len(self.seeds)} TypeTable seed(s) into {ctx.table}",
            lock_mode=LockMode.NONE,
            retry_on_lock_timeout=False,
        )
        if self.prune:
            del_sql = render_sql_template(
                t"DELETE FROM {Sql(q_tbl)}\nWHERE NOT ({Sql(q_pk)} = ANY($1))"
            )
            del_q = _make_query_obj(del_sql, (pk_vals,), (f"{pk_wire}[]",))
            yield ctx.step(
                QueryAction(query=del_q),
                f"Prune unlisted TypeTable rows from {ctx.table}",
                lock_mode=LockMode.NONE,
                hazard_level=HazardLevel.DESTRUCTIVE,
                retry_on_lock_timeout=False,
            )


@dataclass(frozen=True, kw_only=True, slots=True, init=False)
class RunPython(_OpBase):
    """Execute an async Python data migration step (transactional or non-transactional)."""

    op_kind: ClassVar[str] = "run_python"
    name: str
    fn: Callable[..., Awaitable[None]]
    target_table: str | None = field(default=None, metadata={"omit_default": True})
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

    def _resolve_target(
        self,
        default_schema: str,
        current: SchemaSnapshot | None,
        target: SchemaSnapshot | None,
    ) -> tuple[str, str, str | None, str | None]:
        if self.target_table is None:
            return default_schema, "", None, default_schema
        sch, bare = resolve_op_target(
            self.target_table, default_schema, current=current, target=target
        )
        return sch, bare, self.target_table, sch

    def _requires(self, ctx: OpContext) -> frozenset[OperationDependency]:
        if self.target_table is not None:
            return frozenset({dep("table", ctx.schema, ctx.table)})
        return frozenset()

    def steps(self, ctx: OpContext) -> Iterator[MigrationStep]:
        yield replace(
            ctx.step(
                PythonAction(name=self.name, fn=self.fn, atomic=self.atomic),
                f"Run Python step {self.name}",
                lock_mode=LockMode.NONE,
                transactional=self.atomic,
                retry_on_lock_timeout=False,
            ),
            separate_tx=self.atomic,
        )
