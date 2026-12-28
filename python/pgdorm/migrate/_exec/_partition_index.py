"""Online concurrent index safety (active-build refusal, dead INVALID cleanup) & partitions."""

import hashlib
from collections.abc import Mapping
from dataclasses import replace

from pgdorm.migrate._catalog import (
    DdlAction,
    IndexSnapshot,
    MigrationError,
    MigrationLockError,
    MigrationStep,
    PartitionedIndexTarget,
    PgClass,
    PgIndex,
    PgNamespace,
    PgStatProgressCreateIndex,
)
from pgdorm.migrate._plan import format_create_index_sql, index_ddl_spec
from pgdorm.model import Col, Table, col, pk
from pgdorm.query import select
from pgdorm.query._internal import CompiledDdl
from pgdorm.runtime import Pool


class PgInherits(Table, schema="pg_catalog", read_only=True):
    inhrelid: Col[int] = pk()
    inhparent: Col[int] = pk()
    inhseqno: Col[int] = col()


def _child_index_name(parent_index: str, child_table: str) -> str:
    base = f"{parent_index}__{child_table}"
    if len(base) <= 63:
        return base
    digest = hashlib.sha256(base.encode("utf-8")).hexdigest()[:8]
    return f"{base[:54]}_{digest}"


def _build_attach_index_ddl(
    parent_schema: str, parent_index: str, child_schema: str, child_index: str
) -> CompiledDdl:
    return CompiledDdl.attach_index_partition(
        parent_schema, parent_index, child_schema, child_index
    )


async def check_or_clean_concurrent_index(pool: Pool, schema: str, index_name: str) -> bool:
    """Return True if index already exists and is VALID; drop dead INVALID; refuse active builds."""
    row = await pool.one_or_none(
        select(PgIndex)
        .join(PgClass, on=PgClass.oid == PgIndex.indexrelid)
        .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
        .columns(PgIndex.indexrelid, PgIndex.indisvalid)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == index_name))
    )
    if row is None:
        return False
    idx_oid, is_valid = int(row[0]), bool(row[1])
    if is_valid:
        return True
    active = await pool.one_or_none(
        select(PgStatProgressCreateIndex)
        .columns(PgStatProgressCreateIndex.pid)
        .where(PgStatProgressCreateIndex.index_relid == idx_oid)
    )
    if active is not None:
        raise MigrationLockError(
            f"Index {schema}.{index_name} is currently being built by backend pid {active[0]}"
        )
    drop_ddl = CompiledDdl.drop_index(schema, index_name, concurrently=True, if_exists=True)
    await pool._execute_ddl(drop_ddl)
    return False


async def _fetch_attached_child_tables(
    pool: Pool,
    parent_idx_by_oid: Mapping[int, tuple[str, str]],
) -> set[int]:
    """Return table OIDs that already have an index attached under any parent index OID."""
    parent_oids = [oid for oid in parent_idx_by_oid if oid > 0]
    if not parent_oids:
        return set()
    rows = await pool.all(
        select(PgInherits)
        .join(PgIndex, on=PgIndex.indexrelid == PgInherits.inhrelid)
        .columns(PgInherits.inhparent, PgIndex.indrelid)
        .where(PgInherits.inhparent.in_any(parent_oids))
    )
    return {int(r[1]) for r in rows if int(r[0]) in parent_idx_by_oid}


async def _find_relation(pool: Pool, schema: str, name: str) -> tuple[int, str] | None:
    row = await pool.one_or_none(
        select(PgClass)
        .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
        .columns(PgClass.oid, PgClass.relkind)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == name))
    )
    if row is None:
        return None
    return int(row[0]), str(row[1])


async def _discover_partition_children(
    pool: Pool, parent_oid: int
) -> list[tuple[int, str, str, str]]:
    """Return direct child partitions as `(child_oid, child_schema, child_name, relkind)`."""
    rows = await pool.all(
        select(PgInherits)
        .join(PgClass, on=PgClass.oid == PgInherits.inhrelid)
        .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
        .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname, PgClass.relkind)
        .where(PgInherits.inhparent == parent_oid)
        .order_by(PgNamespace.nspname, PgClass.relname)
    )
    return [(int(r[0]), str(r[1]), str(r[2]), str(r[3])) for r in rows]


