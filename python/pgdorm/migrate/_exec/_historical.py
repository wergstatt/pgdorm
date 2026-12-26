"""Frozen snapshot-bound historical `Table` handles for zero-raw-SQL `RunPython` backfills."""

import json
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pgdorm._compat import frozendict
from pgdorm._pgdorm import RustPgType
from pgdorm.enums import IndexMethod, UniqueNulls
from pgdorm.migrate._catalog import (
    NUMERIC_PREC_RE,
    VARCHAR_LEN_RE,
    ColumnSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    normalize_pg_type,
    peel_array_suffix,
)
from pgdorm.migrate._plan import (
    Migration,
    replay_migrations_to_snapshot,
)
from pgdorm.model import (
    Box,
    Cidr,
    Col,
    ColBase,
    CustomType,
    Float4,
    Index,
    IndexAccessMethod,
    Inet,
    Int2,
    Int4,
    JsonValue,
    MaxLen,
    Numeric,
    Oid8,
    PgLsn,
    PgValue,
    Point,
    Range,
    ServerDefault,
    Table,
    TableConstraint,
    Tid,
    Timestamp,
    TsQuery,
    TsVector,
    TypeDecorator,
    Unique,
    Xid8,
    col,
    pk,
)


class _HistoricalJsonbAdapter(TypeDecorator[JsonValue, JsonValue]):
    """Wire-compatible JSONB adapter for frozen historical tables without live model classes."""

    impl: str = "jsonb"

    def process_bind_param(self, value: JsonValue) -> JsonValue:
        return value

    def process_result_value(self, value: JsonValue) -> JsonValue:
        if isinstance(value, (str, bytes, bytearray)):
            loaded: object = json.loads(value)
            return _coerce_json_value(loaded)
        return value


def _coerce_json_value(raw: object) -> JsonValue:
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return raw
    if isinstance(raw, list):
        return [_coerce_json_value(v) for v in raw]
    if isinstance(raw, dict):
        return {str(k): _coerce_json_value(v) for k, v in raw.items()}
    raise TypeError(f"Unsupported JSON value type: {type(raw).__name__}")  # pragma: no cover


class _HistoricalJsonAdapter(_HistoricalJsonbAdapter):
    """Wire-compatible JSON adapter for frozen historical tables without live model classes."""

    impl: str = "json"


_JSON_DECORATORS: frozendict[str, _HistoricalJsonbAdapter] = frozendict(
    {"json": _HistoricalJsonAdapter(), "jsonb": _HistoricalJsonbAdapter()}
)

_SCALAR_TYPE_MAP: frozendict[str, object] = frozendict(
    {
        "smallint": Int2,
        "int2": Int2,
        "integer": Int4,
        "int4": Int4,
        "bigint": int,
        "int8": int,
        "real": Float4,
        "float4": Float4,
        "double precision": float,
        "float8": float,
        "boolean": bool,
        "bool": bool,
        "text": str,
        "character varying": str,
        "varchar": str,
        "bytea": bytes,
        "uuid": UUID,
        "date": date,
        "time": time,
        "time without time zone": time,
        "time with time zone": time,
        "timestamp with time zone": datetime,
        "timestamptz": datetime,
        "timestamp without time zone": Timestamp,
        "timestamp": Timestamp,
        "interval": timedelta,
        "numeric": Decimal,
        "json": str,
        "jsonb": str,
        "inet": Inet,
        "cidr": Cidr,
        "tsvector": TsVector,
        "tsquery": TsQuery,
        "point": Point,
        "box": Box,
        "oid": Oid8,
        "xid8": Xid8,
        "tid": Tid,
        "pg_lsn": PgLsn,
        "int4range": Range[Int4],
        "int8range": Range[int],
        "numrange": Range[Decimal],
        "daterange": Range[date],
        "tsrange": Range[Timestamp],
        "tstzrange": Range[datetime],
    }
)


def _scalar_annotation_for_pg_type(base: str) -> object:
    norm = normalize_pg_type(base)
    if (mapped := _SCALAR_TYPE_MAP.get(norm)) is not None:
        return mapped
    if vc_m := VARCHAR_LEN_RE.match(norm):
        return Annotated[str, MaxLen(int(vc_m.group(1)))]
    if num_m := NUMERIC_PREC_RE.match(norm):
        prec = int(num_m.group(1))
        scale = int(num_m.group(2)) if num_m.group(2) is not None else 0
        return Annotated[Decimal, Numeric(prec, scale)]
    return Annotated[str, CustomType(norm)]


def _column_annotation(col_snap: ColumnSnapshot) -> object:
    base, suffix = peel_array_suffix(col_snap.pg_type)
    py_type = _scalar_annotation_for_pg_type(base)
    for _ in range(suffix.count("[]")):
        py_type = list[py_type]  # ty: ignore[invalid-type-form]
    if col_snap.nullable:
        py_type = py_type | None  # ty: ignore[unsupported-operator]
    return Col[py_type]  # ty: ignore[invalid-type-form]


