from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter, itemgetter
from typing import Literal, assert_never

from pgdorm.model import (
    UNSET,
    ColBase,
    Create,
    ExprBase,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    Table,
    UnsetType,
    fixed_variant,
)
from pgdorm.query._clauses._by_name_merge import (
    AttrRows,
    InsertOverrideValue,
    MappingRows,
    PlanSource,
    TableRows,
    _has_no_default,
    check_writable_target,
    classify_rows,
    extract_excluded,
    is_col_omitted,
    validate_required_target_cols,
)
from pgdorm.query._clauses._select_cols import CurrvalRef

type _ActiveInsertOverride = PgValue | ExprBase | CurrvalRef | ParamRefBase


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
) -> dict[str, _ActiveInsertOverride]:
    if unknown := sorted(set(overrides) - set(table.__pg_columns__)):
        raise QueryBuildError(
            f"Unknown override column(s) in Insert.values on {table.__name__}: {unknown}"
        )
    active = {k: v for k, v in overrides.items() if not isinstance(v, UnsetType)}
    if gen := [k for k in active if table.__pg_columns__[k].generated is not None]:
        raise QueryBuildError(f"Cannot write generated column {gen[0]!r} in Insert.values")
    return active


def _validate_insert_slot_value(c: ColBase, val: object) -> object:
    if (
        not isinstance(val, (ExprBase, CurrvalRef, ParamRefBase))
        and (val is not None or not c.nullable)
        and callable(validator := getattr(c.type_decorator, "validate_value", None))
    ):
        return validator(val)
    return val


def _assign_insert_slot(
    inst: Table,
    name: str,
    c: ColBase,
    mapped: Mapping[str, _ActiveInsertOverride],
) -> bool:
    """Populate one slot on `inst`; return True if omitted (server-populated)."""
    if name in mapped:
        object.__setattr__(inst, c.slot_name, _validate_insert_slot_value(c, mapped[name]))
        return False
    if c.default_factory is not None:
        object.__setattr__(inst, c.slot_name, _validate_insert_slot_value(c, c.default_factory()))
        return False
    if c.default is not UNSET:
        object.__setattr__(inst, c.slot_name, _validate_insert_slot_value(c, c.default))
        return False
    object.__setattr__(inst, c.slot_name, None)
    return True


def _build_plain_insert_model[T: Table](table: type[T], pg_kwargs: dict[str, PgValue]) -> T:
    extra_omitted = 0
    for idx, name in enumerate(table.__pg_column_order__):
        c = table.__pg_columns__[name]
        if name not in pg_kwargs and c.nullable and _has_no_default(c):
            pg_kwargs[name] = None
            extra_omitted |= 1 << idx
    inst = table(**pg_kwargs)
    if extra_omitted:
        object.__setattr__(inst, "_pg_omitted_mask", inst._pg_omitted_mask | extra_omitted)
        object.__setattr__(inst, "_pg_supplied_mask", inst._pg_supplied_mask & ~extra_omitted)
    return inst


def _instantiate_insert_model[T: Table](
    table: type[T], mapped: Mapping[str, _ActiveInsertOverride]
) -> T:
    pg_kwargs: dict[str, PgValue] = {}
    has_special = False
    for k, v in mapped.items():
        if isinstance(v, (ExprBase, CurrvalRef, ParamRefBase)):
            has_special = True
        else:
            pg_kwargs[k] = v
    if not has_special:
        return _build_plain_insert_model(table, pg_kwargs)
    inst = object.__new__(table)
    omitted_mask = supplied_mask = 0
    for idx, name in enumerate(table.__pg_column_order__):
        if _assign_insert_slot(inst, name, table.__pg_columns__[name], mapped):
            omitted_mask |= 1 << idx
        elif name in mapped:
            supplied_mask |= 1 << idx
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(inst, "_pg_supplied_mask", supplied_mask)
    object.__setattr__(inst, "_pg_xmin", None)
    return inst


def build_insert_from_kwargs[T: Table](
    table: type[T],
    overrides: Mapping[str, InsertOverrideValue],
) -> tuple[T, frozenset[str]]:
    active = _validate_overrides(table, overrides)
    if not active:
        raise QueryBuildError(
            "Insert.values(...) requires a row instance or at least one column value"
        )
    mapped: dict[str, _ActiveInsertOverride] = dict(active)
    supplied = frozenset(mapped)
    if (fv := fixed_variant(table.__pg_inheritance__)) is not None and fv[0] not in mapped:
        mapped[fv[0]] = fv[1]
    validate_required_target_cols(table, mapped, "Insert.values", suffix="")
    return _instantiate_insert_model(table, mapped), supplied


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
    mapped: dict[str, _ActiveInsertOverride] = {}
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
    if (fv := fixed_variant(table.__pg_inheritance__)) is not None and fv[0] not in mapped:
        mapped[fv[0]] = fv[1]
    validate_required_target_cols(table, mapped, "Insert.values")
    return _instantiate_insert_model(table, mapped), supplied


