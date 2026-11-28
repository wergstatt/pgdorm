import re
from collections import defaultdict
from collections.abc import Sequence
from enum import Enum

from pgdorm.migrate._catalog._models import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    UnmanagedIndexSnapshot,
    normalize_pg_type,
    normalize_sql_expr,
    quote_ident,
)
from pgdorm.migrate._catalog._pg_catalog import (
    PgAm,
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
)
from pgdorm.model import PgValue, Table
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

_CHECK_WRAP_RE = re.compile(r"^CHECK\s*\((.*)\)(?:\s+NOT\s+VALID)?$", re.IGNORECASE | re.DOTALL)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_FALSE = False
_PART_STRATEGIES: dict[str, str] = {"r": "RANGE", "l": "LIST", "h": "HASH"}


def strip_check_wrapper(condef: str) -> str:
    m = _CHECK_WRAP_RE.match(condef.strip())
    inner = m.group(1) if m else condef
    return normalize_sql_expr(inner) or inner


def as_int(v: PgValue) -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise TypeError(f"Expected integer catalog value, got {v!r}")  # pragma: no cover


def _as_int_list(v: PgValue) -> list[int]:
    raw: PgValue = v or ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [as_int(n) for n in raw]
    raise TypeError(f"Expected integer sequence catalog value, got {v!r}")  # pragma: no cover


def _decode_confdeltype(
    code: str, setnull_attnums: Sequence[int] | None, col_by_attnum: dict[int, str]
) -> str | None:
    if code == "a":
        return None
    if code == "r":
        return "RESTRICT"
    if code == "c":
        return "CASCADE"
    if code == "d":
        return "SET DEFAULT"
    if code == "n":
        if setnull_attnums:
            names = ", ".join(
                quote_ident(col_by_attnum[n]) for n in setnull_attnums if n in col_by_attnum
            )
            return f"SET NULL ({names})"
        return "SET NULL"
    return None  # pragma: no cover - defensive fallback for unknown PG confdeltype code


