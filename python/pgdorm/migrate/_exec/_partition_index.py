"""Safe invalid-index cleanup and online partitioned `CREATE INDEX` orchestration."""

from dataclasses import dataclass, replace

from pgdorm._pgdorm import RustCompiledDdl, clamp_pg_ident
from pgdorm.migrate._catalog import (
    MigrationError,
    MigrationLockError,
    PartitionedIndexSpec,
    PgClass,
    PgIndex,
    PgInherits,
    PgNamespace,
    PgStatProgressCreateIndex,
    as_int,
)
from pgdorm.migrate._plan import index_ddl_spec
from pgdorm.query import lit, recursive_cte, select, with_
from pgdorm.runtime import Pool, Transaction


@dataclass(frozen=True, kw_only=True, slots=True)
class _PartitionNode:
    depth: int
    oid: int
    schema: str
    name: str
    relkind: str
    parent_oid: int
    parent_schema: str
    parent_name: str


async def drop_invalid_concurrent_index(
    conn: Pool | Transaction,
    schema: str,
    index_name: str,
    *,
    known_invalid_indexes: frozenset[tuple[str, str]] | None = None,
) -> None:
    """Drop a leftover `INVALID` index after confirming no backend is actively building it."""
    if known_invalid_indexes is not None and (schema, index_name) not in known_invalid_indexes:
        return
    row = await conn.one_or_none(
        select(PgIndex)
        .columns(PgIndex.indisvalid, PgIndex.indexrelid)
        .join(PgClass, via=PgIndex.indexrelid)
        .join(PgNamespace)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == index_name))
    )
    if row is None or row[0]:
        return
    index_oid = as_int(row[1])
    active = await conn.one_or_none(
        select(PgStatProgressCreateIndex)
        .columns(PgStatProgressCreateIndex.pid)
        .where(PgStatProgressCreateIndex.index_relid == index_oid)
    )
    if active is not None:
        raise MigrationLockError(
            f"Index {schema}.{index_name} is currently being built by backend pid "
            f"{active[0]}; refusing to drop an in-progress index."
        )
    await conn._execute_ddl(RustCompiledDdl.drop_index(schema, index_name, concurrently=True))


async def _fetch_partition_tree(
    pool: Pool, schema: str, table: str
) -> tuple[int | None, list[_PartitionNode]]:
    root_row = await pool.one_or_none(
        select(PgClass)
        .columns(PgClass.oid)
        .join(PgNamespace)
        .where((PgNamespace.nspname == schema) & (PgClass.relname == table))
    )
    if root_row is None:
        return None, []
    root_oid = as_int(root_row[0])
    c_cls = PgClass.alias("c")
    c_ns = PgNamespace.alias("cn")
    p_cls = PgClass.alias("p")
    p_ns = PgNamespace.alias("pn")
    seed = (
        select(PgInherits)
        .join(c_cls, on=PgInherits.inhrelid == c_cls.oid)
        .join(c_ns, on=c_cls.relnamespace == c_ns.oid)
        .join(p_cls, on=PgInherits.inhparent == p_cls.oid)
        .join(p_ns, on=p_cls.relnamespace == p_ns.oid)
        .columns(
            lit(1).alias("depth"),
            c_cls.oid.alias("child_oid"),
            c_ns.nspname.alias("child_schema"),
            c_cls.relname.alias("child_name"),
            c_cls.relkind.alias("child_relkind"),
            p_cls.oid.alias("parent_oid"),
            p_ns.nspname.alias("parent_schema"),
            p_cls.relname.alias("parent_name"),
        )
        .where(PgInherits.inhparent == root_oid)
    )
    tree = recursive_cte(
        "part_tree",
        seed,
        lambda ref: (
            select(PgInherits)
            .join_cte(ref, PgInherits.inhparent, ref.col("child_oid", int))
            .join(c_cls, on=PgInherits.inhrelid == c_cls.oid)
            .join(c_ns, on=c_cls.relnamespace == c_ns.oid)
            .columns(
                (ref.col("depth", int) + 1).alias("depth"),
                c_cls.oid.alias("child_oid"),
                c_ns.nspname.alias("child_schema"),
                c_cls.relname.alias("child_name"),
                c_cls.relkind.alias("child_relkind"),
                ref.col("child_oid", int).alias("parent_oid"),
                ref.col("child_schema", str).alias("parent_schema"),
                ref.col("child_name", str).alias("parent_name"),
            )
        ),
        columns=(
            "depth",
            "child_oid",
            "child_schema",
            "child_name",
            "child_relkind",
            "parent_oid",
            "parent_schema",
            "parent_name",
        ),
    )
    rows = await pool.all(
        with_(
            tree,
            query=select(tree)
            .columns(
                tree.col("depth", int),
                tree.col("child_oid", int),
                tree.col("child_schema", str),
                tree.col("child_name", str),
                tree.col("child_relkind", str),
                tree.col("parent_oid", int),
                tree.col("parent_schema", str),
                tree.col("parent_name", str),
            )
            .order_by(
                tree.col("depth", int).asc(),
                tree.col("child_schema", str).asc(),
                tree.col("child_name", str).asc(),
            ),
        )
    )
    nodes = [
        _PartitionNode(
            depth=as_int(r[0]),
            oid=as_int(r[1]),
            schema=str(r[2]),
            name=str(r[3]),
            relkind=str(r[4]),
            parent_oid=as_int(r[5]),
            parent_schema=str(r[6]),
            parent_name=str(r[7]),
        )
        for r in rows
    ]
    return root_oid, nodes


