"""Dynamic historical `Table` synthesis from a replayed `SchemaSnapshot` or `TableSnapshot`."""

import json
import operator
import types
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Optional, Protocol
from uuid import UUID

from pgdorm.enums import IndexMethod, UniqueNulls
from pgdorm.migrate._catalog import (
    ColumnSnapshot,
    IndexSnapshot,
    SchemaSnapshot,
    TableSnapshot,
    UniqueSnapshot,
)
from pgdorm.model import (
    Col,
    Collate,
    CustomType,
    Index,
    IndexAccessMethod,
    Range,
    Table,
    Timestamp,
    TypeDecorator,
    Unique,
    col,
    pk,
)


class _RawJsonDecorator(TypeDecorator[object, object]):
    """Lightweight JSON/JSONB pass-through decorator for historical data migrations."""

    def __init__(self, impl_type: str) -> None:
        self.impl = impl_type

    def process_bind_param(self, value: object) -> object:
        return value

    def process_result_value(self, value: object) -> object:
        if isinstance(value, str):
            return json.loads(value)
        return value


class SnapshotTables(Mapping[str, type[Table]]):
    """Read-only mapping of historical `Table` models synthesized from a `SchemaSnapshot`."""

    def __init__(self, snapshot: SchemaSnapshot) -> None:
        if not isinstance(snapshot, SchemaSnapshot):
            raise TypeError(
                f"SnapshotTables expected a SchemaSnapshot, got {type(snapshot).__name__}"
            )
        self._snapshot = snapshot
        self._cache: dict[str, type[Table]] = {}

    @property
    def snapshot(self) -> SchemaSnapshot:
        return self._snapshot

    def __len__(self) -> int:
        return len(self._snapshot.tables)

    def __iter__(self) -> Iterator[str]:
        return iter(self._snapshot.tables)

    def __getitem__(self, table_name: str) -> type[Table]:
        return self.table(table_name)

    def table(self, table_name: str, *, schema: str | None = None) -> type[Table]:
        """Look up (and cache) a historical `Table` by bare or schema-qualified name."""
        key = _lookup_table_key(self._snapshot, table_name, schema=schema)
        if key not in self._cache:
            self._cache[key] = historical_table(self._snapshot.tables[key])
        return self._cache[key]

    def col(self, table_name: str, col_name: str, *, schema: str | None = None) -> Col[object]:
        """Return a typed `Col` descriptor from a historical table."""
        tbl_cls = self.table(table_name, schema=schema)
        cols: Mapping[str, Col[object]] = getattr(tbl_cls, "__pg_columns__", {})
        if col_name not in cols:
            raise KeyError(f"Column {col_name!r} not found on historical table {table_name!r}")
        return cols[col_name]

    @classmethod
    def from_migrations(
        cls,
        migrations: Sequence[object],
        *,
        schema: str = "public",
        schemas: Sequence[str] | None = None,
        base_snapshot: SchemaSnapshot | None = None,
    ) -> SnapshotTables:
        """Replay `migrations` into a snapshot and wrap its tables in `SnapshotTables`."""
        from pgdorm.migrate._plan._replay import replay_migrations_to_snapshot  # noqa: PLC0415

        snap = replay_migrations_to_snapshot(
            migrations,
            schema=schema,
            schemas=tuple(schemas) if schemas is not None else (),
            base_snapshot=base_snapshot,
        )
        return cls(snap)


def _split_lookup_target(table_name: str, schema: str | None) -> tuple[str, str | None]:
    if "." not in table_name:
        return table_name, schema
    pref_sch, bare = table_name.split(".", 1)
    if schema is not None and pref_sch != schema:
        raise KeyError(f"Table {table_name!r} does not match explicit schema {schema!r}")
    return bare, pref_sch


def _lookup_table_key(
    snapshot: SchemaSnapshot, table_name: str, *, schema: str | None = None
) -> str:
    bare, target_sch = _split_lookup_target(table_name, schema)
    if target_sch is None:
        if bare in snapshot.tables:
            return bare
        hit = next((k for k, t in snapshot.tables.items() if t.name == bare), None)
        if hit is not None:
            return hit
        raise KeyError(f"Table {table_name!r} not found in snapshot")

    qual = f"{target_sch}.{bare}"
    if qual in snapshot.tables:
        return qual
    hit = next(
        (
            k
            for k, t in snapshot.tables.items()
            if t.name == bare and (t.schema or snapshot.schema) == target_sch
        ),
        None,
    )
    if hit is not None:
        return hit
    raise KeyError(f"Table {table_name!r} (schema={target_sch!r}) not found in snapshot")


