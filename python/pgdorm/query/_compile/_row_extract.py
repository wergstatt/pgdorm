"""Row-value extraction, `TypeDecorator` binding, and `updated_at` helpers for DML compilers."""

import dataclasses
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from operator import attrgetter
from typing import Protocol, runtime_checkable

from pgdorm.model import (
    ColBase,
    Create,
    ExprBase,
    ParamNode,
    ParamRef,
    PgType,
    QueryBuildError,
    SlotBinder,
    Table,
    UnsetType,
    UntypedParamRef,
)
from pgdorm.query._compile._writer import SqlWriter


@dataclass(frozen=True, kw_only=True, slots=True)
class ColExtractMeta:
    """Cached per-column metadata for fast DML and COPY IN extraction."""

    name: str
    col: ColBase
    pg_type: str
    pg_info: PgType
    is_server_managed: bool
    is_by_name_skip: bool
    has_py_default: bool
    default_val: object
    default_factory: Callable[[], object] | None
    default_sql: str | None
    decorator: object | None
    getter: Callable[[object], object]


@dataclass(frozen=True, kw_only=True, slots=True)
class TableExtractMeta:
    """Cached per-Table column layout for row/columnar extraction."""

    cols: tuple[ColExtractMeta, ...]
    col_map: Mapping[str, ColExtractMeta]
    required_sparse_cols: tuple[str, ...]
    disc_col: str | None
    disc_val: object
    col_bits: Mapping[str, int]


def _build_col_meta(cname: str, col: ColBase) -> ColExtractMeta:
    default_val = col.default
    factory = col.default_factory
    default_sql = col.default_sql
    is_identity = col.identity
    is_srv = (
        is_identity
        or col.server_managed
        or col.is_created_at
        or col.is_updated_at
        or col.is_public_id
    )
    is_bn_skip = is_identity or col.is_updated_at or col.is_public_id
    return ColExtractMeta(
        name=cname,
        col=col,
        pg_type=col.pg_type,
        pg_info=PgType.parse(col.pg_type),
        is_server_managed=is_srv,
        is_by_name_skip=is_bn_skip,
        has_py_default=not isinstance(default_val, UnsetType) or factory is not None,
        default_val=default_val,
        default_factory=factory,
        default_sql=default_sql,
        decorator=col.type_decorator,
        getter=attrgetter(cname),
    )


@lru_cache(maxsize=256)
def get_table_extract_meta(table: type[Table]) -> TableExtractMeta:
    """Build and cache non-generated column metadata for `table`."""
    t_meta = table.__pg_meta__
    cols: list[ColExtractMeta] = []
    req_sparse: list[str] = []
    for cname, col in t_meta.columns.items():
        if col.generated is not None:
            continue
        cm = _build_col_meta(cname, col)
        cols.append(cm)
        if (
            not col.nullable
            and not cm.is_server_managed
            and cm.default_sql is None
            and not cm.has_py_default
        ):
            req_sparse.append(cname)
    inh = t_meta.inheritance
    return TableExtractMeta(
        cols=tuple(cols),
        col_map={cm.name: cm for cm in cols},
        required_sparse_cols=tuple(req_sparse),
        disc_col=inh.discriminator_col if inh is not None else None,
        disc_val=t_meta.variant,
        col_bits=t_meta.col_bits,
    )


def updated_at_stamp_col(table: type[Table], updated_cols: set[str]) -> str | None:
    """Return `updated_at` column name if auto-stamping should run for `updated_cols`."""
    for cname, col in table.__pg_meta__.columns.items():
        if not col.is_updated_at:
            continue
        if cname in updated_cols:
            return None
        if updated_cols and updated_cols.issubset(col.updated_at_ignore):
            return None
        return cname
    return None


def _should_skip_unset_table_field(cm: ColExtractMeta, val: object) -> bool:
    if cm.is_server_managed:
        return True
    if cm.default_sql is not None and not cm.has_py_default:
        return True
    return val is None and not cm.has_py_default


def _supplied_fields_of(meta: TableExtractMeta, row: object) -> frozenset[str] | None:
    if isinstance(row, Table):
        mask = row._pg_supplied_mask
        col_bits = type(row).__pg_meta__.col_bits or meta.col_bits
        return frozenset(cname for cname, bit in col_bits.items() if mask & bit)
    return None


def _fill_create_defaults(
    meta: TableExtractMeta, values: dict[str, object], excl_set: set[str]
) -> None:
    for cm in meta.cols:
        if cm.name in values or cm.name in excl_set or cm.is_server_managed:
            continue
        if cm.default_factory is not None:
            values[cm.name] = cm.default_factory()
        elif not isinstance(cm.default_val, UnsetType):
            values[cm.name] = cm.default_val


def _fill_python_only_factories(
    meta: TableExtractMeta, values: dict[str, object], excl_set: set[str]
) -> None:
    for cm in meta.cols:
        if cm.name in values or cm.name in excl_set or cm.is_server_managed:
            continue
        if cm.default_sql is None and cm.default_factory is not None:
            values[cm.name] = cm.default_factory()


