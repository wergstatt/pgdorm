import json
import re
from collections.abc import Sequence

from pgdorm._pgdorm import RustCompiledQuery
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
from pgdorm.runtime import Pool, Transaction
from pgdorm.schema import Table

_INTROSPECT_SQL = """
WITH target_tables AS (
    SELECT c.oid, c.relname, c.relkind
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = $1
      AND c.relkind IN ('r', 'p')
      AND NOT c.relispartition
      AND NOT (c.relname = ANY($2))
),
cols AS (
    SELECT
        t.oid AS relid,
        jsonb_agg(
            jsonb_build_object(
                'name', a.attname,
                'pg_type', pg_catalog.format_type(a.atttypid, a.atttypmod),
                'nullable', NOT a.attnotnull,
                'not_null_constraint', nn.conname,
                'not_null_validated', COALESCE(nn.convalidated, TRUE),
                'primary_key', COALESCE(pk.is_pk, FALSE),
                'identity', a.attidentity <> '',
                'default_sql', CASE WHEN a.attgenerated = '' AND a.attidentity = ''
                    THEN pg_catalog.pg_get_expr(ad.adbin, ad.adrelid)
                    ELSE NULL END,
                'generated_expr', CASE WHEN a.attgenerated <> ''
                    THEN pg_catalog.pg_get_expr(ad.adbin, ad.adrelid)
                    ELSE NULL END,
                'generated_stored', a.attgenerated = 's'
            ) ORDER BY a.attnum
        ) AS columns_json
    FROM target_tables t
    JOIN pg_catalog.pg_attribute a ON a.attrelid = t.oid
        AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
    LEFT JOIN LATERAL (
        SELECT c.conname, c.convalidated
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = t.oid
          AND c.contype = 'n'
          AND c.conkey = ARRAY[a.attnum]
        LIMIT 1
    ) nn ON TRUE
    LEFT JOIN LATERAL (
        SELECT TRUE AS is_pk
        FROM pg_catalog.pg_constraint c
        WHERE c.conrelid = t.oid
          AND c.contype = 'p'
          AND a.attnum = ANY(c.conkey)
        LIMIT 1
    ) pk ON TRUE
    GROUP BY t.oid
),
fks AS (
    SELECT
        c.conrelid AS relid,
        jsonb_agg(
            jsonb_build_object(
                'name', c.conname,
                'columns', (
                    SELECT jsonb_agg(a.attname ORDER BY u.ord)
                    FROM unnest(c.conkey) WITH ORDINALITY AS u(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = c.conrelid AND a.attnum = u.attnum
                ),
                'ref_schema', rn.nspname,
                'ref_table', rc.relname,
                'ref_columns', (
                    SELECT jsonb_agg(a.attname ORDER BY u.ord)
                    FROM unnest(c.confkey) WITH ORDINALITY AS u(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = c.confrelid AND a.attnum = u.attnum
                ),
                'on_delete', CASE c.confdeltype
                    WHEN 'a' THEN NULL
                    WHEN 'r' THEN 'RESTRICT'
                    WHEN 'c' THEN 'CASCADE'
                    WHEN 'd' THEN 'SET DEFAULT'
                    WHEN 'n' THEN CASE
                        WHEN c.confdelsetcols IS NOT NULL
                             AND array_length(c.confdelsetcols, 1) > 0
                        THEN 'SET NULL (' || (
                            SELECT string_agg(quote_ident(a.attname), ', ' ORDER BY u.ord)
                            FROM unnest(c.confdelsetcols) WITH ORDINALITY AS u(attnum, ord)
                            JOIN pg_catalog.pg_attribute a
                              ON a.attrelid = c.conrelid AND a.attnum = u.attnum
                        ) || ')'
                        ELSE 'SET NULL'
                    END
                END,
                'validated', c.convalidated
            ) ORDER BY c.conname
        ) AS fks_json
    FROM pg_catalog.pg_constraint c
    JOIN target_tables t ON t.oid = c.conrelid
    JOIN pg_catalog.pg_class rc ON rc.oid = c.confrelid
    JOIN pg_catalog.pg_namespace rn ON rn.oid = rc.relnamespace
    WHERE c.contype = 'f'
    GROUP BY c.conrelid
),
uniques AS (
    SELECT
        c.conrelid AS relid,
        jsonb_agg(
            jsonb_build_object(
                'name', c.conname,
                'columns', (
                    SELECT jsonb_agg(a.attname ORDER BY u.ord)
                    FROM unnest(c.conkey) WITH ORDINALITY AS u(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = c.conrelid AND a.attnum = u.attnum
                ),
                'condef', pg_catalog.pg_get_constraintdef(c.oid),
                'contype', c.contype::text
            ) ORDER BY c.conname
        ) AS uniq_json
    FROM pg_catalog.pg_constraint c
    JOIN target_tables t ON t.oid = c.conrelid
    WHERE c.contype IN ('u', 'p')
    GROUP BY c.conrelid
),
checks AS (
    SELECT
        c.conrelid AS relid,
        jsonb_agg(
            jsonb_build_object(
                'name', c.conname,
                'expr_sql', pg_catalog.pg_get_constraintdef(c.oid),
                'validated', c.convalidated
            ) ORDER BY c.conname
        ) AS checks_json
    FROM pg_catalog.pg_constraint c
    JOIN target_tables t ON t.oid = c.conrelid
    WHERE c.contype = 'c'
    GROUP BY c.conrelid
),
idxs AS (
    SELECT
        pi.indrelid AS relid,
        jsonb_agg(
            jsonb_build_object(
                'name', ic.relname,
                'columns', COALESCE((
                    SELECT jsonb_agg(a.attname ORDER BY u.ord)
                    FROM unnest(pi.indkey::int2[]) WITH ORDINALITY AS u(attnum, ord)
                    JOIN pg_catalog.pg_attribute a
                      ON a.attrelid = pi.indrelid AND a.attnum = u.attnum
                    WHERE u.attnum > 0 AND u.ord <= pi.indnkeyatts
                ), '[]'::jsonb),
                'unique', pi.indisunique,
                'where_sql', pg_catalog.pg_get_expr(pi.indpred, pi.indrelid),
                'valid', pi.indisvalid
            ) ORDER BY ic.relname
        ) AS idxs_json
    FROM pg_catalog.pg_index pi
    JOIN target_tables t ON t.oid = pi.indrelid
    JOIN pg_catalog.pg_class ic ON ic.oid = pi.indexrelid
    WHERE NOT pi.indisprimary
      AND NOT EXISTS (
          SELECT 1 FROM pg_catalog.pg_constraint pc
          WHERE pc.conindid = pi.indexrelid
      )
    GROUP BY pi.indrelid
),
parts AS (
    SELECT
        pt.partrelid AS relid,
        jsonb_build_object(
            'strategy', CASE pt.partstrat
                WHEN 'r' THEN 'RANGE'
                WHEN 'l' THEN 'LIST'
                WHEN 'h' THEN 'HASH'
            END,
            'columns', (
                SELECT jsonb_agg(a.attname ORDER BY u.ord)
                FROM unnest(pt.partattrs::int2[]) WITH ORDINALITY AS u(attnum, ord)
                JOIN pg_catalog.pg_attribute a
                  ON a.attrelid = pt.partrelid AND a.attnum = u.attnum
                WHERE u.attnum > 0
            )
        ) AS part_json
    FROM pg_catalog.pg_partitioned_table pt
    JOIN target_tables t ON t.oid = pt.partrelid
)
SELECT COALESCE(
    jsonb_object_agg(
        t.relname,
        jsonb_build_object(
            'name', t.relname,
            'columns', COALESCE(cols.columns_json, '[]'::jsonb),
            'foreign_keys', COALESCE(fks.fks_json, '[]'::jsonb),
            'uniq_and_pk', COALESCE(uniques.uniq_json, '[]'::jsonb),
            'checks', COALESCE(checks.checks_json, '[]'::jsonb),
            'indexes', COALESCE(idxs.idxs_json, '[]'::jsonb),
            'partition_by', parts.part_json
        )
    ),
    '{}'::jsonb
)::text
FROM target_tables t
LEFT JOIN cols ON cols.relid = t.oid
LEFT JOIN fks ON fks.relid = t.oid
LEFT JOIN uniques ON uniques.relid = t.oid
LEFT JOIN checks ON checks.relid = t.oid
LEFT JOIN idxs ON idxs.relid = t.oid
LEFT JOIN parts ON parts.relid = t.oid
""".strip()