def _resolve_tbl_snap(
    source: SchemaSnapshot | TableSnapshot,
    table_name: str | None,
    *,
    schema: str | None = None,
) -> tuple[TableSnapshot, str]:
    if isinstance(source, TableSnapshot):
        if table_name is not None:
            valid = {source.name}
            if source.schema:
                valid.add(f"{source.schema}.{source.name}")
            if table_name not in valid:
                raise ValueError(
                    f"table_name {table_name!r} did not match TableSnapshot '{source.name}'"
                )
        eff_sch = schema or source.schema or "public"
        return source, eff_sch
    if isinstance(source, SchemaSnapshot):
        if table_name is None:
            raise ValueError("historical_table(SchemaSnapshot, ...) requires a table name")
        key = _lookup_table_key(source, table_name, schema=schema)
        tbl_snap = source.tables[key]
        return tbl_snap, tbl_snap.schema or schema or source.schema
    raise TypeError(
        f"historical_table expects a TableSnapshot or SchemaSnapshot, got {type(source).__name__}"
    )


def _unique_nulls_arg(nulls_not_distinct: bool, any_null: bool) -> UniqueNulls | None:
    if nulls_not_distinct:
        return UniqueNulls.NOT_DISTINCT
    return UniqueNulls.DISTINCT if any_null else None


def _index_unique_arg(ix: IndexSnapshot, nullable_cols: set[str]) -> bool | UniqueNulls:
    if not ix.unique:
        return False
    if ix.nulls_not_distinct:
        return UniqueNulls.NOT_DISTINCT
    if any(cname in nullable_cols for cname in ix.columns):
        return UniqueNulls.DISTINCT
    return True


def _build_unique_constraints(
    cls: type,
    snap_uqs: tuple[UniqueSnapshot, ...],
    col_names: set[str],
    nullable_cols: set[str],
) -> list[object]:
    out: list[object] = []
    seen_uq: set[tuple[str, ...]] = set()
    for uq in snap_uqs:
        if uq.columns in seen_uq or not all(cname in col_names for cname in uq.columns):
            continue
        seen_uq.add(uq.columns)
        col_refs = [getattr(cls, cname) for cname in uq.columns]
        any_null = any(cname in nullable_cols for cname in uq.columns)
        out.append(
            Unique(
                *col_refs, nulls=_unique_nulls_arg(uq.nulls_not_distinct, any_null), name=uq.name
            )
        )
    return out


def _build_index_constraints(
    cls: type,
    snap_idxs: tuple[IndexSnapshot, ...],
    col_names: set[str],
    nullable_cols: set[str],
) -> list[object]:
    out: list[object] = []
    seen_ix: set[tuple[tuple[str, ...], bool, str]] = set()
    for ix in snap_idxs:
        if ix.exprs or not ix.columns or not all(cname in col_names for cname in ix.columns):
            continue
        using_str = str(ix.using.value if isinstance(ix.using, IndexMethod) else ix.using)
        ix_key = (ix.columns, ix.unique, using_str)
        if ix_key in seen_ix:
            continue
        seen_ix.add(ix_key)
        col_refs = [getattr(cls, cname) for cname in ix.columns]
        using: IndexMethod | IndexAccessMethod = (
            ix.using if isinstance(ix.using, IndexMethod) else IndexAccessMethod(using_str)
        )
        out.append(
            Index(*col_refs, name=ix.name, unique=_index_unique_arg(ix, nullable_cols), using=using)
        )
    return out


def _build_constraints_hook(tbl_snap: TableSnapshot, col_names: set[str]) -> classmethod:
    snap_uqs = tbl_snap.unique_constraints
    snap_idxs = tbl_snap.indexes
    nullable_cols = {c.name for c in tbl_snap.columns if c.nullable}

    @classmethod
    def _constraints(cls: type) -> tuple[object, ...]:
        uqs = _build_unique_constraints(cls, snap_uqs, col_names, nullable_cols)
        ixs = _build_index_constraints(cls, snap_idxs, col_names, nullable_cols)
        return (*uqs, *ixs)

    return _constraints


def _build_col_hint(c: ColumnSnapshot) -> tuple[object, str | None]:
    low_t = c.pg_type.lower().strip()
    raw_json_override: str | None = None
    if low_t in ("jsonb", "json"):
        py_t: object = str
        raw_json_override = low_t
    elif low_t in ("jsonb[]", "json[]"):
        py_t = list[str]
        raw_json_override = low_t
    else:
        py_t = _pg_type_to_py_hint(c.pg_type)
    if c.collation:
        coll = c.collation.strip()
        is_quoted = coll.startswith('"') and coll.endswith('"')
        if not is_quoted and not coll.replace("_", "").isalnum():
            coll = f'"{coll}"'
        py_t = operator.getitem(Annotated, (py_t, Collate(coll)))
    if c.nullable:
        py_t = operator.getitem(Optional, py_t)
    return py_t, raw_json_override


