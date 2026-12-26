"""Scalar synthesis, FK graph planning, and override helpers for `pgdorm.testing._factory`."""

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network
from typing import TypeIs
from uuid import NAMESPACE_URL, uuid5

from pgdorm._compat import frozendict
from pgdorm.typing import (
    Box,
    ColBase,
    Interval,
    PgValue,
    Point,
    Range,
    Table,
    TypeTable,
    UnsetType,
)

type _TableKey = tuple[str | None, str]
type _FactoryOverride = PgValue | Table | Mapping[str, _FactoryOverride]
type _BatchSpec = int | Sequence[Mapping[str, _FactoryOverride]]
type _ScalarSynth = Callable[[ColBase, str, int, bool], PgValue]

_SEQ_LOCK = threading.Lock()
_TABLE_SEQ: dict[_TableKey, int] = {}


def _next_table_seq(key: _TableKey) -> int:
    with _SEQ_LOCK:
        nxt = _TABLE_SEQ.get(key, 0) + 1
        _TABLE_SEQ[key] = nxt
        return nxt


def _reset_table_seq(key: _TableKey) -> None:
    with _SEQ_LOCK:
        _TABLE_SEQ.pop(key, None)


_BASE_DATE = date(2026, 1, 1)
_BASE_DT_UTC = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
_BASE_DT_NAIVE = _BASE_DT_UTC.replace(tzinfo=None)
_INT_PG_TYPES = frozenset({"int2", "int4", "int8", "oid8", "xid8"})


@dataclass(frozen=True, kw_only=True, slots=True)
class _FkEdge:
    alias: str
    columns: tuple[str, ...]
    ref_columns: tuple[str, ...]
    target_key: _TableKey
    required: bool
    is_self: bool
    is_unique: bool


@dataclass(frozen=True, kw_only=True, slots=True)
class _TablePlan:
    edges: tuple[_FkEdge, ...]
    edge_by_alias: frozendict[str, _FkEdge]
    col_to_aliases: frozendict[str, tuple[str, ...]]
    unique_cols: frozenset[str]
    unique_fk_cols: frozenset[tuple[str, ...]]


def _table_key(table: type[Table]) -> _TableKey:
    return (table.__pg_schema__, table.__pg_table__)


def _is_concrete_table_cls(obj: object) -> TypeIs[type[Table]]:
    return isinstance(obj, type) and issubclass(obj, Table) and obj is not Table


def _col_needs_value(col: ColBase) -> bool:
    return (
        col.default_factory is None
        and isinstance(col.default, UnsetType)
        and not col.identity
        and col.default_sql is None
        and col.generated is None
        and not col.server_managed
        and col.discriminator is None
    )


def _synth_str(col: ColBase, seq: int) -> str:
    max_len = col.max_length
    if "email" in col.name.lower():
        long_email = f"u{seq}@example.test"
        if max_len is None or len(long_email) <= max_len:
            return long_email
        short_email = f"e{seq}@e.t"
        if len(short_email) <= max_len:
            return short_email
    text = f"{col.name}_{seq}"
    if max_len is None or len(text) <= max_len:
        return text
    suffix = str(seq)
    if len(suffix) >= max_len:
        return suffix[-max_len:]
    return f"{col.name[: max_len - len(suffix)]}{suffix}"


def _synth_decimal(col: ColBase, seq: int, unique: bool) -> Decimal:
    val = Decimal(seq if unique else 1)
    if col.numeric_scale is not None:
        return val.quantize(Decimal(1).scaleb(-col.numeric_scale))
    return val


def _synth_dt_range(base: datetime, seq: int) -> Range[datetime]:
    lo = base + timedelta(hours=(seq - 1) * 2)
    return Range(lower=lo, upper=lo + timedelta(hours=1))


