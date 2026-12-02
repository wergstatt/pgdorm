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
from pgdorm.migrate._catalog._pooler import (
    catalog_pipeline,
    decode_indoptions,
    unmanaged_index_reason,
)
from pgdorm.migrate._catalog._view_deps import build_view_deps_query, parse_view_deps
from pgdorm.model import PgValue, Table
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import PipeHandle, Pool, Transaction

_CHECK_WRAP_RE = re.compile(r"^CHECK\s*\((.*)\)(?:\s+NOT\s+VALID)?$", re.IGNORECASE | re.DOTALL)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_FALSE = False
_PART_STRATEGIES = frozendict({"r": "RANGE", "l": "LIST", "h": "HASH"})
_FK_ACTIONS = frozendict({"r": "RESTRICT", "c": "CASCADE", "d": "SET DEFAULT"})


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
    if code == "n":
        if not setnull_attnums:
            return "SET NULL"
        names = ", ".join(
            quote_ident(col_by_attnum[n]) for n in setnull_attnums if n in col_by_attnum
        )
        return f"SET NULL ({names})"
    return _FK_ACTIONS.get(code)  # `a` (NO ACTION) is PostgreSQL's default: no clause


async def _resolve_external_fk_targets(
    conn: Pool | Transaction,
    con_rows: Sequence[ResultRow],
    rel_name_by_oid: dict[int, tuple[str, str]],
    attname_by_rel: dict[int, dict[int, str]],
) -> None:
    """Resolve cross-schema FK targets in 1 optional pipelined wave (0 RTTs if same-schema)."""
    ext_ref_oids = sorted(
        {
            as_int(row[5])
            for row in con_rows
            if row[2] == "f" and as_int(row[5]) > 0 and as_int(row[5]) not in rel_name_by_oid
        }
    )
    if not ext_ref_oids:
        return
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


type _IndexedConstraints = tuple[
    dict[int, tuple[int, ...]],
    dict[int, str],
    dict[tuple[int, int], tuple[str, bool]],
    dict[int, list[ResultRow]],
    set[int],
]
type _TableConstraints = tuple[
    tuple[FkSnapshot, ...],
    tuple[UniqueSnapshot, ...],
    tuple[TemporalSnapshot, ...],
    tuple[CheckSnapshot, ...],
]


def _index_constraints(con_rows: Sequence[ResultRow]) -> _IndexedConstraints:
    pk_order: dict[int, tuple[int, ...]] = {}
    pk_name_by_rel: dict[int, str] = {}
    nn_by_col: dict[tuple[int, int], tuple[str, bool]] = {}
    cons_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    con_idx_oids: set[int] = set()
    for row in con_rows:
        relid, conname, contype = as_int(row[0]), str(row[1]), str(row[2])
        conkey, conindid = _as_int_list(row[4]), as_int(row[9])
        if conindid > 0:
            con_idx_oids.add(conindid)
        if contype == "p":
            pk_order[relid], pk_name_by_rel[relid] = tuple(conkey), conname
        elif contype == "n" and len(conkey) == 1:
            nn_by_col[(relid, conkey[0])] = (conname, bool(row[3]))
        cons_by_rel[relid].append(row)
    return pk_order, pk_name_by_rel, nn_by_col, cons_by_rel, con_idx_oids


def _extract_live_seeds(
    seed_handles: Sequence[tuple[str, str, PipeHandle[Table]]],
) -> dict[str, tuple[tuple[str, str], ...]]:
    code_attr = "code"
    return {
        tname: tuple(
            sorted(
                (
                    str(raw_pk.value)
                    if isinstance((raw_pk := getattr(inst, pk_name)), Enum)
                    else str(raw_pk),
                    str(getattr(inst, code_attr)),
                )
                for inst in handle.all()
            )
        )
        for tname, pk_name, handle in seed_handles
    }


