import re
from collections.abc import Sequence
from dataclasses import dataclass, replace

from pgdorm._pgdorm import RustCompiledDdl, ddl_as_query
from pgdorm.migrate._assimilate._adoption import AdoptionMap, TableMapping
from pgdorm.migrate._catalog import (
    AdoptionTargetError,
    DdlColSpec,
    PgAttribute,
    PgClass,
    PgDepend,
    PgNamespace,
    PgSequences,
    SchemaSnapshot,
    as_int,
    normalize_pg_type,
    pooler_search_path,
)
from pgdorm.migrate._plan import (
    AddColumnIdentity,
    DropSequence,
    IdentitySeqOptions,
    MigrationOp,
    SetColumnDefault,
)
from pgdorm.model import BigInt, Col, Int2, Int4, Table, col
from pgdorm.query import func, insert, lit, select
from pgdorm.runtime import Pool, Transaction

_NEXTVAL_RE = re.compile(r"^\s*nextval\(\s*'([^']+)'(?:\s*::\s*regclass)?\s*\)\s*$", re.IGNORECASE)
_INT_MAX_VALUE: frozendict[str, int] = frozendict(
    {"smallint": 32767, "int2": 32767, "integer": 2147483647, "int4": 2147483647}
)


@dataclass(frozen=True, kw_only=True, slots=True)
class SequenceState:
    """Live PostgreSQL sequence metadata from `pg_catalog.pg_sequences`."""

    schema: str
    name: str
    start_value: int
    last_value: int | None
    increment_by: int = 1
    min_value: int = 1
    max_value: int = 9223372036854775807
    cache_size: int = 1
    cycle: bool = False

    def next_value(self) -> int:
        if self.last_value is None:
            return self.start_value
        return self.last_value + self.increment_by

    def compute_start_with(self, max_pk: int | None) -> int:
        next_seq = self.next_value()
        if max_pk is None:
            return next_seq
        if self.increment_by > 0:  # pragma: no branch
            return max(next_seq, max_pk + 1)
        return min(next_seq, max_pk - 1)  # pragma: no cover - descending serial sequence

    def to_identity_options(
        self, max_pk: int | None, *, pg_type: str | None = None
    ) -> IdentitySeqOptions:
        type_max = _INT_MAX_VALUE.get(normalize_pg_type(pg_type)) if pg_type is not None else None
        max_val = min(self.max_value, type_max) if type_max is not None else self.max_value
        return IdentitySeqOptions(
            start_with=self.compute_start_with(max_pk),
            increment_by=self.increment_by,
            min_value=self.min_value,
            max_value=max_val,
            cache=self.cache_size,
            cycle=self.cycle,
        )


@dataclass(frozen=True, kw_only=True, slots=True)
class SerialConversionSpec:
    """Resolved live state for converting one `serial`/`bigserial` PK column."""

    source_table: str
    target_table: str
    source_column: str
    target_column: str
    sequence: SequenceState
    max_pk: int | None
    target_default_sql: str | None = None
    pg_type: str | None = None


def parse_nextval_ref(default_sql: str | None, default_schema: str) -> tuple[str, str] | None:
    """Parse `nextval('...'[::regclass])` into `(schema, sequence_name)`."""
    if default_sql is None:
        return None
    m = _NEXTVAL_RE.match(default_sql)
    if m is None:
        return None
    raw = m.group(1).replace("''", "'").strip()
    if "." in raw:  # pragma: no cover - schema-qualified nextval
        sch, name = raw.split(".", 1)
        return sch.strip('"'), name.strip('"')
    return default_schema, raw.strip('"')


def check_unshared_sequence(
    seq_schema: str,
    seq_name: str,
    live: SchemaSnapshot,
    owners: Sequence[tuple[str, str]] = (),
) -> None:
    """Refuse converting or dropping a sequence referenced by more than one table/column."""
    refs: list[str] = []
    for tbl in sorted(live.tables.values(), key=lambda t: t.name):
        for c in tbl.columns:
            parsed = parse_nextval_ref(c.default_sql, live.schema)
            if parsed == (seq_schema, seq_name):
                refs.append(f"{tbl.name}.{c.name}")
    for owner_tbl, owner_col in owners:
        label = f"{owner_tbl}.{owner_col}"
        if label not in refs:  # pragma: no cover - owned sequence without default ref
            refs.append(label)
    if len(refs) > 1:
        raise AdoptionTargetError(
            f"Sequence {seq_schema}.{seq_name} is shared by multiple columns "
            f"({', '.join(sorted(refs))}); cannot convert to IDENTITY or drop safely."
        )


def _drop_seq_op(conv: SerialConversionSpec) -> DropSequence:
    return DropSequence(
        name=conv.sequence.name,
        seq_schema=conv.sequence.schema,
        table=conv.target_table,
        column=conv.target_column,
    )