_PG_TYPE_SYNTHS: frozendict[str, _ScalarSynth] = frozendict(
    {
        "bool": lambda _c, _t, _s, _u: False,
        "float4": lambda _c, _t, s, u: float(s) if u else 1.0,
        "float8": lambda _c, _t, s, u: float(s) if u else 1.0,
        "text": lambda c, _t, s, _u: _synth_str(c, s),
        "bytea": lambda c, _t, s, _u: f"{c.name}_{s}".encode(),
        "uuid": lambda c, t, s, _u: uuid5(NAMESPACE_URL, f"pgdorm:{t}:{c.name}:{s}"),
        "date": lambda _c, _t, s, _u: _BASE_DATE + timedelta(days=s - 1),
        "time": lambda _c, _t, s, _u: (_BASE_DT_NAIVE + timedelta(seconds=s - 1)).time(),
        "timestamp": lambda _c, _t, s, _u: _BASE_DT_NAIVE + timedelta(seconds=s - 1),
        "timestamptz": lambda _c, _t, s, _u: _BASE_DT_UTC + timedelta(seconds=s - 1),
        "daterange": lambda _c, _t, s, _u: Range(
            lower=_BASE_DATE + timedelta(days=(s - 1) * 7),
            upper=_BASE_DATE + timedelta(days=(s - 1) * 7 + 3),
        ),
        "tsrange": lambda _c, _t, s, _u: _synth_dt_range(_BASE_DT_NAIVE, s),
        "tstzrange": lambda _c, _t, s, _u: _synth_dt_range(_BASE_DT_UTC, s),
        "int4range": lambda _c, _t, s, _u: Range(lower=(s - 1) * 10, upper=(s - 1) * 10 + 5),
        "int8range": lambda _c, _t, s, _u: Range(lower=(s - 1) * 10, upper=(s - 1) * 10 + 5),
        "numrange": lambda _c, _t, s, _u: Range(
            lower=Decimal((s - 1) * 10), upper=Decimal((s - 1) * 10 + 5)
        ),
        "inet": lambda _c, _t, s, _u: IPv4Address(0x0A000000 + (s & 0xFFFFFF)),
        "cidr": lambda _c, _t, s, _u: IPv4Network((0x0A000000 + ((s & 0xFFFF) << 8), 24)),
        "custom:point": lambda _c, _t, s, _u: Point(float(s), 0.0),
        "custom:box": lambda _c, _t, s, _u: Box(Point(float(s) + 1.0, 1.0), Point(float(s), 0.0)),
    }
)


def _synth_parametric(col: ColBase, table_name: str, seq: int, unique: bool) -> PgValue:
    pg_ty = col.pg_type
    if pg_ty.startswith("varchar("):
        return _synth_str(col, seq)
    if pg_ty == "numeric" or pg_ty.startswith("numeric("):
        return _synth_decimal(col, seq, unique)
    raise TypeError(
        f"Cannot synthesize default for {table_name}.{col.name} (pg_type={pg_ty!r}); "
        "pass it via make_factory(..., defaults=...) or call overrides."
    )


def _synth_scalar(col: ColBase, table_name: str, seq: int, *, unique: bool) -> PgValue:
    if col.enum_type is not None:
        return next(iter(col.enum_type))
    pg_ty = col.pg_type
    if pg_ty in _INT_PG_TYPES:
        return seq if unique else 1
    if pg_ty.endswith("[]"):
        return []
    if pg_ty == "interval":
        return Interval(days=seq if unique else 1) if col.is_pg_interval else timedelta(seconds=seq)
    if (synth := _PG_TYPE_SYNTHS.get(pg_ty)) is not None:
        return synth(col, table_name, seq, unique)
    return _synth_parametric(col, table_name, seq, unique)


def _validate_target_table(table: object) -> type[Table]:
    if isinstance(table, type) and issubclass(table, TypeTable):
        raise TypeError(
            f"make_factory() cannot target TypeTable {table.__name__!r}; "
            "TypeTable rows are pre-seeded enum lookups."
        )
    if not _is_concrete_table_cls(table):
        raise TypeError(f"make_factory() requires a concrete pg.Table subclass, got {table!r}")
    if table.__pg_abstract__:
        raise TypeError(f"make_factory() cannot target abstract table {table.__name__!r}")
    if hasattr(table.__pg_inheritance__, "discriminator_spec"):
        variants = ", ".join(v.__name__ for v in table.__pg_variants__.values())
        hint = f" (variants: {variants})" if variants else ""
        raise TypeError(
            f"make_factory() cannot target STI root table {table.__name__!r}; "
            f"pass a concrete variant subclass instead{hint}"
        )
    return table


def _is_type_table_fk(columns: Mapping[str, ColBase], fk_cols: tuple[str, ...]) -> bool:
    if len(fk_cols) != 1:
        return False
    col = columns[fk_cols[0]]
    return col.discriminator is not None or bool(
        col.enum_type is not None and getattr(col.enum_type, "__pg_is_type_table__", False)
    )


def _pick_fk_alias(
    fk_cols: tuple[str, ...],
    ref_table: str,
    columns: Mapping[str, ColBase],
    seen: set[str],
) -> str:
    base = (
        fk_cols[0].removesuffix("_id")
        if len(fk_cols) == 1 and fk_cols[0].endswith("_id")
        else ref_table
    )
    if base in columns or base in seen:
        return ""
    seen.add(base)
    return base