def _build_index_ddl(
    idx: IndexSnapshot,
    *,
    schema: str,
    table: str,
    index_name: str,
    concurrently: bool,
    only: bool,
) -> CompiledDdl:
    spec = index_ddl_spec(
        schema,
        table,
        replace(idx, name=index_name),
        concurrently=concurrently,
        if_not_exists=True,
        only=only,
    )
    return CompiledDdl(sql=format_create_index_sql(spec))


async def _ensure_partition_subtree_index(
    pool: Pool,
    idx: IndexSnapshot,
    *,
    parent_rel_oid: int,
    parent_idx_schema: str,
    parent_idx_name: str,
) -> None:
    children = await _discover_partition_children(pool, parent_rel_oid)
    if not children:
        return
    idx_rel = await _find_relation(pool, parent_idx_schema, parent_idx_name)
    attached: set[int] = set()
    if idx_rel is not None:
        attached = await _fetch_attached_child_tables(
            pool, {idx_rel[0]: (parent_idx_schema, parent_idx_name)}
        )
    for child_oid, child_schema, child_name, child_kind in children:
        if child_oid in attached:
            continue
        c_idx = _child_index_name(parent_idx_name, child_name)
        if child_kind == "p":
            ddl = _build_index_ddl(
                idx,
                schema=child_schema,
                table=child_name,
                index_name=c_idx,
                concurrently=False,
                only=True,
            )
            await pool._execute_ddl(ddl)
            await _ensure_partition_subtree_index(
                pool,
                idx,
                parent_rel_oid=child_oid,
                parent_idx_schema=child_schema,
                parent_idx_name=c_idx,
            )
        else:
            already = await check_or_clean_concurrent_index(pool, child_schema, c_idx)
            if not already:
                ddl = _build_index_ddl(
                    idx,
                    schema=child_schema,
                    table=child_name,
                    index_name=c_idx,
                    concurrently=True,
                    only=False,
                )
                await pool._execute_ddl(ddl)
        attach_ddl = _build_attach_index_ddl(
            parent_idx_schema, parent_idx_name, child_schema, c_idx
        )
        await pool._execute_ddl(attach_ddl)


async def execute_online_partitioned_index(conn: object, step: MigrationStep) -> None:
    """Create a partitioned index online (`ON ONLY` + child `CONCURRENTLY` + `ATTACH PARTITION`)."""
    action = step.action
    target: PartitionedIndexTarget | None = (
        action.partitioned_index if isinstance(action, DdlAction) else None
    )
    if target is None:
        # coverage-boundary: caller filters to partitioned_index actions
        raise MigrationError(  # pragma: no cover
            "execute_online_partitioned_index called without partitioned_index"
        )
    if not isinstance(conn, Pool):
        # coverage-boundary: non-tx runner always passes Pool
        raise MigrationError(  # pragma: no cover
            "Online partitioned CREATE INDEX cannot run inside a Transaction; pass a Pool"
        )
    idx: IndexSnapshot = target.index
    parent_rel = await _find_relation(conn, target.schema, target.table)
    on_only_ddl = _build_index_ddl(
        idx,
        schema=target.schema,
        table=target.table,
        index_name=idx.name,
        concurrently=False,
        only=True,
    )
    if parent_rel is None:
        await conn._execute_ddl(on_only_ddl)
        return
    existing = await conn.one_or_none(
        select(PgIndex)
        .join(PgClass, on=PgClass.oid == PgIndex.indexrelid)
        .join(PgNamespace, on=PgNamespace.oid == PgClass.relnamespace)
        .columns(PgIndex.indisvalid)
        .where((PgNamespace.nspname == target.schema) & (PgClass.relname == idx.name))
    )
    if existing is not None and bool(existing[0]):
        return
    await conn._execute_ddl(on_only_ddl)
    await _ensure_partition_subtree_index(
        conn,
        idx,
        parent_rel_oid=parent_rel[0],
        parent_idx_schema=target.schema,
        parent_idx_name=idx.name,
    )
