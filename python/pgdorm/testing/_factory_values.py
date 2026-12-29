"""Deterministic schema-driven scalar value synthesis for `pgdorm.testing.Factory`."""

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network
from typing import Protocol, overload, runtime_checkable
from uuid import UUID

from pgdorm.testing._factory_graph import FkSlot, is_sti_root_table, resolve_parent_table
from pgdorm.testing._root import pgd
from pgdorm.typing import ColBase, Table

type _BatchSpec = int | Sequence[Mapping[str, object]]


class _InsertExecutor(Protocol):
    async def insert[R: Table](self, row: R) -> R: ...
    async def insert_many[R: Table](self, rows: Sequence[R]) -> list[R]: ...


@runtime_checkable
class _HasTransaction(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[_InsertExecutor]: ...


@overload
def validate_target_table[T: Table](table: type[T]) -> type[T]: ...


@overload
def validate_target_table(table: object) -> type[Table]: ...


def validate_target_table(table: object) -> type[Table]:
    if isinstance(table, type) and issubclass(table, pgd.TypeTable):
        raise TypeError(
            f"make_factory() cannot target TypeTable {table.__name__!r}; "
            "TypeTable rows are fixed lookup seeds."
        )
    if not (isinstance(table, type) and issubclass(table, pgd.Table) and table is not pgd.Table):
        raise TypeError(f"make_factory() expects a concrete pg.Table subclass, got {table!r}")
    if table.__pg_meta__.abstract:
        raise TypeError(f"make_factory() cannot target abstract table {table.__name__!r}.")
    if is_sti_root_table(table):
        variants = table.__pg_meta__.variants
        names = ", ".join(sorted(c.__name__ for c in variants.values()))
        hint = f" (try a concrete variant: {names})" if names else ""
        raise TypeError(f"make_factory() cannot target STI root table {table.__name__!r}{hint}.")
    return table


def validate_use_arg(use: object) -> dict[type[Table], Table]:
    if isinstance(use, pgd.Table):
        items: Sequence[object] = (use,)
    elif isinstance(use, Sequence) and not isinstance(use, (str, bytes, bytearray)):
        items = use
    else:
        raise TypeError(
            f"use= expects a pg.Table or sequence of pg.Table, got {type(use).__name__}"
        )
    by_table: dict[type[Table], Table] = {}
    for entry in items:
        if not isinstance(entry, pgd.Table):
            raise TypeError(f"use= entries must be pg.Table instances, got {type(entry).__name__}")
        cls = type(entry)
        if cls in by_table:
            raise ValueError(f"Duplicate parent table {cls.__name__!r} in use=.")
        by_table[cls] = entry
        sti_root = cls.__pg_meta__.sti_root
        if isinstance(sti_root, type) and issubclass(sti_root, pgd.Table):
            by_table[sti_root] = entry
    return by_table


def validate_batch_spec(count_or_rows: _BatchSpec) -> list[dict[str, object]]:
    if isinstance(count_or_rows, bool):
        raise TypeError("Expected non-negative int or sequence of mappings, got bool.")
    if isinstance(count_or_rows, int):
        if count_or_rows < 0:
            raise ValueError(f"Expected non-negative int, got {count_or_rows}.")
        return [{} for _ in range(count_or_rows)]
    if isinstance(count_or_rows, Sequence) and not isinstance(
        count_or_rows, (str, bytes, bytearray)
    ):
        rows: list[dict[str, object]] = []
        for item in count_or_rows:
            if not isinstance(item, Mapping):
                raise TypeError(f"Per-row overrides must be Mapping, got {type(item).__name__}.")
            rows.append(dict(item))
        return rows
    raise TypeError(
        f"Expected non-negative int or sequence of mappings, got {type(count_or_rows).__name__}."
    )


def extract_parent_fk_vals(table: type[Table], slot: FkSlot, parent: Table) -> dict[str, object]:
    p_cls = type(parent)
    expected = resolve_parent_table(table, slot.ref_schema, slot.ref_table)
    p_root = p_cls.__pg_meta__.sti_root
    if p_cls is not expected and p_root is not expected:
        raise TypeError(
            f"{slot.alias}= expects a {slot.ref_table!r} Table instance, got {p_cls.__name__}."
        )
    vals: dict[str, object] = {}
    for col_name, ref_col in zip(slot.columns, slot.ref_columns, strict=True):
        val = getattr(parent, ref_col, None)
        if val is None:
            raise ValueError(
                f"Parent {p_cls.__name__}.{ref_col} is None; persist the parent row before "
                f"passing {slot.alias}=."
            )
        vals[col_name] = val
    return vals


def assign_col(
    table: type[Table], assigned: dict[str, object], col: str, val: object, source: str
) -> None:
    if col in assigned and assigned[col] != val:
        raise ValueError(
            f"Conflicting value for {table.__name__}.{col}: "
            f"{assigned[col]!r} vs {val!r} ({source})."
        )
    assigned[col] = val


def _clear_nullable_fk_cols(table: type[Table], slot: FkSlot, assigned: dict[str, object]) -> None:
    if slot.required:
        raise ValueError(f"{table.__name__}.{slot.alias} is non-nullable and cannot be None.")
    cols = table.__pg_meta__.columns
    for col in slot.columns:
        col_obj = cols.get(col)
        if col_obj is None or col_obj.nullable:
            assigned[col] = None


def apply_fk_alias_override(
    table: type[Table],
    slot: FkSlot,
    val: object,
    assigned: dict[str, object],
    nested_dicts: dict[FkSlot, dict[str, object]],
    *,
    allow_nested_dicts: bool,
) -> None:
    if val is None:
        _clear_nullable_fk_cols(table, slot, assigned)
        return
    if isinstance(val, pgd.Table):
        for col, fval in extract_parent_fk_vals(table, slot, val).items():
            assign_col(table, assigned, col, fval, f"{slot.alias}=")
        return
    if isinstance(val, Mapping):
        if not allow_nested_dicts:
            raise TypeError(
                f"build() does not support nested dict override {slot.alias}={val!r}; "
                "use await factory(pool, ...) to create parent rows."
            )
        nested_dicts[slot] = dict(val)
        return
    col_hint = f"; did you mean {slot.columns[0]!r}={val!r}?" if len(slot.columns) == 1 else ""
    raise TypeError(
        f"{slot.alias}= expects a {slot.ref_table!r} Table instance, "
        f"got {type(val).__name__}{col_hint}"
    )


def apply_use_parents(
    table: type[Table],
    slots: tuple[FkSlot, ...],
    combined: Mapping[str, object],
    use_map: dict[type[Table], Table],
    assigned: dict[str, object],
    nested_dicts: dict[FkSlot, dict[str, object]],
) -> None:
    for slot in slots:
        if slot.is_self or slot in nested_dicts or slot.alias in combined:
            continue
        parent_cls = resolve_parent_table(table, slot.ref_schema, slot.ref_table)
        parent_row = use_map.get(parent_cls)
        if parent_row is None or all(c in assigned for c in slot.columns):
            continue
        for col, fval in extract_parent_fk_vals(table, slot, parent_row).items():
            assigned.setdefault(col, fval)


def should_skip_auto_col(col: ColBase) -> bool:
    return (
        col.generated is not None
        or (col.primary_key and col.identity)
        or col.default is not pgd.UNSET
        or col.default_factory is not None
        or col.default_sql is not None
        or bool(col.server_managed)
        or bool(col.is_public_id)
        or bool(col.nullable)
    )


def validate_factories_arg[F](
    factories: Mapping[type[Table], object] | None, factory_cls: type[F]
) -> dict[type[Table], F]:
    out: dict[type[Table], F] = {}
    if factories is None:
        return out
    for k, v in factories.items():
        if not (isinstance(k, type) and issubclass(k, pgd.Table) and k is not pgd.Table):
            raise TypeError(f"factories= keys must be concrete Table classes, got {k!r}")
        if not isinstance(v, factory_cls):
            raise TypeError(f"factories= values must be Factory instances, got {v!r}")
        out[k] = v
    return out


@runtime_checkable
class _HasColName(Protocol):
    name: object


@runtime_checkable
class _HasLitValue(Protocol):
    value: object


@runtime_checkable
class _BetweenNodeProto(Protocol):
    negated: bool
    expr: object
    low: object
    high: object


@runtime_checkable
class _CompareNodeProto(Protocol):
    left: object
    right: object
    op: object


def _max_len_of(col: ColBase) -> int | None:
    max_len = col.max_length
    if isinstance(max_len, int) and max_len > 0:
        return max_len
    pg_type = col.pg_type.lower()
    if pg_type.startswith(("varchar(", "character varying(", "char(", "character(")):
        inside = pg_type.split("(", 1)[1].rstrip(")")
        if inside.isdigit():
            return int(inside)
    return None


def _synth_str(col_name: str, seq: int, max_len: int | None) -> str:
    if "email" in col_name:
        full = f"u{seq}@example.test"
        if max_len is None or len(full) <= max_len:
            return full
        if len(short := f"e{seq}@e.t") <= max_len:
            return short
    if max_len is None:
        return f"{col_name}_{seq}"
    if max_len <= 2:
        return str(seq)[-1] if max_len == 1 else f"s{seq}"[-2:]
    base = f"{col_name}_{seq}"
    if len(base) <= max_len:
        return base
    suffix = str(seq)
    prefix_len = max(1, max_len - len(suffix))
    return (col_name[:prefix_len] + suffix)[:max_len]


def _synth_decimal(pg_type: str, seq: int) -> Decimal:
    lower = pg_type.lower()
    if "(" in lower and "," in lower:
        parts = lower.split("(", 1)[1].rstrip(")").split(",")
        if len(parts) == 2 and parts[1].strip().isdigit():
            scale = int(parts[1].strip())
            quant = Decimal(10) ** -scale
            return Decimal(seq).quantize(quant)
    return Decimal(seq)


def _synth_range(pg_type: str, seq: int) -> object:
    lower = pg_type.lower()
    if "daterange" in lower:
        start = date(2026, 1, 1) + timedelta(days=(seq - 1) * 10)
        return pgd.types.Range(lower=start, upper=start + timedelta(days=5))
    if "tstzrange" in lower:
        start_dt = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC) + timedelta(hours=(seq - 1) * 2)
        return pgd.types.Range(lower=start_dt, upper=start_dt + timedelta(hours=1))
    if "tsrange" in lower:
        start_n = datetime(2026, 1, 1, 12, 0, 0) + timedelta(hours=(seq - 1) * 2)  # noqa: DTZ001
        return pgd.types.Range(lower=start_n, upper=start_n + timedelta(hours=1))
    if "numrange" in lower:
        lo = Decimal((seq - 1) * 10)
        return pgd.types.Range(lower=lo, upper=lo + Decimal(5))
    lo_int = (seq - 1) * 10
    return pgd.types.Range(lower=lo_int, upper=lo_int + 5)