async def _fetch_attached_child_tables(
    pool: Pool, parent_idx_names: dict[int, tuple[str, str]]
) -> set[tuple[int, int]]:
    """Return `(parent_oid, child_oid)` pairs whose partition index is already attached."""
    p_cls = PgClass.alias("p_idx")
    p_ns = PgNamespace.alias("p_ns")
    p_pi = PgIndex.alias("p_pi")
    c_pi = PgIndex.alias("c_pi")
    all_names = sorted({iname for _, iname in parent_idx_names.values()})
    rows = await pool.all(
        select(PgInherits)
        .join(p_cls, on=PgInherits.inhparent == p_cls.oid)
        .join(p_ns, on=p_cls.relnamespace == p_ns.oid)
        .join(p_pi, on=p_pi.indexrelid == p_cls.oid)
        .join(c_pi, on=c_pi.indexrelid == PgInherits.inhrelid)
        .columns(p_pi.indrelid, c_pi.indrelid, p_ns.nspname, p_cls.relname)
        .where(p_cls.relname.in_any(all_names))
    )
    attached: set[tuple[int, int]] = set()
    for p_tbl_oid, c_tbl_oid, p_sch, p_iname in rows:
        p_oid = as_int(p_tbl_oid)
        if parent_idx_names.get(p_oid) == (str(p_sch), str(p_iname)):
            attached.add((p_oid, as_int(c_tbl_oid)))
    return attached


def _child_index_name(child_table: str, root_index_name: str) -> str:
    return clamp_pg_ident(f"{child_table}_{root_index_name}")


async def execute_online_partitioned_index(
    conn: Pool | Transaction,
    only_ddl: RustCompiledDdl,
    spec: PartitionedIndexSpec,
) -> None:
    """Build a partitioned index online via `ON ONLY` + per-leaf `CONCURRENTLY` + `ATTACH`."""
    if not isinstance(conn, Pool):
        raise MigrationError(
            "Online partitioned CreateIndex requires a Pool (cannot run CONCURRENTLY inside "
            "a Transaction); pass online=False."
        )
    root_oid, nodes = await _fetch_partition_tree(conn, spec.schema, spec.table)
    if root_oid is None or not nodes:
        direct_ddl = RustCompiledDdl.create_index(
            index_ddl_spec(spec.schema, spec.table, spec.index, concurrently=False, only=False)
        )
        await conn._execute_ddl(direct_ddl)
        return

    await conn._execute_ddl(only_ddl)
    idx_names: dict[int, tuple[str, str]] = {root_oid: (spec.schema, spec.index.name)}
    for node in nodes:
        idx_names[node.oid] = (node.schema, _child_index_name(node.name, spec.index.name))
    attached = await _fetch_attached_child_tables(conn, idx_names)

    for node in nodes:
        if (node.parent_oid, node.oid) in attached:
            continue
        child_idx = replace(spec.index, name=idx_names[node.oid][1])
        if node.relkind == "p":
            sub_only = RustCompiledDdl.create_index(
                index_ddl_spec(node.schema, node.name, child_idx, concurrently=False, only=True)
            )
            await conn._execute_ddl(sub_only)
        else:
            await drop_invalid_concurrent_index(conn, node.schema, child_idx.name)
            leaf_ddl = RustCompiledDdl.create_index(
                index_ddl_spec(node.schema, node.name, child_idx, concurrently=True, only=False)
            )
            await conn._execute_ddl(leaf_ddl)

    for node in sorted(nodes, key=lambda n: n.depth, reverse=True):
        if (node.parent_oid, node.oid) in attached:
            continue
        parent_sch, parent_idx_name = idx_names[node.parent_oid]
        child_sch, child_idx_name = idx_names[node.oid]
        await conn._execute_ddl(
            RustCompiledDdl.attach_index_partition(
                parent_sch, parent_idx_name, child_sch, child_idx_name
            )
        )