def _column_descriptor(col_snap: ColumnSnapshot) -> object:
    if col_snap.primary_key and col_snap.identity:
        return pk()
    if col_snap.generated_expr is not None:
        return col(server_managed=True)
    if col_snap.default_sql is not None:
        return col(default=ServerDefault(sql=col_snap.default_sql))
    if col_snap.nullable:
        return col(default=None)
    return col()


def _pascal_class_name(table_name: str) -> str:
    parts = [p for p in table_name.split("_") if p]
    return "".join(p[:1].upper() + p[1:] for p in parts) or "HistoricalTable"


def _lookup_qualified_table(
    source: SchemaSnapshot, table: str, schema: str | None
) -> tuple[TableSnapshot, str] | None:
    t_sch, bare = table.split(".", 1)
    if schema is not None and schema != t_sch:
        raise KeyError(
            f"Table {table!r} does not match explicit schema {schema!r} "
            f"(available: {sorted(source.tables)!r})."
        )
    if (snap := source.tables.get(table)) is not None:
        return snap, snap.schema or t_sch
    if (snap := source.tables.get(bare)) is not None and (snap.schema or source.schema) == t_sch:
        return snap, snap.schema or t_sch
    return None


def _lookup_bare_table(
    source: SchemaSnapshot, table: str, schema: str | None
) -> tuple[TableSnapshot, str] | None:
    eff = schema or source.schema
    if (snap := source.tables.get(f"{eff}.{table}")) is not None:
        return snap, snap.schema or eff
    if (snap := source.tables.get(table)) is not None and (
        schema is None or (snap.schema or source.schema) == schema
    ):
        return snap, snap.schema or eff
    return None


def _lookup_schema_table(
    source: SchemaSnapshot, table: str, schema: str | None
) -> tuple[TableSnapshot, str]:
    found = (
        _lookup_qualified_table(source, table, schema)
        if "." in table
        else _lookup_bare_table(source, table, schema)
    )
    if found is not None:
        return found
    raise KeyError(
        f"Table {table!r} not found in SchemaSnapshot (available: {sorted(source.tables)!r})."
    )


def _resolve_snapshot_table(
    source: TableSnapshot | SchemaSnapshot,
    table: str | None,
    *,
    schema: str | None,
) -> tuple[TableSnapshot, str]:
    if isinstance(source, TableSnapshot):
        if table is not None and table != source.name:
            raise ValueError(
                f"historical_table() received TableSnapshot {source.name!r} "
                f"but table={table!r} did not match."
            )
        return source, schema or source.schema or "public"
    if not isinstance(source, SchemaSnapshot):
        raise TypeError(
            "historical_table() expected a TableSnapshot or SchemaSnapshot, "
            f"got {type(source).__name__}."
        )
    if not table:
        raise ValueError("historical_table(schema_snapshot, table=...) requires a table name.")
    return _lookup_schema_table(source, table, schema)


def _unique_nulls_for_cols(
    cols: Mapping[str, ColBase], names: tuple[str, ...], *, nulls_not_distinct: bool
) -> UniqueNulls | None:
    if not any(cols[c].nullable for c in names):
        return None
    return UniqueNulls.NOT_DISTINCT if nulls_not_distinct else UniqueNulls.DISTINCT


def _historical_index_using(raw_using: IndexMethod | str) -> IndexMethod | IndexAccessMethod:
    if isinstance(raw_using, IndexMethod):
        return raw_using
    return IndexAccessMethod(raw_using)


def _make_constraints_method(tbl_snap: TableSnapshot) -> object:
    def _constraints(cls: type[Table]) -> tuple[TableConstraint, ...]:
        out: list[TableConstraint] = []
        cols = cls.__pg_columns__
        seen_uniques: set[tuple[str, ...]] = set()
        for uq in tbl_snap.unique_constraints:
            if uq.columns not in seen_uniques and all(c in cols for c in uq.columns):
                seen_uniques.add(uq.columns)
                out.append(
                    Unique(
                        *(cols[c] for c in uq.columns),
                        nulls=_unique_nulls_for_cols(
                            cols, uq.columns, nulls_not_distinct=uq.nulls_not_distinct
                        ),
                    )
                )
        seen_indexes: set[tuple[tuple[str, ...], bool, str]] = set()
        for idx in tbl_snap.indexes:
            idx_key = (idx.columns, idx.unique, str(idx.using))
            if (
                idx.columns
                and not idx.exprs
                and idx_key not in seen_indexes
                and all(c in cols for c in idx.columns)
            ):
                seen_indexes.add(idx_key)
                unique_arg: bool | UniqueNulls = (
                    (
                        _unique_nulls_for_cols(
                            cols, idx.columns, nulls_not_distinct=idx.nulls_not_distinct
                        )
                        or True
                    )
                    if idx.unique
                    else False
                )
                out.append(
                    Index(
                        *(cols[c] for c in idx.columns),
                        unique=unique_arg,
                        using=_historical_index_using(idx.using),
                    )
                )
        return tuple(out)

    return classmethod(_constraints)