def apply_serial_conversions(
    ops: tuple[MigrationOp, ...],
    conversions: Sequence[SerialConversionSpec],
) -> tuple[MigrationOp, ...]:
    """Attach live sequence options to `AddColumnIdentity` and emit `DropSequence` ops."""
    if not conversions:
        return ops
    by_target = {(c.target_table, c.target_column): c for c in conversions}
    out: list[MigrationOp] = []
    dropped: set[tuple[str, str]] = set()
    for op in ops:
        if isinstance(op, AddColumnIdentity) and (op.table, op.column) in by_target:
            conv = by_target[(op.table, op.column)]
            opts = conv.sequence.to_identity_options(conv.max_pk, pg_type=conv.pg_type)
            out.extend((replace(op, seq_options=opts), _drop_seq_op(conv)))
            dropped.add((op.table, op.column))
        elif (
            isinstance(op, SetColumnDefault)
            and (op.table, op.column) in by_target
            and by_target[(op.table, op.column)].target_default_sql is not None
        ):
            conv = by_target[(op.table, op.column)]
            out.extend((op, _drop_seq_op(conv)))
            dropped.add((op.table, op.column))
        else:
            out.append(op)
    for key, conv in by_target.items():
        if key not in dropped:  # pragma: no cover - defensive fallback
            out.append(_drop_seq_op(conv))
    return tuple(out)


def _pk_col_annotation(pg_type: str) -> object:
    return {"smallint": Col[Int2], "integer": Col[Int4], "bigint": Col[BigInt]}.get(
        normalize_pg_type(pg_type), Col[BigInt]
    )


async def _query_max_pk(
    tx: Transaction, schema: str, table_name: str, pk_col_name: str, pk_pg_type: str
) -> int | None:
    ns: dict[str, object] = {
        "__annotations__": {pk_col_name: _pk_col_annotation(pk_pg_type)},
        pk_col_name: col(),
    }
    dyn_cls: type[Table] = type("_SerialMaxPkProbe", (Table,), ns, read_only=True, schema=schema)
    dyn_cls.__pg_table__ = table_name
    row = await tx.one(select(dyn_cls).columns(func("max", dyn_cls.__pg_columns__[pk_col_name])))
    return None if row[0] is None else as_int(row[0])


async def _verify_serial_default_gt_max(
    tx: Transaction,
    table_name: str,
    pk_col_name: str,
    pk_pg_type: str,
    default_sql: str,
    max_pk: int | None,
) -> None:
    """Verify inside TX that `<default_sql>` produces a value `> coalesce(max(pk), 0)`."""
    scratch = "_pgdorm_serial_default_probe"
    col_spec = DdlColSpec(
        name=pk_col_name, pg_type=normalize_pg_type(pk_pg_type), default_sql=default_sql
    )
    ddl = RustCompiledDdl.create_temp_scratch(scratch, [col_spec], [])
    await tx._rust.execute_pipeline([ddl_as_query(ddl)], commit=False)
    ns: dict[str, object] = {
        "__annotations__": {pk_col_name: _pk_col_annotation(pk_pg_type)},
        pk_col_name: col(server_managed=True),
    }
    probe_cls: type[Table] = type("SerialDefaultProbe", (Table,), ns, temp=True)
    probe_cls.__pg_table__ = scratch
    probe_col = probe_cls.__pg_columns__[pk_col_name]
    row = await tx.one(insert(probe_cls).values({}, by_name=True).returning(probe_col))
    sample_val = as_int(row[0])
    floor_val = max_pk if max_pk is not None else 0
    if sample_val <= floor_val:
        raise AdoptionTargetError(
            f"migrate_serial_to default {default_sql!r} on {table_name}.{pk_col_name} "
            f"produced {sample_val} <= coalesce(max({pk_col_name}), 0) = {floor_val}; "
            "refusing unsafe serial replacement."
        )


async def _fetch_owned_sequence_owners(
    tx: Transaction, seq_schema: str, seq_name: str
) -> list[tuple[str, str]]:
    rows = await tx.all(
        select(PgClass)
        .join(PgNamespace)
        .columns(PgClass.oid)
        .where(
            (PgNamespace.nspname == lit(seq_schema))
            & (PgClass.relname == lit(seq_name))
            & (PgClass.relkind == lit("S"))
        )
        .allow_seq_scan(reason="catalog lookup of sequence oid")
    )
    if not rows:  # pragma: no cover - defensive missing sequence guard
        return []
    seq_oid = as_int(rows[0][0])
    dep_rows = await tx.all(
        select(PgDepend)
        .columns(PgDepend.refobjid, PgDepend.refobjsubid)
        .where((PgDepend.objid == lit(seq_oid)) & (PgDepend.deptype == lit("a")))
        .allow_seq_scan(reason="catalog lookup of sequence ownership in pg_depend")
    )
    owners: list[tuple[str, str]] = []
    for ref_oid, attnum in dep_rows:
        col_rows = await tx.all(
            select(PgAttribute)
            .join(PgClass)
            .columns(PgClass.relname, PgAttribute.attname)
            .where(
                (PgClass.oid == lit(as_int(ref_oid))) & (PgAttribute.attnum == lit(as_int(attnum)))
            )
            .allow_seq_scan(reason="catalog lookup of sequence owner column")
        )
        for relname, attname in col_rows:
            owners.append((str(relname), str(attname)))
    return owners