def _apply_typed_overrides[T: Table](
    table: type[T], inst: T, active: Mapping[str, _ActiveInsertOverride]
) -> T:
    clone = object.__new__(table)
    omitted_mask = inst._pg_omitted_mask
    supplied_mask = inst._pg_supplied_mask
    for idx, name in enumerate(table.__pg_column_order__):
        c = table.__pg_columns__[name]
        in_active = name in active
        object.__setattr__(
            clone, c.slot_name, active[name] if in_active else getattr(inst, c.slot_name)
        )
        if in_active:
            bit = 1 << idx
            omitted_mask &= ~bit
            supplied_mask |= bit
    object.__setattr__(clone, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(clone, "_pg_supplied_mask", supplied_mask)
    object.__setattr__(clone, "_pg_xmin", inst._pg_xmin)
    return clone


def resolve_typed_insert[T: Table](
    table: type[T],
    instance: object,
    *,
    overrides: Mapping[str, InsertOverrideValue] = {},
) -> tuple[T, frozenset[str] | None]:
    match instance:
        case Create():
            model = instance.to_model()
            if not isinstance(model, table):
                raise TypeError(
                    f"Insert({table.__name__}).values(...) got Create[{instance.target.__name__}]"
                )
            resolved: T = model
            supplied: frozenset[str] | None = frozenset(instance._values)
        case _ if isinstance(instance, table):
            resolved, supplied = instance, None
        case _:
            raise TypeError(
                f"Insert({table.__name__}).values(...) expects {table.__name__} or "
                f"Create[{table.__name__}], got {type(instance).__name__} "
                "(pass by_name=True for DTOs/mappings)"
            )
    if overrides and (active := _validate_overrides(table, overrides)):
        resolved = _apply_typed_overrides(table, resolved, active)
        if supplied is not None:
            supplied |= frozenset(active)
    return resolved, supplied


def reject_insert_many_expr(table_name: str, col_name: str, col_vals: Sequence[object]) -> None:
    if any(isinstance(v, ExprBase) for v in col_vals):
        raise QueryBuildError(
            f"insert_many({table_name}) cannot bind SQL Expr in column {col_name!r}: "
            "insert_many binds parameter arrays via UNNEST; use pg.insert(...).values(...) "
            "for single-row expressions or pipe.stage(...) + pg.merge(...) for bulk expressions"
        )


def resolve_typed_insert_many[T: Table](
    table: type[T], instances: Sequence[object]
) -> tuple[Table, ...]:
    typed_rows = tuple(item for item in instances if isinstance(item, table))
    if len(typed_rows) != len(instances):
        bad = next(item for item in instances if not isinstance(item, table))
        raise TypeError(
            f"insert_many({table.__name__}, ...) expects {table.__name__} instances, "
            f"got {type(bad).__name__} (pass by_name=True for DTOs/mappings)"
        )
    return typed_rows


def _spec_for_col(
    name: str,
    c: ColBase,
    kept: set[str],
    info: dict[str, tuple[int, ColBase]],
    fv: tuple[str, PgValue] | None,
) -> ByNameColSpec | None:
    if name in kept:
        if (hit := info.get(name)) is not None:
            return ByNameColSpec(
                col_name=name,
                mode="source",
                attr_name=hit[1].slot_name,
                src_col_idx=hit[0],
                src_col=hit[1],
            )
        return ByNameColSpec(col_name=name, mode="source", attr_name=name)
    if fv is not None and name == fv[0]:
        return ByNameColSpec(col_name=name, mode="fixed", fixed_value=fv[1])
    if c.default_factory is not None:
        return ByNameColSpec(col_name=name, mode="factory", factory=c.default_factory)
    return (
        ByNameColSpec(col_name=name, mode="fixed", fixed_value=c.default)
        if not isinstance(c.default, UnsetType)
        else None
    )


def build_insert_many_plan(
    table: type[Table], rows: tuple[object, ...], *, exclude: Sequence[ColBase | str]
) -> ByNameInsertPlan:
    source, src_fields, src_types, col_info = classify_rows(rows, table, "insert_many")
    excl = extract_excluded(exclude, src_fields, "insert_many")
    kept = [n for n in src_fields if n not in excl]
    for name in kept:
        check_writable_target(table, name, src_types.get(name), "insert_many")
    kept_set, fv = set(kept), fixed_variant(table.__pg_inheritance__)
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
                is_col_omitted(r, spec.src_col_idx, c if spec.src_col is None else spec.src_col, v)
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


def extract_table_columns(
    table: type[Table], instances: tuple[Table, ...]
) -> tuple[list[str], list[list[PgValue]], list[tuple[list[bool], str | None] | None] | None]:
    specs = tuple(
        ByNameColSpec(
            col_name=name, mode="source", attr_name=c.slot_name, src_col_idx=idx, src_col=c
        )
        for idx, name in enumerate(table.__pg_column_order__)
        if (c := table.__pg_columns__[name]).generated is None
        and not all(is_col_omitted(r, idx, c, getattr(r, c.slot_name)) for r in instances)
    )
    plan = ByNameInsertPlan(
        source=TableRows(rows=instances), col_specs=specs, source_cols=frozenset()
    )
    return extract_plan_columns(table, plan)


def _extract_spec_col(
    table: type[Table], plan: ByNameInsertPlan, spec: ByNameColSpec, c: ColBase, n: int
) -> tuple[list[PgValue], list[bool] | None]:
    if spec.mode != "source":
        vals = (
            [spec.factory() for _ in range(n)]
            if spec.factory is not None
            else [spec.fixed_value] * n
        )
        return (vals if c.type_decorator is None else [c._bind_value(v) for v in vals]), None
    col_vals, omitted = _extract_source_col(plan.source, spec, c)
    if c.type_decorator is not None:
        reject_insert_many_expr(table.__name__, c.name, col_vals)
        col_vals = [c._bind_value(v) for v in col_vals]
    return col_vals, omitted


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
        col_vals, omitted = _extract_spec_col(table, plan, spec, c, n)
        im_cols.append(c.name)
        col_arrays.append(col_vals)
        has_mixed = has_mixed or omitted is not None
        col_defaults.append(
            ([not f for f in omitted], c.default_sql) if omitted is not None else None
        )
    return im_cols, col_arrays, col_defaults if has_mixed else None