def _synth_temporal(pg_type: str, seq: int) -> object:
    if pg_type == "date":
        return date(2026, 1, 1) + timedelta(days=seq - 1)
    if pg_type.startswith("time ") or pg_type in ("time", "timetz"):
        return time(12, 0, 0)
    if "timestamptz" in pg_type or "with time zone" in pg_type:
        return datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC) + timedelta(seconds=seq - 1)
    if "timestamp" in pg_type:
        return datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=seq - 1)  # noqa: DTZ001
    return None


def _synth_network_or_geom(pg_type: str, seq: int) -> object:
    octet = ((seq - 1) % 250) + 1
    if pg_type == "inet":
        return IPv4Address(f"10.0.0.{octet}")
    if pg_type == "cidr":
        return IPv4Network(f"10.0.{octet}.0/24")
    if pg_type == "point":
        return pgd.types.Point(float(seq), 0.0)
    if pg_type == "box":
        return pgd.types.Box(
            pgd.types.Point(float(seq) + 1.0, 1.0), pgd.types.Point(float(seq), 0.0)
        )
    return None


def _synth_interval(col: ColBase, seq: int) -> object:
    if col.py_type is pgd.types.Interval:
        return pgd.types.Interval(days=seq)
    return timedelta(seconds=seq)


