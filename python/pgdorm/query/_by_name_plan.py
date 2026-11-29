from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter, itemgetter
from typing import Literal, assert_never

from pgdorm.model import (
    ColBase,
    Create,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    UnsetType,
)
from pgdorm.query._by_name import (
    AttrRows,
    InsertOverrideValue,
    MappingRows,
    PlanSource,
    TableRows,
    check_writable_target,
    classify_rows,
    extract_excluded,
    fixed_variant,
    is_col_omitted,
    validate_required_target_cols,
)
from pgdorm.query._select import CurrvalRef


@dataclass(frozen=True, kw_only=True, slots=True)
class ByNameColSpec:
    col_name: str
    mode: Literal["source", "fixed", "factory"]
    attr_name: str = ""
    fixed_value: PgValue = None
    factory: Callable[[], PgValue] | None = None
    src_col_idx: int = -1
    src_col: ColBase | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class ByNameInsertPlan:
    source: PlanSource
    col_specs: tuple[ByNameColSpec, ...]
    source_cols: frozenset[str]


def _validate_overrides(
    table: type[Table], overrides: Mapping[str, InsertOverrideValue]
) -> dict[str, PgValue | CurrvalRef | ParamRefBase]:
    if unknown := sorted(set(overrides) - set(table.__pg_columns__)):
        raise QueryBuildError(
            f"Unknown override column(s) in Insert.values on {table.__name__}: {unknown}"
        )
    active: dict[str, PgValue | CurrvalRef | ParamRefBase] = {}
    for k, v in overrides.items():
        if not isinstance(v, UnsetType):
            if table.__pg_columns__[k].generated is not None:
                raise QueryBuildError(f"Cannot write generated column {k!r} in Insert.values")
            active[k] = v
    return active


def _instantiate_insert_model[T: Table](
    table: type[T], mapped: Mapping[str, PgValue | CurrvalRef | ParamRefBase]
) -> T:
    pg_kwargs: dict[str, PgValue] = {}
    special: dict[str, CurrvalRef | ParamRefBase] = {}
    for k, v in mapped.items():
        if isinstance(v, (CurrvalRef, ParamRefBase)):
            special[k], pg_kwargs[k] = v, None
        else:
            pg_kwargs[k] = v
    extra_omitted = 0
    for idx, name in enumerate(table.__pg_column_order__):
        c = table.__pg_columns__[name]
        if (
            name not in pg_kwargs
            and c.nullable
            and isinstance(c.default, UnsetType)
            and (c.default_factory, c.default_sql, c.generated) == (None, None, None)
            and not (c.identity or c.server_managed)
        ):
            pg_kwargs[name] = None
            extra_omitted |= 1 << idx
    inst = table(**pg_kwargs)
    for k, sv in special.items():
        object.__setattr__(inst, table.__pg_columns__[k].slot_name, sv)
    if extra_omitted:
        object.__setattr__(inst, "_pg_omitted_mask", inst._pg_omitted_mask | extra_omitted)
    return inst


def build_insert_by_name[T: Table](
    table: type[T],
    row: object,
    *,
    exclude: Sequence[ColBase | str],
    overrides: Mapping[str, InsertOverrideValue],
) -> tuple[T, frozenset[str]]:
    source, src_fields, src_types, col_info = classify_rows((row,), table, "Insert.values")
    excl = extract_excluded(exclude, src_fields, "Insert.values")
    active = _validate_overrides(table, overrides)
    mapped: dict[str, PgValue | CurrvalRef | ParamRefBase] = {}
    for name in src_fields:
        if name in excl or name in active:
            continue
        check_writable_target(table, name, src_types.get(name), "Insert.values")
        if isinstance(source, MappingRows):
            mapped[name] = source.rows[0][name]
        else:
            attr = col_info[name][1].slot_name if name in col_info else name
            mapped[name] = getattr(source.rows[0], attr)
    mapped.update(active)
    supplied = frozenset(mapped)
    if (fv := fixed_variant(table)) is not None and fv[0] not in mapped:
        mapped[fv[0]] = fv[1]
    validate_required_target_cols(table, mapped, "Insert.values")
    return _instantiate_insert_model(table, mapped), supplied


def resolve_typed_insert[T: Table](
    table: type[T], instance: object
) -> tuple[T, frozenset[str] | None]:
    if isinstance(instance, Create):
        model = instance.to_model()
        if not isinstance(model, table):
            raise TypeError(
                f"Insert({table.__name__}).values(...) got Create[{instance.target.__name__}]"
            )
        return model, frozenset(instance._values)
    if isinstance(instance, table):
        return instance, None
    raise TypeError(
        f"Insert({table.__name__}).values(...) expects {table.__name__} or "
        f"Create[{table.__name__}], got {type(instance).__name__} "
        "(pass by_name=True for DTOs/mappings)"
    )