def _build_fk_edges(table: type[Table]) -> tuple[_FkEdge, ...]:
    columns = table.__pg_columns__
    self_key = _table_key(table)
    raw: list[_FkEdge] = []
    seen_aliases: set[str] = set()
    for fk in table.__pg_resolved_fks__:
        if _is_type_table_fk(columns, fk.columns):
            continue
        alias = _pick_fk_alias(fk.columns, fk.ref_table, columns, seen_aliases)
        req = all(not columns[c].nullable and _col_needs_value(columns[c]) for c in fk.columns)
        tkey = (fk.ref_schema, fk.ref_table)
        raw.append(
            _FkEdge(
                alias=alias,
                columns=fk.columns,
                ref_columns=fk.ref_columns,
                target_key=tkey,
                required=req,
                is_self=tkey == self_key,
                is_unique=len(fk.columns) == 1 and columns[fk.columns[0]].unique,
            )
        )
    # Composite FKs run before single-column FKs so a composite parent fills shared columns once.
    return tuple(sorted(raw, key=lambda e: len(e.columns), reverse=True))


def _analyze_table(table: type[Table]) -> _TablePlan:
    edges = _build_fk_edges(table)
    col_aliases: dict[str, list[str]] = {}
    for edge in edges:
        for c in edge.columns if edge.alias else ():
            col_aliases.setdefault(c, []).append(edge.alias)
    unique_cols = {
        n for n, c in table.__pg_columns__.items() if c.unique or (c.primary_key and not c.identity)
    }
    unique_cols.update(c for uq in table.__pg_resolved_uniques__ for c in uq.columns)
    unique_cols.update(c for tc in table.__pg_resolved_temporal__ for c in tc.columns)
    unique_fks = {e.columns for e in edges if e.is_unique}
    single_map = {e.columns[0]: e for e in edges if len(e.columns) == 1}
    for uq in table.__pg_resolved_uniques__:
        if uq.columns and all(c in single_map for c in uq.columns):
            unique_fks.add(single_map[uq.columns[-1]].columns)
    return _TablePlan(
        edges=edges,
        edge_by_alias=frozendict({e.alias: e for e in edges if e.alias}),
        col_to_aliases=frozendict({c: tuple(al) for c, al in col_aliases.items()}),
        unique_cols=frozenset(unique_cols),
        unique_fk_cols=frozenset(unique_fks),
    )


def _iter_physical_table_subclasses() -> list[type[Table]]:
    found: dict[type[Table], None] = {}
    stack = list(reversed(Table.__subclasses__()))
    while stack:
        cls = stack.pop()
        stack.extend(reversed(cls.__subclasses__()))
        if not cls.__pg_abstract__ and getattr(cls.__pg_inheritance__, "root", None) is None:
            found[cls] = None
    return list(found)


def _resolve_parent_class(child_table: type[Table], edge: _FkEdge) -> type[Table]:
    matches = [c for c in _iter_physical_table_subclasses() if _table_key(c) == edge.target_key]
    if not matches:
        raise ValueError(
            f"Cannot resolve FK parent {edge.target_key!r} for {child_table.__name__}."
            f"{edge.columns}; pass use=(...) or register it in make_factory(..., factories=...)."
        )
    if len(matches) == 1:
        parent = matches[0]
    else:
        same_mod = [c for c in matches if c.__module__ == child_table.__module__]
        child_pkg = child_table.__module__.split(".", 1)[0]
        same_pkg = [c for c in matches if c.__module__.split(".", 1)[0] == child_pkg]
        parent = (same_mod or same_pkg or matches)[-1]
    if hasattr(parent.__pg_inheritance__, "discriminator_spec"):
        if not parent.__pg_variants__:
            raise ValueError(
                f"Cannot auto-create STI root parent {parent.__name__!r} for "
                f"{child_table.__name__}.{edge.columns}: no concrete STI variants are registered."
            )
        return next(iter(parent.__pg_variants__.values()))
    return parent


def _normalize_use(use: Table | Sequence[Table]) -> frozendict[_TableKey, Table]:
    if isinstance(use, Table):
        items: Sequence[Table] = (use,)
    elif isinstance(use, (str, bytes)) or not isinstance(use, Sequence):
        raise TypeError(
            f"use= expects a pg.Table or sequence of pg.Table, got {type(use).__name__}"
        )
    else:
        items = use
    out: dict[_TableKey, Table] = {}
    for item in items:
        if not isinstance(item, Table):
            raise TypeError(f"use= entries must be pg.Table instances, got {type(item).__name__}")
        key = _table_key(type(item))
        if key in out:
            raise ValueError(
                f"Duplicate parent table {type(item).__name__!r} in use=; "
                "pass distinct parent instances via keyword overrides instead."
            )
        out[key] = item
    return frozendict(out)


