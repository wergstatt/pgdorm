import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from enum import Enum

from pgdorm._pgdorm import RustCompiledDdl
from pgdorm.migrate._catalog import (
    PgAttrdef,
    PgAttribute,
    PgClass,
    PgConstraint,
    PgIndex,
    PgNamespace,
    PgPartitionedTable,
)
from pgdorm.migrate._models import (
    CheckSnapshot,
    ColumnSnapshot,
    FkSnapshot,
    IndexSnapshot,
    PartitionSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    TemporalSnapshot,
    UniqueSnapshot,
    clamp_pg_ident,
    normalize_pg_type,
    normalize_sql_expr,
    quote_ident,
)
from pgdorm.model import PgValue, StiVariantInfo, Table, validate_schema_set
from pgdorm.query import ResultRow, func, select
from pgdorm.runtime import PipeHandle, Pool, Transaction


def _as_int(v: PgValue) -> int:
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    raise TypeError(f"Expected integer catalog value, got {v!r}")  # pragma: no cover


def _as_int_list(v: PgValue) -> list[int]:
    raw: PgValue = v or ()
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return [_as_int(n) for n in raw]
    raise TypeError(f"Expected integer sequence catalog value, got {v!r}")  # pragma: no cover


_CHECK_WRAP_RE = re.compile(r"^CHECK\s*\((.*)\)(?:\s+NOT\s+VALID)?$", re.IGNORECASE | re.DOTALL)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)
_FALSE = False
_PART_STRATEGIES: dict[str, str] = {"r": "RANGE", "l": "LIST", "h": "HASH"}


def _strip_check_wrapper(condef: str) -> str:
    m = _CHECK_WRAP_RE.match(condef.strip())
    inner = m.group(1) if m else condef
    return normalize_sql_expr(inner) or inner


def _is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


def _canonical_on_delete(action: str | None, cols: tuple[str, ...]) -> str | None:
    if not action:
        return None
    norm = action.strip().lower().replace(" ", "_")
    if norm == "no_action":
        return None
    if norm == "cascade":
        return "CASCADE"
    if norm == "restrict":
        return "RESTRICT"
    if norm == "set_default":  # pragma: no cover - pg.fk restricts on_delete to ReferentialAction
        return "SET DEFAULT"
    if norm == "set_null":
        if cols:
            cols_sql = ", ".join(quote_ident(c) for c in cols)
            return f"SET NULL ({cols_sql})"
        return "SET NULL"
    return action.upper()  # pragma: no cover - defensive fallback for non-standard action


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