def resolve_typed_insert_many[T: Table](
    table: type[T], instances: Sequence[object]
) -> tuple[Table, ...]:
    typed_rows: list[Table] = []
    for item in instances:
        if not isinstance(item, table):
            raise TypeError(
                f"insert_many({table.__name__}, ...) expects {table.__name__} instances, "
                f"got {type(item).__name__} (pass by_name=True for DTOs/mappings)"
            )
        typed_rows.append(item)
    return tuple(typed_rows)


def _spec_for_col(
    name: str,
    c: ColBase,
    kept: set[str],
    info: dict[str, tuple[int, ColBase]],
    fv: tuple[str, PgValue] | None,
) -> ByNameColSpec | None:
    if name in kept:
        if name in info:
            idx, sc = info[name]
            return ByNameColSpec(
                col_name=name, mode="source", attr_name=sc.slot_name, src_col_idx=idx, src_col=sc
            )
        return ByNameColSpec(col_name=name, mode="source", attr_name=name)
    if fv is not None and name == fv[0]:
        return ByNameColSpec(col_name=name, mode="fixed", fixed_value=fv[1])
    if c.default_factory is not None:
        return ByNameColSpec(col_name=name, mode="factory", factory=c.default_factory)
    if not isinstance(c.default, UnsetType):
        return ByNameColSpec(col_name=name, mode="fixed", fixed_value=c.default)
    return None


def build_insert_many_plan(
    table: type[Table], rows: tuple[object, ...], *, exclude: Sequence[ColBase | str]
) -> ByNameInsertPlan:
    source, src_fields, src_types, col_info = classify_rows(rows, table, "insert_many")
    excl = extract_excluded(exclude, src_fields, "insert_many")
    kept = [n for n in src_fields if n not in excl]
    for name in kept:
        check_writable_target(table, name, src_types.get(name), "insert_many")
    kept_set, fv = set(kept), fixed_variant(table)
    validate_required_target_cols(
        table, kept_set | ({fv[0]} if fv is not None else set()), "insert_many"
    )
    specs = [
        spec
        for name in table.__pg_column_order__
        if (c := table.__pg_columns__[name]).generated is None
        and (spec := _spec_for_col(name, c, kept_set, col_info, fv)) is not None
    ]
    if not specs:
        raise QueryBuildError(f"insert_many(by_name=True) on {table.__name__} matched 0 columns")
    return ByNameInsertPlan(source=source, col_specs=tuple(specs), source_cols=frozenset(kept))


def _missing_mapping_val(name: str, c: ColBase) -> tuple[PgValue, bool]:
    if c.default_factory is not None:
        return c.default_factory(), False
    if not isinstance(c.default, UnsetType):
        return c.default, False
    if c.identity or c.default_sql is not None or c.server_managed:
        return None, True
    if c.nullable:
        return None, False
    raise QueryBuildError(f"insert_many(by_name=True) missing required column {name!r} in row")


def _extract_source_col(
    source: PlanSource, spec: ByNameColSpec, c: ColBase
) -> tuple[list[PgValue], list[bool] | None]:
    match source:
        case AttrRows(rows=rows):
            return list(map(attrgetter(spec.attr_name), rows)), None
        case TableRows(rows=rows):
            vals: list[PgValue] = list(map(attrgetter(spec.attr_name), rows))
            omitted = [
                is_col_omitted(r, spec.src_col_idx, spec.src_col or c, v)
                for r, v in zip(rows, vals, strict=True)
            ]
            return vals, omitted if any(omitted) else None
        case MappingRows(rows=rows):
            if all(spec.col_name in r for r in rows):
                return list(map(itemgetter(spec.col_name), rows)), None
            pairs = [
                (r[spec.col_name], False)
                if spec.col_name in r
                else _missing_mapping_val(spec.col_name, c)
                for r in rows
            ]
            omitted = [flag for _, flag in pairs]
            return [v for v, _ in pairs], omitted if any(omitted) else None
        case _:
            assert_never(source)


def extract_plan_columns(
    table: type[Table], plan: ByNameInsertPlan
) -> tuple[list[str], list[list[PgValue]], list[tuple[list[bool], str | None] | None] | None]:
    n = len(plan.source.rows)
    im_cols: list[str] = []
    col_arrays: list[list[PgValue]] = []
    col_defaults: list[tuple[list[bool], str | None] | None] = []
    has_mixed = False
    for spec in plan.col_specs:
        c = table.__pg_columns__[spec.col_name]
        omitted: list[bool] | None = None
        if spec.mode == "source":
            col_vals, omitted = _extract_source_col(plan.source, spec, c)
        elif spec.factory is not None:
            col_vals = [spec.factory() for _ in range(n)]
        else:
            col_vals = [spec.fixed_value] * n
        im_cols.append(c.name)
        col_arrays.append(
            col_vals if c.type_decorator is None else [c._bind_value(v) for v in col_vals]
        )
        if omitted is not None:
            has_mixed = True
            col_defaults.append(([not flag for flag in omitted], c.default_sql))
        else:
            col_defaults.append(None)
    return im_cols, col_arrays, col_defaults if has_mixed else None