def _validate_override_keys(
    table: type[Table], plan: _TablePlan, mapping: Mapping[str, object]
) -> None:
    cols = table.__pg_columns__
    unknown = [k for k in mapping if k not in cols and k not in plan.edge_by_alias]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        aliases = ", ".join(sorted(plan.edge_by_alias))
        hint = f"; valid FK aliases: {aliases}" if aliases else ""
        raise TypeError(f"{table.__name__} factory got unexpected override key(s): {bad}{hint}")
    for alias, edge in plan.edge_by_alias.items():
        if alias in mapping and (clash := [c for c in edge.columns if c in mapping]):
            raise ValueError(
                f"Conflicting overrides for {table.__name__}: cannot specify both "
                f"{alias!r} and {clash[0]!r}"
            )


def _normalize_batch_spec(
    count_or_rows: _BatchSpec, *, method: str
) -> tuple[Mapping[str, _FactoryOverride], ...]:
    if isinstance(count_or_rows, int) and not isinstance(count_or_rows, bool):
        if count_or_rows < 0:
            raise ValueError(f"{method}() count must be a non-negative int, got {count_or_rows!r}")
        return tuple({} for _ in range(count_or_rows))
    if isinstance(count_or_rows, (str, bytes)) or not isinstance(count_or_rows, Sequence):
        raise TypeError(
            f"{method}() expects a non-negative int or sequence of mappings, "
            f"got {type(count_or_rows).__name__}"
        )
    for entry in count_or_rows:
        if not isinstance(entry, Mapping):
            raise TypeError(f"{method}() row overrides must be Mapping, got {type(entry).__name__}")
    return tuple(count_or_rows)


def _merge_overrides(
    plan: _TablePlan,
    defaults: Mapping[str, _FactoryOverride],
    overrides: Mapping[str, _FactoryOverride],
) -> dict[str, _FactoryOverride]:
    merged = dict(defaults)
    for key in overrides:
        if (edge := plan.edge_by_alias.get(key)) is not None:
            for col_name in edge.columns:
                merged.pop(col_name, None)
        else:
            for alias in plan.col_to_aliases.get(key, ()):
                merged.pop(alias, None)
    merged.update(overrides)
    return merged


def _extract_parent_cols(
    child_table: type[Table], edge: _FkEdge, parent: Table, out: dict[str, PgValue]
) -> None:
    if _table_key(type(parent)) != edge.target_key:
        raise TypeError(
            f"{child_table.__name__} override {edge.alias!r} expects a {edge.target_key[1]!r} "
            f"Table instance, got {type(parent).__name__}"
        )
    for local_col, ref_col in zip(edge.columns, edge.ref_columns, strict=True):
        val: PgValue = getattr(parent, ref_col)
        if val is None and not child_table.__pg_columns__[local_col].nullable:
            raise ValueError(
                f"Parent {type(parent).__name__}.{ref_col} is None; "
                f"persist the parent row before linking it to {child_table.__name__}."
            )
        if local_col in out and out[local_col] != val:
            raise ValueError(
                f"Conflicting value for {child_table.__name__}.{local_col}: "
                f"{out[local_col]!r} vs {val!r} from {type(parent).__name__}"
            )
        out[local_col] = val


def _apply_null_fk(table: type[Table], edge: _FkEdge, out: dict[str, PgValue]) -> None:
    nullable_cols = [c for c in edge.columns if table.__pg_columns__[c].nullable]
    if not nullable_cols:
        raise ValueError(f"{table.__name__} FK {edge.alias!r} is non-nullable and cannot be None")
    for col_name in nullable_cols:
        out[col_name] = None


def _apply_use_edges(
    table: type[Table],
    plan: _TablePlan,
    explicit_use: Mapping[_TableKey, Table],
    col_vals: dict[str, PgValue],
) -> None:
    for edge in plan.edges:
        if (
            not edge.is_self
            and not any(c in col_vals for c in edge.columns)
            and (parent := explicit_use.get(edge.target_key)) is not None
        ):
            _extract_parent_cols(table, edge, parent, col_vals)


def _fill_scalars(
    table: type[Table], plan: _TablePlan, col_vals: dict[str, PgValue], seq: int
) -> None:
    cols, tname = table.__pg_columns__, table.__pg_table__
    for name in table.__pg_column_order__:
        if name not in col_vals and _col_needs_value(col := cols[name]):
            col_vals[name] = (
                None
                if col.nullable
                else _synth_scalar(col, tname, seq, unique=name in plan.unique_cols)
            )