def extract_row_dict(
    table: type[Table],
    row: object,
    *,
    by_name: bool,
    exclude: Sequence[str],
    overrides: Sequence[tuple[str, object]],
) -> tuple[dict[str, object], set[str]]:
    """Extract `{col_name: value}` and `supplied_set` from Table, Create, dataclass, or Mapping."""
    meta = get_table_extract_meta(table)
    excl_set = set(exclude)
    ov_map = dict(overrides)
    if isinstance(row, Mapping):
        values, supplied = _extract_mapping_row(meta, row, excl_set, ov_map, by_name=by_name)
        if not by_name:
            _fill_create_defaults(meta, values, excl_set)
        else:
            _fill_python_only_factories(meta, values, excl_set)
    elif isinstance(row, Create):
        values, supplied = _extract_mapping_row(meta, row._values, excl_set, ov_map, by_name=False)
        _fill_create_defaults(meta, values, excl_set)
    else:
        values, supplied = _extract_object_row(meta, row, excl_set, ov_map, by_name=by_name)
        if by_name and not isinstance(row, table):
            _fill_python_only_factories(meta, values, excl_set)
    if meta.disc_col is not None and meta.disc_val is not None and meta.disc_col not in values:
        values[meta.disc_col] = meta.disc_val
    ordered = {cm.name: values[cm.name] for cm in meta.cols if cm.name in values}
    return ordered, supplied


def _extract_mapping_row(
    meta: TableExtractMeta,
    raw: Mapping[str, object],
    excl_set: set[str],
    ov_map: Mapping[str, object],
    *,
    by_name: bool = False,
) -> tuple[dict[str, object], set[str]]:
    values: dict[str, object] = {}
    supplied: set[str] = set()
    for cm in meta.cols:
        cname = cm.name
        if cname in excl_set:
            continue
        if cname in ov_map:
            values[cname] = ov_map[cname]
            supplied.add(cname)
        elif cname in raw:
            if by_name and cm.is_by_name_skip:
                continue
            values[cname] = raw[cname]
            supplied.add(cname)
    return values, supplied


def _extract_cell_from_obj(
    cm: ColExtractMeta,
    row: object,
    fields_set: frozenset[str] | None,
) -> tuple[bool, object, bool]:
    if not hasattr(row, cm.name):
        return False, None, False
    val = cm.getter(row)
    if isinstance(val, UnsetType):
        return False, None, False
    if fields_set is not None and cm.name not in fields_set:
        if _should_skip_unset_table_field(cm, val):
            return False, None, False
        return True, val, False
    return True, val, True


def _extract_object_row(
    meta: TableExtractMeta,
    row: object,
    excl_set: set[str],
    ov_map: Mapping[str, object],
    *,
    by_name: bool = False,
) -> tuple[dict[str, object], set[str]]:
    values: dict[str, object] = {}
    supplied: set[str] = set()
    fields_set = _supplied_fields_of(meta, row)
    for cm in meta.cols:
        if cm.name in excl_set:
            continue
        if cm.name in ov_map:
            values[cm.name] = ov_map[cm.name]
            supplied.add(cm.name)
            continue
        if by_name and cm.is_server_managed:
            continue
        present, val, is_supplied = _extract_cell_from_obj(cm, row, fields_set)
        if present:
            values[cm.name] = val
            if is_supplied:
                supplied.add(cm.name)
    return values, supplied


@runtime_checkable
class _HasModelFields(Protocol):
    model_fields: Mapping[str, object]


@runtime_checkable
class _NamedTupleCls(Protocol):
    _fields: tuple[str, ...]


def _homogeneous_source_fields(
    table: type[Table], meta: TableExtractMeta, rows: Sequence[object]
) -> tuple[frozenset[str], bool] | None:
    first = rows[0]
    first_cls = type(first)
    if isinstance(first, (Mapping, Create)) or set(map(type, rows)) != {first_cls}:
        return None
    if first_cls is table and isinstance(first, Table):
        mask0 = first._pg_supplied_mask
        if not all(isinstance(r, Table) and r._pg_supplied_mask == mask0 for r in rows):
            return None
        return frozenset(cname for cname, bit in meta.col_bits.items() if mask0 & bit), True
    if dataclasses.is_dataclass(first_cls):
        return frozenset(first_cls.__dataclass_fields__.keys()), False
    if isinstance(first_cls, _HasModelFields) and isinstance(first_cls.model_fields, Mapping):
        return frozenset(first_cls.model_fields.keys()), False
    return (
        (frozenset(first_cls._fields), False)
        if isinstance(first, tuple) and isinstance(first_cls, _NamedTupleCls)
        else None
    )


def _check_no_expr_types(types: set[type[object]]) -> None:
    if any(issubclass(t, ExprBase) for t in types):
        raise QueryBuildError(
            "insert_many() does not support SQL Expr values; "
            "use pg.insert(...).values(...) or pipe.stage(...) + pg.merge(...)"
        )


