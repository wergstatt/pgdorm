"""Row-value extraction, `TypeDecorator` binding, and `updated_at` helpers for DML compilers."""

from collections.abc import Mapping, Sequence

from pgdorm.model import (
    ColBase,
    Create,
    ExprBase,
    ParamNode,
    ParamRef,
    SlotBinder,
    Table,
    UnsetType,
    UntypedParamRef,
)
from pgdorm.query._compile._bind import coerce_bind_value
from pgdorm.query._compile._writer import SqlWriter


def updated_at_stamp_col(table: type[Table], updated_cols: set[str]) -> str | None:
    """Return `updated_at` column name if auto-stamping should run for `updated_cols`."""
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    for cname, col in t_cols.items():
        if not getattr(col, "is_updated_at", False):
            continue
        if cname in updated_cols:
            return None
        ignored: frozenset[str] = frozenset(getattr(col, "updated_at_ignore", ()))
        if updated_cols and updated_cols.issubset(ignored):
            return None
        return cname
    return None


def _is_target_server_managed(col: ColBase) -> bool:
    return bool(
        getattr(col, "identity", False)
        or getattr(col, "server_managed", False)
        or getattr(col, "is_created_at", False)
        or getattr(col, "is_updated_at", False)
        or getattr(col, "is_public_id", False)
    )


def _should_skip_unset_table_field(col: ColBase, val: object) -> bool:
    if _is_target_server_managed(col):
        return True
    has_py_default = (
        not isinstance(getattr(col, "default", UnsetType()), UnsetType)
        or getattr(col, "default_factory", None) is not None
    )
    if getattr(col, "default_sql", None) is not None and not has_py_default:
        return True
    return val is None and not has_py_default


def _supplied_fields_of(table: type[Table], row: object) -> frozenset[str] | None:
    mask = getattr(row, "_pg_supplied_mask", None)
    if isinstance(mask, int):
        col_bits: Mapping[str, int] = getattr(type(row), "__pg_col_bits__", None) or getattr(
            table, "__pg_col_bits__", {}
        )
        return frozenset(cname for cname, bit in col_bits.items() if mask & bit)
    return getattr(row, "__pg_fields_set__", None)


def _fill_create_defaults(
    t_cols: Mapping[str, ColBase],
    values: dict[str, object],
    excl_set: set[str],
) -> None:
    for cname, col in t_cols.items():
        if cname in values or cname in excl_set or getattr(col, "generated", None) is not None:
            continue
        if _is_target_server_managed(col):
            continue
        default = getattr(col, "default", UnsetType())
        factory = getattr(col, "default_factory", None)
        if factory is not None:
            values[cname] = factory()
        elif not isinstance(default, UnsetType):
            values[cname] = default


def _fill_python_only_factories(
    t_cols: Mapping[str, ColBase],
    values: dict[str, object],
    excl_set: set[str],
) -> None:
    for cname, col in t_cols.items():
        if cname in values or cname in excl_set or getattr(col, "generated", None) is not None:
            continue
        if _is_target_server_managed(col) or getattr(col, "default_sql", None) is not None:
            continue
        factory = getattr(col, "default_factory", None)
        if factory is not None:
            values[cname] = factory()


def extract_row_dict(
    table: type[Table],
    row: object,
    *,
    by_name: bool,
    exclude: Sequence[str],
    overrides: Sequence[tuple[str, object]],
) -> tuple[dict[str, object], set[str]]:
    """Extract `{col_name: value}` and `supplied_set` from Table, Create, dataclass, or Mapping."""
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    excl_set = set(exclude)
    ov_map = dict(overrides)
    if isinstance(row, Mapping):
        values, supplied = _extract_mapping_row(t_cols, row, excl_set, ov_map, by_name=by_name)
        if not by_name:
            _fill_create_defaults(t_cols, values, excl_set)
        else:
            _fill_python_only_factories(t_cols, values, excl_set)
    elif isinstance(row, Create):
        values, supplied = _extract_mapping_row(
            t_cols, getattr(row, "_values", {}), excl_set, ov_map, by_name=False
        )
        _fill_create_defaults(t_cols, values, excl_set)
    else:
        values, supplied = _extract_object_row(
            table, t_cols, row, excl_set, ov_map, by_name=by_name
        )
        if by_name and not isinstance(row, table):
            _fill_python_only_factories(t_cols, values, excl_set)
    inh = getattr(table, "__pg_inheritance__", None)
    disc_col = getattr(inh, "discriminator_col", None) if inh is not None else None
    disc_val = getattr(table, "__pg_variant__", None)
    if disc_col is not None and disc_val is not None and str(disc_col) not in values:
        values[str(disc_col)] = disc_val
    ordered = {c: values[c] for c in t_cols if c in values}
    return ordered, supplied