def snapshot_from_tables(*tables: type[Table], schema: str) -> SchemaSnapshot:
    """Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection."""
    validate_schema_set(tables)
    table_snaps: dict[str, TableSnapshot] = {}
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        if isinstance(tbl.__pg_inheritance__, StiVariantInfo):
            continue
        spec = tbl._to_ir_spec()
        pk_cols = tuple(c.name for c in spec.columns if c.primary_key)

        cols: list[ColumnSnapshot] = []
        uniques: list[UniqueSnapshot] = []
        covered_prefixes: list[tuple[str, ...]] = []
        if pk_cols:
            covered_prefixes.append(pk_cols)

        for c in spec.columns:
            cols.append(
                ColumnSnapshot(
                    name=c.name,
                    pg_type=normalize_pg_type(c.pg_type),
                    nullable=c.nullable,
                    not_null_constraint=(
                        None if c.nullable else clamp_pg_ident(f"{spec.name}_{c.name}_not_null")
                    ),
                    not_null_validated=True,
                    primary_key=c.primary_key,
                    identity=c.identity,
                    default_sql=normalize_sql_expr(c.default_sql),
                    generated_expr=(
                        normalize_sql_expr(c.generated.expr_sql) if c.generated else None
                    ),
                    generated_stored=bool(c.generated.stored) if c.generated else False,
                )
            )
            if c.unique and not (len(pk_cols) == 1 and pk_cols[0] == c.name):
                uniques.append(
                    UniqueSnapshot(
                        name=clamp_pg_ident(f"{spec.name}_{c.name}_key"),
                        columns=(c.name,),
                    )
                )
                covered_prefixes.append((c.name,))

        for uq in spec.unique_constraints:
            uq_name = uq.name or clamp_pg_ident(f"{spec.name}_{'_'.join(uq.columns)}_key")
            uniques.append(UniqueSnapshot(name=uq_name, columns=uq.columns))
            covered_prefixes.append(uq.columns)

        temporals: list[TemporalSnapshot] = []
        for tc in spec.temporal_constraints:
            suffix = "pkey" if tc.is_primary_key else "key"
            tc_name = tc.name or clamp_pg_ident(
                f"{spec.name}_{'_'.join((*tc.columns, tc.range_column))}_{suffix}"
            )
            temporals.append(
                TemporalSnapshot(
                    name=tc_name,
                    columns=tc.columns,
                    range_column=tc.range_column,
                    is_primary_key=tc.is_primary_key,
                )
            )

        fks: list[FkSnapshot] = []
        indexes: list[IndexSnapshot] = []
        added_fk_prefixes: list[tuple[str, ...]] = []
        col_by_name = {c.name: c for c in cols}

        for idx_spec in spec.indexes:
            norm_where = normalize_sql_expr(idx_spec.where_sql)
            indexes.append(
                IndexSnapshot(
                    name=clamp_pg_ident(idx_spec.name),
                    columns=idx_spec.columns,
                    unique=idx_spec.unique,
                    where_sql=norm_where,
                    valid=True,
                )
            )
            if norm_where is None and idx_spec.columns:
                covered_prefixes.append(idx_spec.columns)

        for fk_spec in spec.foreign_keys:
            fk_name = fk_spec.name or clamp_pg_ident(
                f"{spec.name}_{'_'.join(fk_spec.columns)}_fkey"
            )
            on_del = _canonical_on_delete(fk_spec.on_delete, fk_spec.on_delete_columns)
            fks.append(
                FkSnapshot(
                    name=fk_name,
                    columns=fk_spec.columns,
                    ref_schema=fk_spec.ref_schema or schema,
                    ref_table=fk_spec.ref_table,
                    ref_columns=fk_spec.ref_columns,
                    on_delete=on_del,
                    validated=True,
                )
            )
            if fk_spec.auto_index and fk_spec.columns:
                already = any(_is_leftmost_prefix(fk_spec.columns, p) for p in covered_prefixes)
                already = already or any(
                    _is_leftmost_prefix(fk_spec.columns, p) for p in added_fk_prefixes
                )
                if not already:
                    where_sql = None
                    if len(fk_spec.columns) == 1 and col_by_name[fk_spec.columns[0]].nullable:
                        where_sql = normalize_sql_expr(
                            f"{quote_ident(fk_spec.columns[0])} IS NOT NULL"
                        )
                    idx_name = clamp_pg_ident(f"idx_{spec.name}_{'_'.join(fk_spec.columns)}")
                    indexes.append(
                        IndexSnapshot(
                            name=idx_name,
                            columns=fk_spec.columns,
                            unique=False,
                            where_sql=where_sql,
                            valid=True,
                        )
                    )
                    added_fk_prefixes.append(fk_spec.columns)

        checks = tuple(
            CheckSnapshot(
                name=chk.name or clamp_pg_ident(f"{spec.name}_check_{i}"),
                expr_sql=normalize_sql_expr(chk.expr_sql) or chk.expr_sql,
                validated=True,
            )
            for i, chk in enumerate(spec.checks, start=1)
        )

        part = (
            PartitionSnapshot(
                strategy=spec.partition_by.strategy.upper(),
                columns=spec.partition_by.columns,
            )
            if spec.partition_by is not None
            else None
        )

        seeds = tuple(
            sorted((str(member.value), code) for member, code in tbl.__pg_type_seeds__)
            if tbl.__pg_is_type_table__ and tbl.__pg_type_seeds__
            else ()
        )

        table_snaps[spec.name] = TableSnapshot(
            name=spec.name,
            columns=tuple(cols),
            foreign_keys=tuple(sorted(fks, key=lambda f: f.name)),
            unique_constraints=tuple(sorted(uniques, key=lambda u: u.name)),
            checks=tuple(sorted(checks, key=lambda c: c.name)),
            temporal_constraints=tuple(sorted(temporals, key=lambda t: t.name)),
            indexes=tuple(sorted(indexes, key=lambda i: i.name)),
            partition_by=part,
            type_seeds=seeds,
        )
    return SchemaSnapshot(schema=schema, tables=table_snaps)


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
                PgIndex.indnkeyatts,
                PgIndex.indisunique,
                PgIndex.indisprimary,
                PgIndex.indisvalid,
                func("pg_catalog.pg_get_expr", PgIndex.indpred, PgIndex.indrelid),
            )
            .join(idx_cls, via=PgIndex.indexrelid)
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
        (_as_int(relid), _as_int(attnum)): str(expr) for relid, attnum, expr in h_defs.all()
    }
    con_rows = h_cons.all()
    idx_rows = h_idxs.all()
    part_rows = h_parts.all()

    # Build attnum -> attname map for local tables.
    attname_by_rel: dict[int, dict[int, str]] = defaultdict(dict)
    attrs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in attr_rows:
        relid, attnum, attname = _as_int(row[0]), _as_int(row[1]), str(row[2])
        attname_by_rel[relid][attnum] = attname
        attrs_by_rel[relid].append(row)

    # Resolve any cross-schema FK targets in 1 optional pipelined wave (0 RTTs if same-schema!).
    ext_ref_oids = sorted(
        {
            _as_int(row[5])
            for row in con_rows
            if row[2] == "f" and _as_int(row[5]) > 0 and _as_int(row[5]) not in rel_name_by_oid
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

    # Group constraints, constraint-backing index OIDs, indexes, partitions, and seeds.
    pk_attnums: dict[int, set[int]] = defaultdict(set)
    nn_by_col: dict[tuple[int, int], tuple[str, bool]] = {}
    cons_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    constraint_index_oids: set[int] = set()

    for row in con_rows:
        relid = _as_int(row[0])
        conname = str(row[1])
        contype = str(row[2])
        convalidated = bool(row[3])
        conkey = _as_int_list(row[4])
        conindid = _as_int(row[9])
        if conindid > 0:
            constraint_index_oids.add(conindid)
        if contype == "p":
            pk_attnums[relid].update(conkey)
        elif contype == "n" and len(conkey) == 1:
            nn_by_col[(relid, conkey[0])] = (conname, convalidated)
        cons_by_rel[relid].append(row)

    idxs_by_rel: dict[int, list[ResultRow]] = defaultdict(list)
    for row in idx_rows:
        if _as_int(row[1]) not in constraint_index_oids:
            idxs_by_rel[_as_int(row[0])].append(row)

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

    # Assemble canonical TableSnapshots in pure Python.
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
            attnum_i = _as_int(raw_attnum)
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
                ref_oid = _as_int(confrelid)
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
                        expr_sql=_strip_check_wrapper(str(condef)),
                        validated=bool(raw_convalidated),
                    )
                )

        indexes: list[IndexSnapshot] = []
        for _, _, iname, indkey, indnkeyatts, indisunique, _, indisvalid, indpred in idxs_by_rel[
            relid
        ]:
            key_attnums = _as_int_list(indkey)[: _as_int(indnkeyatts)]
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

        tables[rel.relname] = TableSnapshot(
            name=rel.relname,
            columns=tuple(cols),
            foreign_keys=tuple(sorted(fks, key=lambda f: f.name)),
            unique_constraints=tuple(sorted(uniques, key=lambda u: u.name)),
            checks=tuple(sorted(checks, key=lambda c: c.name)),
            temporal_constraints=tuple(sorted(temporals, key=lambda t: t.name)),
            indexes=tuple(sorted(indexes, key=lambda i: i.name)),
            partition_by=part_spec,
            type_seeds=live_seeds.get(rel.relname, ()),
        )
    return SchemaSnapshot(schema=schema, tables=tables)