def _normalize_hist_collation(collation: str) -> str:
    raw = collation.strip()
    if (
        not (raw.startswith('"') and raw.endswith('"'))
        and raw not in ("C", "POSIX", "default")
        and any(ch.isupper() for ch in raw)
    ):
        return f'"{raw}"'
    return raw


class _MutableColMeta(Protocol):
    default_sql: str | None
    server_managed: bool
    identity: bool
    collation: str | None
    pg_type: str
    type_decorator: TypeDecorator[object, object] | None


def _apply_historical_col_meta(
    tbl_cls: type,
    tbl_snap: TableSnapshot,
    json_overrides: dict[str, str],
) -> None:
    pg_cols: Mapping[str, _MutableColMeta] = getattr(tbl_cls, "__pg_columns__", {})
    for c in tbl_snap.columns:
        col_obj = pg_cols.get(c.name)
        if col_obj is None:
            continue
        col_obj.default_sql = c.default_sql
        col_obj.server_managed = c.server_managed
        col_obj.identity = c.identity
        if c.collation is not None:
            col_obj.collation = _normalize_hist_collation(c.collation)
        ov = json_overrides.get(c.name)
        if ov is not None:
            col_obj.pg_type = ov
            col_obj.type_decorator = _RawJsonDecorator(ov) if not ov.endswith("[]") else None


def historical_table(
    source: SchemaSnapshot | TableSnapshot,
    table_name: str | None = None,
    *,
    schema: str | None = None,
) -> type[Table]:
    """Synthesize a lightweight `pgd.Table` subclass matching a `TableSnapshot`."""
    tbl_snap, sch = _resolve_tbl_snap(source, table_name, schema=schema)
    if not tbl_snap.columns:
        raise ValueError(f"Table '{tbl_snap.name}' has no columns")

    annotations: dict[str, object] = {}
    namespace: dict[str, object] = {"__annotations__": annotations}
    pk_set = set(tbl_snap.primary_key_columns)
    json_overrides: dict[str, str] = {}
    col_names = {c.name for c in tbl_snap.columns}

    for c in tbl_snap.columns:
        py_t, json_ov = _build_col_hint(c)
        if json_ov is not None:
            json_overrides[c.name] = json_ov
        annotations[c.name] = types.GenericAlias(Col, (py_t,))
        namespace[c.name] = (
            pk() if (c.primary_key or c.name in pk_set) else col(server_managed=c.server_managed)
        )

    if tbl_snap.unique_constraints or tbl_snap.indexes:
        namespace.update({"__constraints__": _build_constraints_hook(tbl_snap, col_names)})

    cls_name = "".join(part.capitalize() for part in tbl_snap.name.split("_")) or "HistTable"
    raw_cls = type(
        cls_name,
        (Table,),
        namespace,
        schema=sch,
        unlogged=tbl_snap.unlogged,
        read_only=True,
    )
    assert issubclass(raw_cls, Table)
    raw_cls.__pg_read_only__ = False
    raw_cls.__pg_table__ = tbl_snap.name
    if tbl_snap.primary_key_columns:
        raw_cls.__pg_pk_order__ = tbl_snap.primary_key_columns
    _apply_historical_col_meta(raw_cls, tbl_snap, json_overrides)
    return raw_cls


_EXACT_TYPE_HINTS: dict[str, object] = {
    "daterange": Range[date],
    "int4range": Range[int],
    "int8range": Range[int],
    "numrange": Range[Decimal],
    "tsrange": Range[Timestamp],
    "tstzrange": Range[datetime],
    "timestamptz": datetime,
    "timestamp with time zone": datetime,
    "timestamp": Timestamp,
    "timestamp without time zone": Timestamp,
    "date": date,
    "time": time,
    "time without time zone": time,
    "interval": timedelta,
    "uuid": UUID,
}
_PREFIX_TYPE_HINTS: tuple[tuple[tuple[str, ...], object], ...] = (
    (("numeric", "decimal"), Decimal),
    (("bigint", "integer", "smallint", "int"), int),
    (("bool",), bool),
    (("double", "real", "float"), float),
    (("bytea",), bytes),
    (("text", "character varying", "varchar", "char"), str),
)


def _pg_type_to_py_hint(pg_type: str) -> object:
    low = pg_type.lower().strip()
    if low.endswith("[]"):
        return types.GenericAlias(list, (_pg_type_to_py_hint(low[:-2]),))
    exact = _EXACT_TYPE_HINTS.get(low)
    if exact is not None:
        return exact
    for prefixes, hint in _PREFIX_TYPE_HINTS:
        if low.startswith(prefixes):
            return hint
    return Annotated[str, CustomType(pg_type=pg_type)]