def _synth_enum_or_type_table(col: ColBase) -> object | None:
    py_type = col.py_type
    if isinstance(py_type, type) and issubclass(py_type, IntEnum):
        return next(iter(py_type), None)
    return None


def _as_plain_int(val: object) -> int | None:
    return val if isinstance(val, int) and not isinstance(val, bool) else None


def _expr_int_bounds(expr: object, col_name: str) -> tuple[int | None, int | None]:
    if (
        isinstance(expr, _BetweenNodeProto)
        and expr.negated is False
        and isinstance(expr.expr, _HasColName)
        and expr.expr.name == col_name
    ):
        lo_val = expr.low.value if isinstance(expr.low, _HasLitValue) else None
        hi_val = expr.high.value if isinstance(expr.high, _HasLitValue) else None
        return _as_plain_int(lo_val), _as_plain_int(hi_val)
    if not (
        isinstance(expr, _CompareNodeProto)
        and isinstance(expr.left, _HasColName)
        and expr.left.name == col_name
        and isinstance(expr.right, _HasLitValue)
        and (rhs := _as_plain_int(expr.right.value)) is not None
    ):
        return None, None
    bounds_map: dict[object, tuple[int | None, int | None]] = {
        ">=": (rhs, None),
        ">": (rhs + 1, None),
        "<=": (None, rhs),
        "<": (None, rhs - 1),
    }
    return bounds_map.get(expr.op, (None, None))