class _RollbackScratch(Exception):
    pass


async def canonicalize_snapshot_with_pg(pool: Pool, desired: SchemaSnapshot) -> SchemaSnapshot:
    """Canonicalize CHECK/DEFAULT/generated expressions via PG 18 inside a rolled-back temp tx."""
    targets = [
        tbl
        for tbl in desired.tables.values()
        if tbl.checks
        or any(c.default_sql is not None or c.generated_expr is not None for c in tbl.columns)
    ]
    if not targets:
        return desired

    scratch_to_orig: dict[str, str] = {}
    canon_defs: dict[tuple[str, str], str] = {}
    canon_checks: dict[tuple[str, str], str] = {}
    try:
        async with pool.transaction() as tx:
            for idx, tbl in enumerate(targets):
                scratch_name = f"_pgdorm_canon_{idx}"
                scratch_to_orig[scratch_name] = tbl.name
                col_specs = [
                    (
                        c.name,
                        c.pg_type,
                        c.nullable,
                        c.identity,
                        c.default_sql,
                        c.generated_expr,
                        c.generated_stored,
                    )
                    for c in tbl.columns
                ]
                chk_specs = [(chk.name, chk.expr_sql) for chk in tbl.checks]
                ddl = RustCompiledDdl.create_temp_scratch(scratch_name, col_specs, chk_specs)
                await tx._execute_ddl(ddl)

            scratch_names = list(scratch_to_orig)
            rels = await tx.all(
                select(PgClass).where(
                    (PgClass.relnamespace == func("pg_catalog.pg_my_temp_schema"))
                    & PgClass.relname.in_any(scratch_names)
                )
            )
            oid_to_orig = {r.oid: scratch_to_orig[r.relname] for r in rels}
            rel_oids = list(oid_to_orig)
            if rel_oids:  # pragma: no branch - scratch tables were just created
                attr_rows = await tx.all(
                    select(PgAttribute)
                    .columns(PgAttribute.attrelid, PgAttribute.attnum, PgAttribute.attname)
                    .where(
                        PgAttribute.attrelid.in_any(rel_oids)
                        & (PgAttribute.attnum > 0)
                        & (PgAttribute.attisdropped == _FALSE)
                    )
                )
                attname = {(r, n): name for r, n, name in attr_rows}
                def_rows = await tx.all(
                    select(PgAttrdef)
                    .columns(
                        PgAttrdef.adrelid,
                        PgAttrdef.adnum,
                        func("pg_catalog.pg_get_expr", PgAttrdef.adbin, PgAttrdef.adrelid),
                    )
                    .where(PgAttrdef.adrelid.in_any(rel_oids))
                )
                for r_raw, n_raw, expr in def_rows:
                    tname = oid_to_orig[_as_int(r_raw)]
                    cname = attname[(_as_int(r_raw), _as_int(n_raw))]
                    norm = normalize_sql_expr(str(expr))
                    if norm is not None:  # pragma: no branch
                        canon_defs[(tname, cname)] = norm

                chk_rows = await tx.all(
                    select(PgConstraint)
                    .columns(
                        PgConstraint.conrelid,
                        PgConstraint.conname,
                        func("pg_catalog.pg_get_constraintdef", PgConstraint.oid),
                    )
                    .where(PgConstraint.conrelid.in_any(rel_oids) & (PgConstraint.contype == "c"))
                )
                for r_raw, conname, condef in chk_rows:
                    tname = oid_to_orig[_as_int(r_raw)]
                    canon_checks[(tname, str(conname))] = _strip_check_wrapper(str(condef))
            raise _RollbackScratch
    except _RollbackScratch:
        pass

    new_tables: dict[str, TableSnapshot] = {}
    for tname, tbl in desired.tables.items():
        new_cols = tuple(
            replace(
                c,
                default_sql=canon_defs.get((tname, c.name), c.default_sql)
                if (c.default_sql is not None and not c.identity and c.generated_expr is None)
                else c.default_sql,
                generated_expr=canon_defs.get((tname, c.name), c.generated_expr)
                if c.generated_expr is not None
                else None,
            )
            for c in tbl.columns
        )
        new_checks = tuple(
            replace(chk, expr_sql=canon_checks.get((tname, chk.name), chk.expr_sql))
            for chk in tbl.checks
        )
        new_tables[tname] = replace(tbl, columns=new_cols, checks=new_checks)
    return SchemaSnapshot(schema=desired.schema, tables=new_tables)