async def introspect_schema(
    conn: Pool | Transaction,
    schema: str,
    *,
    ignore_tables: frozenset[str] = frozenset(),
    type_tables: Sequence[type[Table]] = (),
) -> SchemaSnapshot:
    """Introspect live PG 18+ `pg_catalog` via 100% pure pipelined `pgdorm` ORM queries."""
    rel_rows = await conn.all(
        select(PgClass)
        .join(PgNamespace)
        .where(
            (PgNamespace.nspname == schema)
            & PgClass.relkind.in_any(["r", "p"])
            & (PgClass.relispartition == _FALSE)
        )
        .order_by(PgClass.relname.asc())
    )
    target_rels = [r for r in rel_rows if r.relname not in ignore_tables]
    if not target_rels:
        return SchemaSnapshot(schema=schema, tables={})

    table_oids = [r.oid for r in target_rels]
    rel_name_by_oid: dict[int, tuple[str, str]] = {r.oid: (schema, r.relname) for r in target_rels}
    present_names = {r.relname for r in target_rels}
    idx_cls = PgClass.alias("idx_cls")

    # Wave 2: fuse ALL pg_catalog reads + TypeTable seed reads into ONE pipelined RTT!
    seed_handles: list[tuple[str, str, PipeHandle[Table]]] = []
    async with conn.pipeline() as pipe:
        h_attrs = pipe.add(
            select(PgAttribute)
            .columns(
                PgAttribute.attrelid,
                PgAttribute.attnum,
                PgAttribute.attname,
                func("pg_catalog.format_type", PgAttribute.atttypid, PgAttribute.atttypmod),
                PgAttribute.attnotnull,
                PgAttribute.attidentity,
                PgAttribute.attgenerated,
            )
            .where(
                PgAttribute.attrelid.in_any(table_oids)
                & (PgAttribute.attnum > 0)
                & (PgAttribute.attisdropped == _FALSE)
            )
            .order_by(PgAttribute.attrelid.asc(), PgAttribute.attnum.asc())
        )
        h_defs = pipe.add(
            select(PgAttrdef)
            .columns(
                PgAttrdef.adrelid,
                PgAttrdef.adnum,
                func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
            )
            .where(PgAttrdef.adrelid.in_any(table_oids))
        )
        h_cons = pipe.add(
            select(PgConstraint)
            .columns(
                PgConstraint.conrelid,
                PgConstraint.conname,
                PgConstraint.contype,
                PgConstraint.convalidated,
                PgConstraint.conkey,
                PgConstraint.confrelid,
                PgConstraint.confkey,
                PgConstraint.confdeltype,
                PgConstraint.confdelsetcols,
                PgConstraint.conindid,
                func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
            )
            .where(
                PgConstraint.conrelid.in_any(table_oids)
                & (PgConstraint.conparentid == 0)
                & PgConstraint.contype.in_any(["p", "f", "u", "c", "n"])
            )
            .order_by(PgConstraint.conname.asc())
        )
        h_idxs = pipe.add(
            select(PgIndex)
            .columns(
                PgIndex.indrelid,
                PgIndex.indexrelid,
                idx_cls.relname,
                PgIndex.indkey,
                PgIndex.indnatts,
                PgIndex.indnkeyatts,
                PgIndex.indisunique,
                PgIndex.indisprimary,
                PgIndex.indisvalid,
                func("pg_catalog.pg_get_expr", PgIndex.indpred, PgIndex.indrelid),
                PgAm.amname,
                func("pg_catalog.pg_get_indexdef", PgIndex.indexrelid),
            )
            .join(idx_cls, via=PgIndex.indexrelid)
            .join(PgAm, via=idx_cls.relam)
            .where(PgIndex.indrelid.in_any(table_oids) & (PgIndex.indisprimary == _FALSE))
            .order_by(idx_cls.relname.asc())
        )
        h_parts = pipe.add(
            select(PgPartitionedTable)
            .columns(
                PgPartitionedTable.partrelid,
                PgPartitionedTable.partstrat,
                PgPartitionedTable.partattrs,
            )
            .where(PgPartitionedTable.partrelid.in_any(table_oids))
        )
        for tbl in type_tables:
            if tbl.__pg_is_type_table__ and tbl.__pg_table__ in present_names:
                pk_name = f"{tbl.__pg_table__}_id"
                pk_col = tbl.__pg_columns__[pk_name]
                seed_handles.append(
                    (tbl.__pg_table__, pk_name, pipe.add(select(tbl).order_by(pk_col.asc())))
                )

    attr_rows = h_attrs.all()
    def_map: dict[tuple[int, int], str] = {
        (as_int(relid), as_int(attnum)): str(expr) for relid, attnum, expr in h_defs.all()
    }
    con_rows = h_cons.all()
    idx_rows = h_idxs.all()
    part_rows = h_parts.all()

    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in attr_rows:
        relid, attnum, attname = as_int(row[0]), as_int(row[1]), str(row[2])
        attname_by_rel[relid][attnum] = attname
        attrs_by_rel[relid].append(row)

    # Resolve any cross-schema FK targets in 1 optional pipelined wave (0 RTTs if same-schema!).
    ext_ref_oids = sorted(
        {
            as_int(row[5])
            for row in con_rows
            if row[2] == "f" and as_int(row[5]) > 0 and as_int(row[5]) not in rel_name_by_oid
        }
    )
    if ext_ref_oids:
        async with conn.pipeline() as ext_pipe:
            h_ext_rels = ext_pipe.add(
                select(PgClass)
                .columns(PgClass.oid, PgNamespace.nspname, PgClass.relname)
                .join(PgNamespace)
                .where(PgClass.oid.in_any(ext_ref_oids))
            )
            h_ext_attrs = ext_pipe.add(
                select(PgAttribute)
                .columns(PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attname)
                .where(
                    PgAttribute.attrelid.in_any(ext_ref_oids)
                    & (PgAttribute.attnum > 0)
                    & (PgAttribute.attisdropped == _FALSE)
                )
            )
        for oid_val, nsp, rname in h_ext_rels.all():
            rel_name_by_oid[oid_val] = (nsp, rname)
        for ext_relid, ext_attnum, ext_attname in h_ext_attrs.all():
            attname_by_rel[ext_relid][ext_attnum] = ext_attname

    pk_attnums: dict[int, set[int]] = defaultdict(set)
    pk_attnum_order: dict[int, tuple[int, ...]] = {}
    pk_name_by_rel: dict[int, str] = {}
    nn_by_col: dict[tuple[int, int], tuple[str, bool]] = {}
    cons_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    constraint_index_oids: set[int] = set()

    for row in con_rows:
        relid = as_int(row[0])
        conname = str(row[1])
        contype = str(row[2])
        convalidated = bool(row[3])
        conkey = _as_int_list(row[4])
        conindid = as_int(row[9])
        if conindid > 0:
            constraint_index_oids.add(conindid)
        if contype == "p":
            pk_attnums[relid].update(conkey)
            pk_attnum_order[relid] = tuple(conkey)
            pk_name_by_rel[relid] = conname
        elif contype == "n" and len(conkey) == 1:
            nn_by_col[(relid, conkey[0])] = (conname, convalidated)
        cons_by_rel[relid].append(row)

    idxs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in idx_rows:
        if as_int(row[1]) not in constraint_index_oids:
            idxs_by_rel[as_int(row[0])].append(row)

    part_by_rel: dict[int, tuple[str, list[int]]] = {
        relid: (strat, list(attrs)) for relid, strat, attrs in part_rows
    }

    code_attr = "code"
    live_seeds: dict[str, tuple[tuple[str, str], ...]] = {}
    for tname, pk_name, handle in seed_handles:
        pairs: list[tuple[str, str]] = []
        for inst in handle.all():
            raw_pk = getattr(inst, pk_name)
            pk_str = str(raw_pk.value) if isinstance(raw_pk, Enum) else str(raw_pk)
            pairs.append((pk_str, str(getattr(inst, code_attr))))
        live_seeds[tname] = tuple(sorted(pairs))

    tables: dict[str, TableSnapshot] = {}
    for rel in target_rels:
        relid = rel.oid
        col_map = attname_by_rel[relid]

        cols: list[ColumnSnapshot] = []
        for (
            _,
            raw_attnum,
            raw_attname,
            fmt_type,
            attnotnull,
            attidentity,
            attgenerated,
        ) in attrs_by_rel[relid]:
            attnum_i = as_int(raw_attnum)
            is_gen = bool(attgenerated)
            is_id = bool(attidentity)
            expr_raw = def_map.get((relid, attnum_i))
            nn_info = nn_by_col.get((relid, attnum_i))
            cols.append(
                ColumnSnapshot(
                    name=str(raw_attname),
                    pg_type=normalize_pg_type(str(fmt_type)),
                    nullable=not bool(attnotnull),
                    not_null_constraint=nn_info[0] if nn_info else None,
                    not_null_validated=nn_info[1] if nn_info else True,
                    primary_key=attnum_i in pk_attnums[relid],
                    identity=is_id,
                    default_sql=(
                        normalize_sql_expr(expr_raw) if (not is_gen and not is_id) else None
                    ),
                    generated_expr=normalize_sql_expr(expr_raw) if is_gen else None,
                    generated_stored=(attgenerated == "s"),
                )
            )

        fks: list[FkSnapshot] = []
        uniques: list[UniqueSnapshot] = []
        temporals: list[TemporalSnapshot] = []
        checks: list[CheckSnapshot] = []

        for (
            _,
            raw_conname,
            raw_contype,
            raw_convalidated,
            raw_conkey,
            confrelid,
            confkey,
            confdeltype,
            confdelsetcols,
            _,
            condef,
        ) in cons_by_rel[relid]:
            key_cols = tuple(col_map[n] for n in _as_int_list(raw_conkey) if n in col_map)
            if raw_contype == "f":
                ref_oid = as_int(confrelid)
                ref_schema, ref_table = rel_name_by_oid[ref_oid]
                ref_col_map = attname_by_rel[ref_oid]
                ref_cols = tuple(ref_col_map[n] for n in _as_int_list(confkey) if n in ref_col_map)
                setnull_cols = _as_int_list(confdelsetcols) if confdelsetcols is not None else None
                fks.append(
                    FkSnapshot(
                        name=str(raw_conname),
                        columns=key_cols,
                        ref_schema=ref_schema,
                        ref_table=ref_table,
                        ref_columns=ref_cols,
                        on_delete=_decode_confdeltype(str(confdeltype), setnull_cols, col_map),
                        validated=bool(raw_convalidated),
                    )
                )
            elif raw_contype in ("u", "p"):
                if _WITHOUT_OVERLAPS_RE.search(str(condef)) and key_cols:
                    temporals.append(
                        TemporalSnapshot(
                            name=str(raw_conname),
                            columns=key_cols[:-1],
                            range_column=key_cols[-1],
                            is_primary_key=(raw_contype == "p"),
                        )
                    )
                elif raw_contype == "u":
                    uniques.append(UniqueSnapshot(name=str(raw_conname), columns=key_cols))
            elif raw_contype == "c":
                checks.append(
                    CheckSnapshot(
                        name=str(raw_conname),
                        expr_sql=strip_check_wrapper(str(condef)),
                        validated=bool(raw_convalidated),
                    )
                )

        indexes: list[IndexSnapshot] = []
        unmanaged_indexes: list[UnmanagedIndexSnapshot] = []
        for (
            _,
            _,
            iname,
            indkey,
            indnatts,
            indnkeyatts,
            indisunique,
            _,
            indisvalid,
            indpred,
            amname,
            indexdef,
        ) in idxs_by_rel[relid]:
            am_str = str(amname)
            nkey = as_int(indnkeyatts)
            natts = as_int(indnatts)
            key_attnums = _as_int_list(indkey)[:nkey]
            if am_str != "btree":
                unmanaged_indexes.append(
                    UnmanagedIndexSnapshot(
                        name=str(iname),
                        access_method=am_str,
                        indexdef=str(indexdef),
                        reason=f"non_btree:{am_str}",
                    )
                )
                continue
            if any(n == 0 for n in key_attnums):
                unmanaged_indexes.append(
                    UnmanagedIndexSnapshot(
                        name=str(iname),
                        access_method=am_str,
                        indexdef=str(indexdef),
                        reason="expression_index",
                    )
                )
                continue
            if natts > nkey:
                unmanaged_indexes.append(
                    UnmanagedIndexSnapshot(
                        name=str(iname),
                        access_method=am_str,
                        indexdef=str(indexdef),
                        reason="include_columns",
                    )
                )
                continue
            icols = tuple(col_map[n] for n in key_attnums if n > 0 and n in col_map)
            indexes.append(
                IndexSnapshot(
                    name=str(iname),
                    columns=icols,
                    unique=bool(indisunique),
                    where_sql=normalize_sql_expr(str(indpred) if indpred is not None else None),
                    valid=bool(indisvalid),
                )
            )

        part_spec: PartitionSnapshot | None = None
        if relid in part_by_rel:
            pstrat, pattrs = part_by_rel[relid]
            pcols = tuple(col_map[n] for n in pattrs if n > 0 and n in col_map)
            part_spec = PartitionSnapshot(
                strategy=_PART_STRATEGIES.get(pstrat, pstrat.upper()),
                columns=pcols,
            )

        ordered_pk_cols = tuple(col_map[n] for n in pk_attnum_order.get(relid, ()) if n in col_map)
        tables[rel.relname] = TableSnapshot(
            name=rel.relname,
            columns=tuple(cols),
            primary_key_columns=ordered_pk_cols,
            primary_key_name=pk_name_by_rel.get(relid),
            foreign_keys=tuple(sorted(fks, key=lambda f: f.name)),
            unique_constraints=tuple(sorted(uniques, key=lambda u: u.name)),
            checks=tuple(sorted(checks, key=lambda c: c.name)),
            temporal_constraints=tuple(sorted(temporals, key=lambda t: t.name)),
            indexes=tuple(sorted(indexes, key=lambda i: i.name)),
            unmanaged_indexes=tuple(sorted(unmanaged_indexes, key=lambda i: i.name)),
            partition_by=part_spec,
            type_seeds=live_seeds.get(rel.relname, ()),
        )
    return SchemaSnapshot(schema=schema, tables=tables)
