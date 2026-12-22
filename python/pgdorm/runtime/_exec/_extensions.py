from collections.abc import Sequence
from dataclasses import replace

from pgdorm._pgdorm import (
    PostgresError,
    RustCompiledDdl,
    RustCompiledQuery,
    create_extension_ddl,
    ddl_as_query,
)
from pgdorm.model import (
    AnyTable,
    DdlFkSpec,
    Extension,
    FrozenRegistry,
    Registry,
    RegistryItem,
    ResolvedForeignKey,
    SchemaLintError,
    order_tables_for_ddl,
    required_extension_specs,
)
from pgdorm.query import func, select_expr
from pgdorm.query._internal import compile_statement, compile_type_table_seed
from pgdorm.runtime._exec._tx import Transaction


class _DdlBatch:
    __slots__ = ("executed", "owner_by_sql", "queries")

    def __init__(self) -> None:
        self.queries: list[RustCompiledQuery] = []
        self.executed: list[str] = []
        self.owner_by_sql: dict[str, AnyTable] = {}

    def add(self, ddl: RustCompiledDdl, owner: AnyTable | None = None) -> None:
        self.queries.append(ddl_as_query(ddl))
        self.executed.append(ddl.sql)
        if owner is not None:
            self.owner_by_sql[ddl.sql] = owner


async def _commit_batch(tx: Transaction, queries: list[RustCompiledQuery]) -> None:
    # One pipeline, one Sync: BEGIN (lazy), every statement, and COMMIT share a single RTT.
    await tx._rust.execute_pipeline(queries, commit=True)
    tx._committed = True


def _collect_non_public_schemas(ordered: Sequence[AnyTable], search_path: str | None) -> list[str]:
    return list(
        dict.fromkeys(
            sch
            for tbl in ordered
            if tbl.__pg_temp_mode__ is None
            and (sch := tbl.__pg_schema__ or search_path)
            and sch != "public"
        )
    )


def _build_deferred_fk_ddls(  # pragma: no cover - cyclic FK deferral path
    deferred_fks: Sequence[tuple[AnyTable, ResolvedForeignKey]],
    search_path: str | None,
) -> list[tuple[AnyTable, RustCompiledDdl]]:
    out: list[tuple[AnyTable, RustCompiledDdl]] = []
    for tbl, fk in deferred_fks:
        schema = tbl.__pg_schema__ or search_path or "public"
        fk_spec = DdlFkSpec(
            name=fk.name or "",
            columns=list(fk.columns),
            ref_schema=fk.ref_schema or search_path,
            ref_table=fk.ref_table,
            ref_columns=list(fk.ref_columns),
            on_delete=fk.on_delete,
            on_delete_columns=fk.on_delete_columns,
            deferrable=fk.deferrable,
            initially_deferred=fk.initially_deferred,
            enforced=fk.enforced,
            period=fk.period,
        )
        ddl = RustCompiledDdl.add_foreign_key(
            schema, tbl.__pg_table__, fk_spec, not_valid=False, enforced=fk.enforced
        )
        out.append((tbl, ddl))
    return out


def _append_table_ddls(
    ordered: Sequence[AnyTable],
    deferred_by_table: dict[int, set[str | None]],
    search_path: str | None,
    batch: _DdlBatch,
) -> None:
    for tbl in ordered:
        spec = tbl._to_ir_spec()
        if skip_fks := deferred_by_table.get(id(tbl)):  # pragma: no cover - cyclic FK deferral
            spec = replace(
                spec,
                foreign_keys=tuple(fk for fk in spec.foreign_keys if fk.name not in skip_fks),
            )
        for ddl in RustCompiledDdl.create_table_from_ir(spec, default_schema=search_path):
            batch.add(ddl, tbl)
        if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__:
            seed_sql, compiled = compile_type_table_seed(
                tbl, search_path=tbl.__pg_schema__ or search_path
            )
            batch.queries.append(compiled)
            batch.executed.append(seed_sql)


def unpack_schema_targets(
    args: Sequence[RegistryItem],
    *,
    method_name: str,
) -> tuple[AnyTable, ...]:
    """Flatten `*tables`, `Registry`, and `FrozenRegistry` args, rejecting bare sequences."""
    out: dict[AnyTable, None] = {}
    for item in args:
        if isinstance(item, (tuple, list, set, frozenset)):
            raise TypeError(
                f"pool.{method_name}() does not accept a bare {type(item).__name__}; "
                f"pass `pool.{method_name}(*TABLES)` or wrap them in "
                f"`SCHEMA = pg.Registry(*TABLES)` and pass `pool.{method_name}(SCHEMA)`."
            )
        if isinstance(item, (Registry, FrozenRegistry)):
            out.update(dict.fromkeys(item.tables))
        else:
            out[item] = None
    return tuple(out)