def _is_by_name_skip_col(col: ColBase) -> bool:
    return bool(
        getattr(col, "identity", False)
        or getattr(col, "is_updated_at", False)
        or getattr(col, "is_public_id", False)
    )


def _extract_mapping_row(
    t_cols: Mapping[str, ColBase],
    raw: Mapping[str, object],
    excl_set: set[str],
    ov_map: Mapping[str, object],
    *,
    by_name: bool = False,
) -> tuple[dict[str, object], set[str]]:
    values: dict[str, object] = {}
    supplied: set[str] = set()
    for cname, col in t_cols.items():
        if cname in excl_set or getattr(col, "generated", None) is not None:
            continue
        if cname in ov_map:
            values[cname] = ov_map[cname]
            supplied.add(cname)
        elif cname in raw:
            if by_name and _is_by_name_skip_col(col):
                continue
            values[cname] = raw[cname]
            supplied.add(cname)
    return values, supplied


def _extract_cell_from_obj(
    cname: str,
    col: ColBase,
    row: object,
    fields_set: frozenset[str] | None,
) -> tuple[bool, object, bool]:
    if not hasattr(row, cname):
        return False, None, False
    val = getattr(row, cname)
    if isinstance(val, UnsetType):
        return False, None, False
    if fields_set is not None and cname not in fields_set:
        if _should_skip_unset_table_field(col, val):
            return False, None, False
        return True, val, False
    return True, val, True


def _extract_object_row(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    row: object,
    excl_set: set[str],
    ov_map: Mapping[str, object],
    *,
    by_name: bool = False,
) -> tuple[dict[str, object], set[str]]:
    values: dict[str, object] = {}
    supplied: set[str] = set()
    fields_set = _supplied_fields_of(table, row)
    for cname, col in t_cols.items():
        if cname in excl_set or getattr(col, "generated", None) is not None:
            continue
        if cname in ov_map:
            values[cname] = ov_map[cname]
            supplied.add(cname)
            continue
        if by_name and _is_target_server_managed(col):
            continue
        present, val, is_supplied = _extract_cell_from_obj(cname, col, row, fields_set)
        if present:
            values[cname] = val
            if is_supplied:
                supplied.add(cname)
    return values, supplied


def apply_col_decorator(col: ColBase, val: object) -> object:
    if val is None or isinstance(val, ExprBase):
        return val
    dec = getattr(col, "type_decorator", None)
    if dec is None:
        return val
    pg_t = col.pg_type
    dec_impl = str(getattr(dec, "impl", ""))
    if pg_t.endswith("[]") and not dec_impl.endswith("[]") and isinstance(val, Sequence):
        return [None if item is None else dec.process_bind_param(item) for item in val]
    return dec.process_bind_param(val)


def _col_param_binder(col: ColBase) -> SlotBinder | None:
    dec = getattr(col, "type_decorator", None)
    is_jsonb = bool(getattr(col, "is_jsonb", False))
    if dec is None and not is_jsonb:
        return None
    return SlotBinder(
        type_decorator=dec,
        is_jsonb=is_jsonb,
        pg_type=col.pg_type,
        elementwise=col.pg_type.endswith("[]"),
    )


def bind_cell(
    writer: SqlWriter,
    table: type[Table],
    col: ColBase,
    val: object,
    *,
    row_idx: int | None = None,
) -> str:
    if isinstance(val, ExprBase):
        return writer.render_expr(val)
    if isinstance(val, ParamRef):
        binder = val._slot_binder() or _col_param_binder(col)
        return writer.render_expr(ParamNode(name=val.name, pg_type=col.pg_type, binder=binder))
    if isinstance(val, UntypedParamRef):
        return writer.render_expr(
            ParamNode(name=val.name, pg_type=col.pg_type, binder=_col_param_binder(col))
        )
    tname = str(getattr(table, "__pg_table__", table.__name__.lower()))
    ctx = f"{tname}.{col.name}" if row_idx is None else f"{tname}.{col.name} (row {row_idx})"
    return writer.bind_value(apply_col_decorator(col, val), col.pg_type, context=ctx)


def validate_unnest_elem(tname: str, col: ColBase, val: object, *, row_idx: int) -> None:
    if val is not None:
        coerce_bind_value(val, col.pg_type, context=f"{tname}.{col.name} (row {row_idx})")