def _build_table_columns(
    relid: int,
    attr_rows: Sequence[ResultRow],
    def_map: dict[tuple[int, int], str],
    pk_nums: set[int],
    nn_by_col: dict[tuple[int, int], tuple[str, bool]],
) -> tuple[ColumnSnapshot, ...]:
    return tuple(
        ColumnSnapshot(
            name=str(row[2]),
            pg_type=normalize_pg_type(str(row[3])),
            nullable=not bool(row[4]),
            not_null_constraint=nn_info[0] if nn_info else None,
            not_null_validated=nn_info[1] if nn_info else True,
            primary_key=attnum_i in pk_nums,
            identity=is_id,
            default_sql=normalize_sql_expr(expr_raw) if (not is_gen and not is_id) else None,
            generated_expr=normalize_sql_expr(expr_raw) if is_gen else None,
            generated_stored=(row[6] == "s"),
        )
        for row in attr_rows
        for attnum_i, is_id, is_gen in ((as_int(row[1]), bool(row[5]), bool(row[6])),)
        for expr_raw, nn_info in (
            (def_map.get((relid, attnum_i)), nn_by_col.get((relid, attnum_i))),
        )
    )


def _build_table_constraints(
    con_rows: Sequence[ResultRow],
    col_map: dict[int, str],
    rel_name_by_oid: dict[int, tuple[str, str]],
    attname_by_rel: dict[int, dict[int, str]],
) -> _TableConstraints:
    fks: list[FkSnapshot] = []
    uniques: list[UniqueSnapshot] = []
    temporals: list[TemporalSnapshot] = []
    checks: list[CheckSnapshot] = []
    for row in con_rows:
        conname, contype, convalidated = str(row[1]), str(row[2]), bool(row[3])
        key_cols = tuple(col_map[n] for n in _as_int_list(row[4]) if n in col_map)
        if contype == "f":
            ref_oid = as_int(row[5])
            ref_schema, ref_table = rel_name_by_oid[ref_oid]
            ref_col_map = attname_by_rel[ref_oid]
            ref_cols = tuple(ref_col_map[n] for n in _as_int_list(row[6]) if n in ref_col_map)
            setnull_cols = _as_int_list(row[8]) if row[8] is not None else None
            fks.append(
                FkSnapshot(
                    name=conname,
                    columns=key_cols,
                    ref_schema=ref_schema,
                    ref_table=ref_table,
                    ref_columns=ref_cols,
                    on_delete=_decode_confdeltype(str(row[7]), setnull_cols, col_map),
                    validated=convalidated,
                )
            )
        elif contype in ("u", "p"):
            if _WITHOUT_OVERLAPS_RE.search(str(row[10])) and key_cols:
                temporals.append(
                    TemporalSnapshot(
                        name=conname,
                        columns=key_cols[:-1],
                        range_column=key_cols[-1],
                        is_primary_key=(contype == "p"),
                    )
                )
            elif contype == "u":
                uniques.append(UniqueSnapshot(name=conname, columns=key_cols))
        elif contype == "c":
            checks.append(
                CheckSnapshot(
                    name=conname, expr_sql=strip_check_wrapper(str(row[10])), validated=convalidated
                )
            )
    return (
        tuple(sorted(fks, key=lambda f: f.name)),
        tuple(sorted(uniques, key=lambda u: u.name)),
        tuple(sorted(temporals, key=lambda t: t.name)),
        tuple(sorted(checks, key=lambda c: c.name)),
    )