_CHECK_WRAP_RE = re.compile(r"^CHECK\s*\((.*)\)(?:\s+NOT\s+VALID)?$", re.IGNORECASE | re.DOTALL)
_WITHOUT_OVERLAPS_RE = re.compile(r"WITHOUT\s+OVERLAPS", re.IGNORECASE)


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
    if norm == "set_default":
        return "SET DEFAULT"
    if norm == "set_null":
        if cols:
            cols_sql = ", ".join(quote_ident(c) for c in cols)
            return f"SET NULL ({cols_sql})"
        return "SET NULL"
    return action.upper()


def snapshot_from_tables(*tables: type[Table], schema: str) -> SchemaSnapshot:
    """Convert `pg.Table` classes into a canonical `SchemaSnapshot` matching live introspection."""
    table_snaps: dict[str, TableSnapshot] = {}
    for tbl in tables:
        if tbl.__pg_abstract__ or tbl.__pg_read_only__ or tbl.__pg_temp_mode__ is not None:
            continue
        if tbl.__pg_sti_root__ is not None and tbl.__pg_sti_root__ is not tbl:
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
            if not uq.columns:
                continue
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
    type_tables: Sequence[tuple[str, str]] = (),
) -> SchemaSnapshot:
    """Introspect live PostgreSQL 18+ `pg_catalog` state for `schema` in 1 RTT."""
    compiled = RustCompiledQuery.compile_raw(
        _INTROSPECT_SQL,
        [schema, sorted(ignore_tables)],
        ["text", "text[]"],
        cache_prepared=True,
    )
    rows, _ = await conn._rust.execute_compiled(compiled)
    raw_json = rows[0][0] if rows else "{}"
    raw_tables: dict[str, dict[str, object]] = json.loads(raw_json) if raw_json else {}

    live_seeds: dict[str, tuple[tuple[str, str], ...]] = {}
    for tname, pk_col in type_tables:
        if tname in raw_tables:
            seed_rows = await conn.query_raw(
                f"SELECT {quote_ident(pk_col)}::text, code "
                f"FROM {quote_ident(schema)}.{quote_ident(tname)} "
                f"ORDER BY {quote_ident(pk_col)}"
            )
            live_seeds[tname] = tuple(sorted((str(r[0]), str(r[1])) for r in seed_rows))

    tables: dict[str, TableSnapshot] = {}
    for tname, tdata in sorted(raw_tables.items()):
        cols_raw = tdata.get("columns", [])
        assert isinstance(cols_raw, list)
        cols = tuple(
            ColumnSnapshot(
                name=str(c["name"]),
                pg_type=normalize_pg_type(str(c["pg_type"])),
                nullable=bool(c["nullable"]),
                not_null_constraint=c.get("not_null_constraint"),
                not_null_validated=bool(c.get("not_null_validated", True)),
                primary_key=bool(c.get("primary_key", False)),
                identity=bool(c.get("identity", False)),
                default_sql=normalize_sql_expr(c.get("default_sql")),
                generated_expr=normalize_sql_expr(c.get("generated_expr")),
                generated_stored=bool(c.get("generated_stored", False)),
            )
            for c in cols_raw
        )

        fks_raw = tdata.get("foreign_keys", [])
        assert isinstance(fks_raw, list)
        fks = tuple(
            FkSnapshot(
                name=str(f["name"]),
                columns=tuple(f["columns"]),
                ref_schema=f.get("ref_schema"),
                ref_table=str(f["ref_table"]),
                ref_columns=tuple(f["ref_columns"]),
                on_delete=f.get("on_delete"),
                validated=bool(f.get("validated", True)),
            )
            for f in fks_raw
        )

        uniques: list[UniqueSnapshot] = []
        temporals: list[TemporalSnapshot] = []
        upk_raw = tdata.get("uniq_and_pk", [])
        assert isinstance(upk_raw, list)
        for u in upk_raw:
            condef = str(u.get("condef", ""))
            ucols = tuple(u["columns"])
            if _WITHOUT_OVERLAPS_RE.search(condef) and ucols:
                temporals.append(
                    TemporalSnapshot(
                        name=str(u["name"]),
                        columns=ucols[:-1],
                        range_column=ucols[-1],
                        is_primary_key=u.get("contype") == "p",
                    )
                )
            elif u.get("contype") == "u":
                uniques.append(UniqueSnapshot(name=str(u["name"]), columns=ucols))

        checks_raw = tdata.get("checks", [])
        assert isinstance(checks_raw, list)
        checks = tuple(
            CheckSnapshot(
                name=str(c["name"]),
                expr_sql=_strip_check_wrapper(str(c["expr_sql"])),
                validated=bool(c.get("validated", True)),
            )
            for c in checks_raw
        )

        idxs_raw = tdata.get("indexes", [])
        assert isinstance(idxs_raw, list)
        idxs = tuple(
            IndexSnapshot(
                name=str(i["name"]),
                columns=tuple(i["columns"]),
                unique=bool(i.get("unique", False)),
                where_sql=normalize_sql_expr(i.get("where_sql")),
                valid=bool(i.get("valid", True)),
            )
            for i in idxs_raw
        )

        part_raw = tdata.get("partition_by")
        part = (
            PartitionSnapshot(
                strategy=str(part_raw["strategy"]).upper(),
                columns=tuple(part_raw["columns"]),
            )
            if isinstance(part_raw, dict)
            else None
        )

        tables[tname] = TableSnapshot(
            name=tname,
            columns=cols,
            foreign_keys=fks,
            unique_constraints=tuple(sorted(uniques, key=lambda u: u.name)),
            checks=checks,
            temporal_constraints=tuple(sorted(temporals, key=lambda t: t.name)),
            indexes=idxs,
            partition_by=part,
            type_seeds=live_seeds.get(tname, ()),
        )
    return SchemaSnapshot(schema=schema, tables=tables)