def extract_registry_extensions(items: Sequence[RegistryItem]) -> tuple[Extension, ...]:
    """Collect deduplicated `Extension` declarations from `Registry`/`FrozenRegistry` items."""
    by_name: dict[str, Extension] = {}
    for item in items:
        if isinstance(item, (Registry, FrozenRegistry)):
            for ext in item.extensions:
                prev = by_name.get(ext.name)
                if prev is None:
                    by_name[ext.name] = ext
                elif prev != ext:
                    raise SchemaLintError(
                        f"Conflicting pg.Extension definitions for {ext.name!r} across registries."
                    )
    return tuple(by_name.values())


def merge_extension_specs(
    explicit: Sequence[Extension],
    inferred: Sequence[Extension],
) -> tuple[Extension, ...]:
    """Merge explicit registry extensions with table-inferred extension specs."""
    by_name: dict[str, Extension] = {ext.name: ext for ext in explicit}
    for ext in inferred:
        prev = by_name.get(ext.name)
        if prev is None:
            by_name[ext.name] = ext
        elif prev != ext:
            if ext == Extension(ext.name):
                continue
            if prev == Extension(prev.name):
                by_name[ext.name] = ext
            else:
                raise SchemaLintError(
                    f"Conflicting pg.Extension definitions for {ext.name!r} "
                    f"({prev.schema!r} vs {ext.schema!r})."
                )
    return tuple(by_name.values())


def build_create_all_batch(
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    extensions: Sequence[Extension] = (),
    prefix_ddls: Sequence[RustCompiledDdl] = (),
) -> _DdlBatch:
    """Compile optional prefix DDLs, extensions, schemas, tables, and TypeTable seeds."""
    ordered, deferred_fks = order_tables_for_ddl(tables, default_schema=search_path)
    batch = _DdlBatch()
    for ddl in prefix_ddls:
        batch.add(ddl)
    created_schemas: set[str] = set()
    for ext in merge_extension_specs(extensions, required_extension_specs(ordered)):
        if ext.schema != "public" and ext.schema not in created_schemas:
            batch.add(RustCompiledDdl.create_schema(ext.schema, if_not_exists=True))
            created_schemas.add(ext.schema)
        batch.add(create_extension_ddl(ext.name, ext.schema))
    for sch in _collect_non_public_schemas(ordered, search_path):
        if sch not in created_schemas:
            batch.add(RustCompiledDdl.create_schema(sch, if_not_exists=True))
            created_schemas.add(sch)
    if created_schemas or extensions or required_extension_specs(ordered):
        lock_q = compile_statement(
            select_expr(
                func("pg_advisory_xact_lock", func("hashtext", "pgdorm:schema_ext_bootstrap"))
            ).allow_unprobeable(
                reason="serializes CREATE SCHEMA/EXTENSION IF NOT EXISTS across concurrent workers"
            ),
            search_path=search_path,
        )
        batch.queries.insert(0, lock_q)
    deferred_by_table: dict[int, set[str | None]] = {}
    for tbl, fk in deferred_fks:  # pragma: no cover - cyclic FK deferral
        deferred_by_table.setdefault(id(tbl), set()).add(fk.name)
    _append_table_ddls(ordered, deferred_by_table, search_path, batch)
    for tbl, ddl in _build_deferred_fk_ddls(deferred_fks, search_path):  # pragma: no cover
        batch.add(ddl, tbl)
    return batch


async def execute_create_all_batch(tx: Transaction, batch: _DdlBatch) -> list[str]:
    """Execute a compiled DDL batch in 1 RTT, enriching GiST operator-class errors."""
    try:
        await _commit_batch(tx, batch.queries)
    except PostgresError as err:
        owner = batch.owner_by_sql.get(err.sql or "")
        if owner is not None and err.sqlstate == "42704" and 'access method "gist"' in err.message:
            raise SchemaLintError(
                f"Table {owner.__name__!r}: a WITHOUT OVERLAPS key column type "
                "has no GiST operator class, even with `btree_gist`."
            ) from err
        raise
    return batch.executed


async def drop_all_tables(
    tx: Transaction,
    tables: Sequence[AnyTable],
    *,
    search_path: str | None,
    cascade: bool = False,
) -> list[str]:
    """Drop tables in reverse FK order in 1 RTT."""
    ordered, _ = order_tables_for_ddl(tables, default_schema=search_path)
    ddls: list[RustCompiledDdl] = []
    for tbl in reversed(ordered):
        # Mirror create_all: temp tables and tables without a known schema stay unqualified so
        # the session search_path resolves the drop to the very relation it created.
        target_schema = (
            None if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__ or search_path
        )
        ddls.append(RustCompiledDdl.drop_table(target_schema, tbl.__pg_table__, cascade=cascade))
    await _commit_batch(tx, [ddl_as_query(ddl) for ddl in ddls])
    return [ddl.sql for ddl in ddls]