def _int_bounds_from_checks(table: type[Table], col_name: str) -> tuple[int | None, int | None]:
    lo: int | None = None
    hi: int | None = None
    for rc in table.__pg_meta__.resolved_checks:
        c_lo, c_hi = _expr_int_bounds(rc.expr, col_name)
        if c_lo is not None:
            lo = c_lo if lo is None else max(lo, c_lo)
        if c_hi is not None:
            hi = c_hi if hi is None else min(hi, c_hi)
    return lo, hi


def _clamp_int_seq(table: type[Table], col_name: str, seq: int) -> int:
    lo, hi = _int_bounds_from_checks(table, col_name)
    if lo is not None and hi is not None and lo <= hi:
        return lo + ((seq - 1) % (hi - lo + 1))
    if lo is not None and seq < lo:
        return lo + (seq - 1)
    if hi is not None and seq > hi:
        return hi - (seq - 1)
    return seq


def _synth_by_pg_type(table: type[Table], col: ColBase, pg_type: str, seq: int) -> object:
    col_name = col.name or "col"
    val: object = _UNSUPPORTED
    if pg_type.endswith("[]"):
        val = []
    elif pg_type in ("smallint", "int2", "integer", "int4", "bigint", "int8"):
        val = _clamp_int_seq(table, col_name, seq)
    elif pg_type in ("real", "float4", "double precision", "float8"):
        val = float(seq)
    elif pg_type in ("boolean", "bool"):
        val = False
    elif pg_type.startswith(("numeric", "decimal")):
        val = _synth_decimal(pg_type, seq)
    elif pg_type == "bytea":
        val = f"{col_name}_{seq}".encode()
    elif pg_type == "uuid":
        val = UUID(int=0x10000000000040008000000000000000 + seq)
    elif pg_type == "interval":
        val = _synth_interval(col, seq)
    elif pg_type.endswith("range"):
        val = _synth_range(pg_type, seq)
    elif (temporal := _synth_temporal(pg_type, seq)) is not None:
        val = temporal
    elif (net_geom := _synth_network_or_geom(pg_type, seq)) is not None:
        val = net_geom
    elif pg_type in ("text", "citext") or pg_type.startswith(("varchar", "character", "char")):
        val = _synth_str(col_name, seq, _max_len_of(col))
    return val


_UNSUPPORTED = object()


def synthesize_column_value(table: type[Table], col: ColBase, seq: int) -> object:
    enum_val = _synth_enum_or_type_table(col)
    if enum_val is not None:
        return enum_val
    py_type = col.py_type
    if py_type is IPv6Address:
        return IPv6Address(f"2001:db8::{seq}")
    if py_type is IPv6Network:
        return IPv6Network(f"2001:db8:{seq}::/48")
    pg_type = col.pg_type.lower().strip().removeprefix("custom:")
    val = _synth_by_pg_type(table, col, pg_type, seq)
    if val is not _UNSUPPORTED:
        return val
    raise TypeError(
        f"Cannot synthesize default for {table.__pg_meta__.table or table.__name__}."
        f"{col.name or '?'} "
        f"(pg_type={pg_type!r}); pass an explicit override or factory default."
    )


__all__ = [
    "_BatchSpec",
    "_HasTransaction",
    "_InsertExecutor",
    "apply_fk_alias_override",
    "apply_use_parents",
    "assign_col",
    "extract_parent_fk_vals",
    "should_skip_auto_col",
    "synthesize_column_value",
    "validate_batch_spec",
    "validate_factories_arg",
    "validate_target_table",
    "validate_use_arg",
]