def _extract_hom_table_col(
    cm: ColExtractMeta,
    rows: Sequence[object],
    src_fields: frozenset[str],
    *,
    reject_expr: bool,
) -> tuple[list[object] | None, bool]:
    if cm.name in src_fields:
        vals = list(map(cm.getter, rows))
        if reject_expr:
            _check_no_expr_types(set(map(type, vals)))
        return vals, True
    if not cm.is_server_managed and cm.has_py_default:
        vals = list(map(cm.getter, rows))
        if reject_expr:
            _check_no_expr_types(set(map(type, vals)))
        return vals, False
    return None, False


def _extract_hom_dto_col(
    cm: ColExtractMeta,
    meta: TableExtractMeta,
    rows: Sequence[object],
    src_fields: frozenset[str],
    *,
    by_name: bool,
    reject_expr: bool,
) -> tuple[list[object] | None, bool, bool]:
    if cm.name in src_fields:
        vals = list(map(cm.getter, rows))
        types = set(map(type, vals))
        if UnsetType in types:
            return None, False, True
        if reject_expr:
            _check_no_expr_types(types)
        return vals, True, False
    if (
        by_name
        and cm.default_factory is not None
        and not cm.is_server_managed
        and cm.default_sql is None
    ):
        return [cm.default_factory() for _ in range(len(rows))], False, False
    if meta.disc_col == cm.name and meta.disc_val is not None:
        return [meta.disc_val] * len(rows), False, False
    return None, False, False


def _resolve_hom_col(
    cm: ColExtractMeta,
    meta: TableExtractMeta,
    rows: Sequence[object],
    src_fields: frozenset[str],
    ov_map: Mapping[str, object],
    *,
    is_table_rows: bool,
    by_name: bool,
    reject_expr: bool,
) -> tuple[list[object] | None, bool, bool]:
    if cm.name in ov_map:
        return [ov_map[cm.name]] * len(rows), True, False
    if by_name and cm.is_server_managed:
        return None, False, False
    if is_table_rows:
        vals, is_sup = _extract_hom_table_col(cm, rows, src_fields, reject_expr=reject_expr)
        return vals, is_sup, False
    return _extract_hom_dto_col(
        cm, meta, rows, src_fields, by_name=by_name, reject_expr=reject_expr
    )


def extract_homogeneous_columns(
    table: type[Table],
    rows: Sequence[object],
    *,
    by_name: bool,
    exclude: Sequence[str],
    overrides: Sequence[tuple[str, object]],
    reject_expr: bool = False,
) -> tuple[list[str], list[list[object]], list[str]] | None:
    """Zero-dict columnar fast path for homogeneous Table/dataclass/Pydantic/NamedTuple batches."""
    meta = get_table_extract_meta(table)
    info = _homogeneous_source_fields(table, meta, rows)
    if info is None:
        return None
    src_fields, is_table_rows = info
    excl_set, ov_map = frozenset(exclude), dict(overrides)
    col_names: list[str] = []
    col_arrays: list[list[object]] = []
    supplied: list[str] = []
    for cm in meta.cols:
        if cm.name in excl_set:
            continue
        vals, is_sup, abort = _resolve_hom_col(
            cm,
            meta,
            rows,
            src_fields,
            ov_map,
            is_table_rows=is_table_rows,
            by_name=by_name,
            reject_expr=reject_expr,
        )
        if abort:
            return None
        if vals is not None:
            col_names.append(cm.name)
            col_arrays.append(vals)
            if is_sup:
                supplied.append(cm.name)
    return col_names, col_arrays, supplied


def apply_col_decorator(col: ColBase, val: object) -> object:
    if val is None or isinstance(val, ExprBase):
        return val
    dec = col.type_decorator
    if dec is None:
        return val
    pg_t = col.pg_type
    dec_impl = str(dec.impl)
    if pg_t.endswith("[]") and not dec_impl.endswith("[]") and isinstance(val, Sequence):
        return [None if item is None else dec.process_bind_param(item) for item in val]
    return dec.process_bind_param(val)


def apply_col_decorator_list(cm: ColExtractMeta, values: list[object]) -> list[object]:
    """Apply `cm.decorator` across `values`, or pass through in O(1) when absent."""
    dec = cm.col.type_decorator
    if dec is None:
        return values
    if cm.col.pg_type.endswith("[]") and not str(dec.impl).endswith("[]"):
        return [apply_col_decorator(cm.col, v) for v in values]
    fn = dec.process_bind_param
    return [v if (v is None or isinstance(v, ExprBase)) else fn(v) for v in values]


def _col_param_binder(col: ColBase) -> SlotBinder | None:
    dec = col.type_decorator
    is_jsonb = col.is_jsonb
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
    tname = table.__pg_meta__.table or table.__name__.lower()
    ctx = f"{tname}.{col.name}" if row_idx is None else f"{tname}.{col.name} (row {row_idx})"
    return writer.bind_value(apply_col_decorator(col, val), col.pg_type, context=ctx)