async def _fetch_sequence_state(tx: Transaction, seq_schema: str, seq_name: str) -> SequenceState:
    row = await tx.one_or_none(
        select(PgSequences)
        .columns(
            PgSequences.start_value,
            PgSequences.last_value,
            PgSequences.increment_by,
            PgSequences.min_value,
            PgSequences.max_value,
            PgSequences.cache_size,
            PgSequences.cycle,
        )
        .where(
            (PgSequences.schemaname == lit(seq_schema))
            & (PgSequences.sequencename == lit(seq_name))
        )
        .allow_seq_scan(reason="catalog lookup of pg_sequences metadata")
    )
    if row is None:  # pragma: no cover - defensive missing pg_sequences row
        raise AdoptionTargetError(
            f"Owned sequence {seq_schema}.{seq_name} was not found in pg_catalog.pg_sequences."
        )
    return SequenceState(
        schema=seq_schema,
        name=seq_name,
        start_value=as_int(row[0]),
        last_value=None if row[1] is None else as_int(row[1]),
        increment_by=as_int(row[2]),
        min_value=as_int(row[3]),
        max_value=as_int(row[4]),
        cache_size=as_int(row[5]),
        cycle=bool(row[6]),
    )


def _serial_targets(
    live: SchemaSnapshot, adoption: AdoptionMap
) -> list[tuple[str, str, TableMapping, str, str, str, str, str]]:
    targets: list[tuple[str, str, TableMapping, str, str, str, str, str]] = []
    for src, tm in sorted(adoption.tables.items()):
        if not tm.migrate_serial_to_identity and tm.migrate_serial_to is None:
            continue
        tbl = live.tables.get(src)
        if tbl is None:  # pragma: no cover - defensive guard
            continue
        pks = [c for c in tbl.columns if c.primary_key]
        if len(pks) != 1 or pks[0].identity:  # pragma: no cover - defensive guard
            continue
        tbl_schema = tbl.schema or live.schema
        parsed = parse_nextval_ref(pks[0].default_sql, tbl_schema)
        if parsed is None:  # pragma: no cover - defensive guard
            continue
        seq_schema, seq_name = parsed
        target_col = tm.columns.get(pks[0].name, pks[0].name)
        targets.append(
            (
                tbl_schema,
                tbl.name,
                tm,
                pks[0].name,
                target_col,
                pks[0].pg_type,
                seq_schema,
                seq_name,
            )
        )
    return targets


async def introspect_serial_conversions(
    pool: Pool, live: SchemaSnapshot, adoption: AdoptionMap
) -> tuple[SerialConversionSpec, ...]:
    """Inspect owned sequences and `max(pk)` inside a TX for all serial-converting tables."""
    targets = _serial_targets(live, adoption)
    if not targets:
        return ()
    specs: list[SerialConversionSpec] = []
    async with pool.transaction(local_settings=pooler_search_path(pool)) as tx:
        for tbl_schema, tbl_name, tm, src_col, tgt_col, pk_type, seq_schema, seq_name in targets:
            owners = await _fetch_owned_sequence_owners(tx, seq_schema, seq_name)
            check_unshared_sequence(seq_schema, seq_name, live, owners)
            seq_state = await _fetch_sequence_state(tx, seq_schema, seq_name)
            max_pk = await _query_max_pk(tx, tbl_schema, tbl_name, src_col, pk_type)
            target_def = tm.migrate_serial_to.sql if tm.migrate_serial_to is not None else None
            if target_def is not None:
                await _verify_serial_default_gt_max(
                    tx, tbl_name, src_col, pk_type, target_def, max_pk
                )
            specs.append(
                SerialConversionSpec(
                    source_table=tbl_name,
                    target_table=tm.target.rsplit(".", 1)[-1],
                    source_column=src_col,
                    target_column=tgt_col,
                    sequence=seq_state,
                    max_pk=max_pk,
                    target_default_sql=target_def,
                    pg_type=pk_type,
                )
            )
    return tuple(specs)