def _classify_table_indexes(
    idx_rows: Sequence[ResultRow], col_map: dict[int, str]
) -> tuple[tuple[IndexSnapshot, ...], tuple[UnmanagedIndexSnapshot, ...]]:
    indexes: list[IndexSnapshot] = []
    unmanaged: list[UnmanagedIndexSnapshot] = []
    for row in idx_rows:
        iname, am_str, nkey, natts = str(row[2]), str(row[10]), as_int(row[5]), as_int(row[4])
        key_attnums = _as_int_list(row[3])[:nkey]
        reason = unmanaged_index_reason(am_str, key_attnums, natts, nkey)
        if reason is not None:
            unmanaged.append(
                UnmanagedIndexSnapshot(
                    name=iname, access_method=am_str, indexdef=str(row[11]), reason=reason
                )
            )
            continue
        indexes.append(
            IndexSnapshot(
                name=iname,
                columns=tuple(col_map[n] for n in key_attnums if n > 0 and n in col_map),
                column_orders=decode_indoptions(
                    _as_int_list(row[12]) if len(row) > 12 else [], nkey
                ),
                unique=bool(row[6]),
                where_sql=normalize_sql_expr(str(row[9]) if row[9] is not None else None),
                valid=bool(row[8]),
            )
        )
    return tuple(sorted(indexes, key=lambda i: i.name)), tuple(
        sorted(unmanaged, key=lambda i: i.name)
    )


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
    async with catalog_pipeline(conn) as pipe:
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
                PgIndex.indoption,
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
        h_vdeps = pipe.add(build_view_deps_query(table_oids))
        for tbl in type_tables:
            if tbl.__pg_is_type_table__ and tbl.__pg_table__ in present_names:
                pk_name = f"{tbl.__pg_table__}_id"
                pk_col = tbl.__pg_columns__[pk_name]
                seed_handles.append(
                    (tbl.__pg_table__, pk_name, pipe.add(select(tbl).order_by(pk_col.asc())))
                )

    def_map = {(as_int(r[0]), as_int(r[1])): str(r[2]) for r in h_defs.all()}
    con_rows = h_cons.all()
    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in h_attrs.all():
        relid = as_int(row[0])
        attname_by_rel[relid][as_int(row[1])] = str(row[2])
        attrs_by_rel[relid].append(row)
    await _resolve_external_fk_targets(conn, con_rows, rel_name_by_oid, attname_by_rel)

    pk_order, pk_names, nn_by_col, cons_by_rel, con_idx_oids = _index_constraints(con_rows)
    idxs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for idx_row in h_idxs.all():
        if as_int(idx_row[1]) not in con_idx_oids:
            idxs_by_rel[as_int(idx_row[0])].append(idx_row)
    part_by_rel = {relid: (strat, list(attrs)) for relid, strat, attrs in h_parts.all()}
    live_seeds = _extract_live_seeds(seed_handles)
    tables: dict[str, TableSnapshot] = {}
    for rel in target_rels:
        relid, col_map = rel.oid, attname_by_rel[rel.oid]
        pk_nums = pk_order.get(relid, ())
        fks, uniques, temporals, checks = _build_table_constraints(
            cons_by_rel[relid], col_map, rel_name_by_oid, attname_by_rel
        )
        indexes, unmanaged = _classify_table_indexes(idxs_by_rel[relid], col_map)
        part_spec = (
            PartitionSnapshot(
                strategy=_PART_STRATEGIES.get(part_by_rel[relid][0], part_by_rel[relid][0].upper()),
                columns=tuple(col_map[n] for n in part_by_rel[relid][1] if n > 0 and n in col_map),
            )
            if relid in part_by_rel
            else None
        )
        tables[rel.relname] = TableSnapshot(
            name=rel.relname,
            columns=_build_table_columns(
                relid, attrs_by_rel[relid], def_map, set(pk_nums), nn_by_col
            ),
            primary_key_columns=tuple(col_map[n] for n in pk_nums if n in col_map),
            primary_key_name=pk_names.get(relid),
            foreign_keys=fks,
            unique_constraints=uniques,
            checks=checks,
            temporal_constraints=temporals,
            indexes=indexes,
            unmanaged_indexes=unmanaged,
            partition_by=part_spec,
            type_seeds=live_seeds.get(rel.relname, ()),
        )
    vdeps = parse_view_deps(h_vdeps.all(), rel_name_by_oid, attname_by_rel)
    return SchemaSnapshot(schema=schema, tables=tables, view_dependencies=vdeps)