def _apply_historical_column_metadata(desc: ColBase, col_snap: ColumnSnapshot) -> None:
    if col_snap.identity:
        desc.identity = True
    if col_snap.server_managed:
        desc.server_managed = True
    if col_snap.collation is not None:
        desc.collation = col_snap.collation
    base, suffix = peel_array_suffix(col_snap.pg_type)
    base_norm = normalize_pg_type(base)
    if base_norm in _JSON_DECORATORS:
        desc.pg_type = f"{base_norm}{suffix}"
        desc.rust_pg_type = RustPgType.parse(desc.pg_type)
        if not suffix:
            desc.type_decorator = _JSON_DECORATORS[base_norm]


def historical_table(
    source: TableSnapshot | SchemaSnapshot,
    table: str | None = None,
    *,
    schema: str | None = None,
    read_only: bool = False,
) -> type[Table]:
    """Build a frozen, queryable `pgd.Table` subclass from a `TableSnapshot` or `SchemaSnapshot`.

    Safe for `pgdm.RunPython` data backfills: immune to future edits to live `models.py`.
    """
    tbl_snap, eff_schema = _resolve_snapshot_table(source, table, schema=schema)
    if not tbl_snap.columns:
        raise ValueError(
            f"historical_table() cannot construct {tbl_snap.name!r}: TableSnapshot has no columns."
        )
    annotations = {c.name: _column_annotation(c) for c in tbl_snap.columns}
    namespace: dict[str, object] = {
        "__module__": __name__,
        "__annotations__": annotations,
        "__constraints__": _make_constraints_method(tbl_snap),
        **{c.name: _column_descriptor(c) for c in tbl_snap.columns},
    }
    cls_name = f"Historical{_pascal_class_name(tbl_snap.name)}"
    # Construct via `read_only=True` so historical table names (including `_type` lookup tables,
    # non-bigint/composite PKs, or renamed tables) bypass new-model lint rules while still
    # generating real slotted `Table` instances and `Col` descriptors.
    raw_cls = type(cls_name, (Table,), namespace, schema=eff_schema, read_only=True)
    assert issubclass(raw_cls, Table)
    raw_cls.__pg_table__ = tbl_snap.name
    raw_cls.__pg_schema__ = eff_schema
    raw_cls.__pg_read_only__ = read_only
    pk_cols = tbl_snap.pk_columns()
    raw_cls.__pg_pk_order__ = pk_cols
    for pk_name in pk_cols:
        if pk_name in raw_cls.__pg_columns__:
            raw_cls.__pg_columns__[pk_name].primary_key = True
    for col_snap in tbl_snap.columns:
        _apply_historical_column_metadata(raw_cls.__pg_columns__[col_snap.name], col_snap)
    raw_cls.__pg_unlogged__ = tbl_snap.unlogged
    return raw_cls


class SnapshotTables(Mapping[str, type[Table]]):
    """Frozen historical table mapping built from a `SchemaSnapshot` or `Migration` chain."""

    __slots__ = ("_cache", "_read_only", "_snapshot")

    def __init__(self, snapshot: SchemaSnapshot, *, read_only: bool = False) -> None:
        if not isinstance(snapshot, SchemaSnapshot):
            raise TypeError(
                f"SnapshotTables expected a SchemaSnapshot, got {type(snapshot).__name__}."
            )
        self._snapshot = snapshot
        self._read_only = read_only
        self._cache: dict[tuple[str, str | None], type[Table]] = {}

    @classmethod
    def from_migrations(
        cls,
        migrations: Sequence[Migration],
        *,
        schema: str = "public",
        schemas: Sequence[str] = (),
        read_only: bool = False,
    ) -> SnapshotTables:
        """Replay committed `migrations` into a frozen `SnapshotTables` backfill registry."""
        snap = replay_migrations_to_snapshot(migrations, schema=schema, schemas=schemas)
        return cls(snap, read_only=read_only)

    @property
    def snapshot(self) -> SchemaSnapshot:
        """Return the underlying immutable `SchemaSnapshot`."""
        return self._snapshot

    def table(self, name: str, *, schema: str | None = None) -> type[Table]:
        """Return the cached historical `Table` class for `name` (optional `schema=`)."""
        key = (name, schema)
        if (cached := self._cache.get(key)) is not None:
            return cached
        built = historical_table(self._snapshot, name, schema=schema, read_only=self._read_only)
        self._cache[key] = built
        return built

    def col(self, table: str, column: str, *, schema: str | None = None) -> Col[PgValue]:
        """Return a typed `Col` descriptor for `table.column` from the frozen snapshot."""
        tbl = self.table(table, schema=schema)
        if column not in tbl.__pg_columns__:
            raise KeyError(
                f"Column {column!r} not found on historical table {tbl.__pg_table__!r} "
                f"(available: {sorted(tbl.__pg_columns__)!r})."
            )
        desc = tbl.__pg_columns__[column]
        assert isinstance(desc, Col)
        return desc

    def __getitem__(self, name: str) -> type[Table]:
        return self.table(name)

    def __iter__(self) -> Iterator[str]:
        return iter(self._snapshot.tables)

    def __len__(self) -> int:
        return len(self._snapshot.tables)
