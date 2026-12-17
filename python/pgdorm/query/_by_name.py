import dataclasses
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from operator import attrgetter, itemgetter
from typing import Literal, assert_never

from pgdorm.model import (
    UNSET,
    Assign,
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
from pgdorm.query._funcs import excluded
from pgdorm.query._select_cols import CurrvalRef, UpdateValue

type InsertOverrideValue = PgValue | ExprBase | CurrvalRef | ParamRefBase | UnsetType
type _ActiveInsertOverride = PgValue | ExprBase | CurrvalRef | ParamRefBase


_PG_TYPE_FAMILY: frozendict[str, str] = frozendict(
    {
        alias: fam
        for fam, names in (
            ("string", "text|varchar|character varying|char|character|bpchar"),
            ("int", "int2|smallint|int4|int|integer|int8|bigint"),
            ("number", "float4|real|float8|double precision|numeric|decimal"),
            (
                "timestamp",
                "timestamp|timestamptz|timestamp without time zone|timestamp with time zone",
            ),
            ("bool", "bool|boolean"),
        )
        for alias in names.split("|")
    }
)


def is_col_omitted(inst: Table, col_idx: int, c: ColBase, val: PgValue) -> bool:
    return bool((inst._pg_omitted_mask >> col_idx) & 1) or (
        val is None
        and not c.nullable
        and (c.identity or c.default_sql is not None or c.server_managed)
    )


def pg_type_family(pg_type: str) -> str:
    norm = pg_type.strip().lower()
    if norm.startswith("custom:"):
        return norm
    if norm.endswith("[]"):
        return f"{pg_type_family(norm[:-2])}[]"
    base = norm.split("(", 1)[0].strip()
    return _PG_TYPE_FAMILY.get(base, base)


def extract_excluded(
    exclude: Sequence[ColBase | str], valid_names: Collection[str], context: str
) -> set[str]:
    if isinstance(exclude, str):
        raise QueryBuildError(f"{context}(exclude=...) expects a sequence, not a bare str")
    excl = {item.name if isinstance(item, ColBase) else item for item in exclude}
    if unknown := sorted(excl - set(valid_names)):
        raise QueryBuildError(f"Unknown exclude column(s) in {context}: {unknown}")
    return excl


def _has_no_default(c: ColBase) -> bool:
    return (
        c.default is UNSET
        and c.default_factory is None
        and c.default_sql is None
        and c.generated is None
        and not c.identity
        and not c.server_managed
    )


def validate_writable_columns(
    table: type[Table],
    cols: Collection[str],
    context: str,
    *,
    allow_updated_stamp: bool = True,
    allow_created_stamp: bool = False,
    allow_immutable: bool = False,
) -> None:
    if unknown := sorted(set(cols) - set(table.__pg_columns__)):
        raise QueryBuildError(
            f"Unknown target column(s) in {context} on {table.__name__}: {unknown}"
        )
    for name in cols:
        c = table.__pg_columns__[name]
        if c.generated is not None:
            raise QueryBuildError(
                f"Cannot write generated column {name!r} in {context} on {table.__name__}"
            )
        if (c.stamp == "created" and not allow_created_stamp) or (
            c.stamp is not None and not allow_updated_stamp
        ):
            raise QueryBuildError(
                f"Cannot UPDATE {name!r}: pgdorm maintains created_at/updated_at stamps"
            )
        if c.immutable and not allow_immutable:
            raise QueryBuildError(
                f"Cannot UPDATE immutable column {name!r} in {context} on {table.__name__}"
            )


def validate_required_target_cols(
    target: type[Table],
    provided: Collection[str],
    context: str,
    *,
    suffix: str = "(by_name=True)",
) -> None:
    missing = [
        n
        for n in target.__pg_column_order__
        if n not in provided and not (c := target.__pg_columns__[n]).nullable and _has_no_default(c)
    ]
    if missing:
        raise QueryBuildError(
            f"{context}{suffix} on {target.__name__} missing required cols: {missing}"
        )


def table_present_cols(table: type[Table], instances: Sequence[Table]) -> frozenset[str]:
    return frozenset(
        name
        for idx, name in enumerate(table.__pg_column_order__)
        if (c := table.__pg_columns__[name]).generated is None
        and not all(is_col_omitted(r, idx, c, getattr(r, c.slot_name)) for r in instances)
    )


def col_belongs_to_table(table: type[Table], col: ColBase) -> bool:
    orig = table.__pg_columns__.get(col.name)
    return orig is not None and (orig is col or col.owner is orig.owner)


def merge_assignments(
    table: type[Table], assignments: Sequence[Assign], target_map: dict[str, UpdateValue]
) -> set[str]:
    explicit: set[str] = set()
    for item in assignments:
        col = item.column
        if not col_belongs_to_table(table, col):
            raise QueryBuildError(
                f"Column {col.owner.__name__}.{col.name} does not belong to {table.__name__}"
            )
        if not isinstance(item.value, UnsetType):
            target_map[col.name] = item.value
            explicit.add(col.name)
    return explicit


def auto_conflict_sets(
    table: type[Table],
    target_names: tuple[str, ...],
    exclude: Sequence[ColBase | str],
    present_cols: frozenset[str] | None,
) -> dict[str, UpdateValue]:
    skip = set(target_names) | extract_excluded(
        exclude, table.__pg_columns__, "on_conflict_do_update"
    )
    return {
        name: excluded(c)
        for name in table.__pg_column_order__
        if name not in skip
        and (present_cols is None or name in present_cols)
        and not (
            (c := table.__pg_columns__[name]).primary_key
            or c.identity
            or c.generated is not None
            or c.server_managed
            or c.immutable
        )
    }


def apply_explicit_conflict_sets(
    table: type[Table],
    merged: dict[str, UpdateValue],
    *,
    update_cols: Sequence[ColBase] | None,
    preserve: Sequence[ColBase] | None,
    assignments: Sequence[Assign],
    sets: Mapping[str, UpdateValue | UnsetType],
) -> set[str]:
    explicit: set[str] = set()
    for col_group in (update_cols, preserve):
        if col_group is not None:
            for c in col_group:
                if c.name not in table.__pg_columns__:
                    raise QueryBuildError(
                        f"Unknown column {c.name!r} in update_cols for {table.__name__}"
                    )
                merged[c.name] = excluded(c)
                explicit.add(c.name)
    explicit |= merge_assignments(table, assignments, merged)
    if unknown := sorted(set(sets) - set(table.__pg_columns__)):
        raise QueryBuildError(
            f"Unknown columns in on_conflict_do_update for {table.__name__}: {unknown}"
        )
    for col_name, val in sets.items():
        if not isinstance(val, UnsetType):
            merged[col_name] = val
            explicit.add(col_name)
    return explicit


def check_writable_target(target: type[Table], name: str, src_ty: str | None, context: str) -> None:
    tcol = target.__pg_columns__.get(name)
    if tcol is None or tcol.generated is not None:
        raise QueryBuildError(
            f"Source field {name!r} does not match a writable column on "
            f"{target.__name__} in {context}(by_name=True)"
        )
    if src_ty is not None and pg_type_family(src_ty) != pg_type_family(tcol.pg_type):
        raise QueryBuildError(
            f"Incompatible column type in {context}(by_name=True) on {target.__name__}: "
            f"{name!r} ({src_ty}) vs {tcol.name!r} ({tcol.pg_type})"
        )


def attr_field_names(obj: object) -> list[str] | None:
    if isinstance(obj, type):
        return None
    if dataclasses.is_dataclass(obj):
        return [f.name for f in dataclasses.fields(obj)]
    mf: object = getattr(type(obj), "model_fields", None)
    return [str(k) for k in mf] if isinstance(mf, Mapping) else None


@dataclass(frozen=True, kw_only=True, slots=True)
class AttrRows:
    rows: tuple[object, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class TableRows:
    rows: tuple[Table, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class MappingRows:
    rows: tuple[Mapping[str, PgValue], ...]


type PlanSource = AttrRows | TableRows | MappingRows

type ClassifiedRows = tuple[PlanSource, list[str], dict[str, str], dict[str, tuple[int, ColBase]]]


def _classify_table_rows(
    rows: tuple[object, ...], cls: type[Table], target: type[Table], ctx: str
) -> ClassifiedRows:
    trows = [r for r in rows if isinstance(r, cls)]
    if len(trows) != len(rows):
        raise QueryBuildError(f"{ctx}(by_name=True) expected homogeneous {cls.__name__} rows")
    same = cls is target
    fields, types, info = [], {}, {}
    for idx, name in enumerate(cls.__pg_column_order__):
        c = cls.__pg_columns__[name]
        if c.generated is not None or (same and (c.identity or c.server_managed)):
            continue
        if all(is_col_omitted(r, idx, c, getattr(r, c.slot_name)) for r in trows):
            continue
        fields.append(name)
        info[name] = (idx, c)
        if not same:
            types[name] = c.pg_type
    return TableRows(rows=tuple(trows)), fields, types, info


def _classify_mapping_rows(
    rows: tuple[object, ...], target: type[Table], ctx: str
) -> ClassifiedRows:
    if isinstance(first := rows[0], Create):
        ctbl = first.target
        mrows = [r._values for r in rows if isinstance(r, Create) and r.target is ctbl]
        if len(mrows) != len(rows):
            raise QueryBuildError(f"{ctx}(by_name=True) expected Create[{ctbl.__name__}] rows")
        fields = list(dict.fromkeys(k for m in mrows for k in m))
        types = {} if ctbl is target else {k: ctbl.__pg_columns__[k].pg_type for k in fields}
        return MappingRows(rows=tuple(mrows)), fields, types, {}
    mrows = [r for r in rows if isinstance(r, Mapping)]
    if len(mrows) != len(rows):
        raise QueryBuildError(f"{ctx}(by_name=True) expected homogeneous Mapping rows")
    fields = list(dict.fromkeys(str(k) for m in mrows for k in m))
    return MappingRows(rows=tuple(mrows)), fields, {}, {}


def classify_rows(rows: tuple[object, ...], target: type[Table], ctx: str) -> ClassifiedRows:
    match rows[0]:
        case Table() as first:
            return _classify_table_rows(rows, type(first), target, ctx)
        case Create() | Mapping():
            return _classify_mapping_rows(rows, target, ctx)
        case first if (names := attr_field_names(first)) is not None:
            if any(type(r) is not type(first) for r in rows):
                raise QueryBuildError(
                    f"{ctx}(by_name=True) expected homogeneous {type(first).__name__} rows"
                )
            return AttrRows(rows=rows), names, {}, {}
        case first:
            raise QueryBuildError(
                f"{ctx}(by_name=True) unsupported source type: {type(first).__name__}"
            )


def can_default_insert(tbl: type[Table]) -> bool:
    """Return True when every non-generated column is nullable, identity, or has a default."""
    return all(c.nullable or not _has_no_default(c) for c in tbl.__pg_columns__.values())


def default_insert_nulls(tbl: type[Table]) -> tuple[str, ...]:
    """Nullable columns without any default: a default-only insert binds them to NULL."""
    return tuple(n for n, c in tbl.__pg_columns__.items() if c.nullable and _has_no_default(c))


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
    omitted_mask = 0
    for idx, name in enumerate(table.__pg_column_order__):
        if _assign_insert_slot(inst, name, table.__pg_columns__[name], mapped):
            omitted_mask |= 1 << idx
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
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
    for idx, name in enumerate(table.__pg_column_order__):
        c = table.__pg_columns__[name]
        in_active = name in active
        object.__setattr__(
            clone, c.slot_name, active[name] if in_active else getattr(inst, c.slot_name)
        )
        if in_active:
            omitted_mask &= ~(1 << idx)
    object.__setattr__(clone, "_pg_omitted_mask", omitted_mask)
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
            reject_insert_many_expr(table.__name__, c.name, col_vals)
        else:
            col_vals = (
                [spec.factory() for _ in range(n)]
                if spec.factory is not None
                else [spec.fixed_value] * n
            )
        im_cols.append(c.name)
        col_arrays.append(
            col_vals if c.type_decorator is None else [c._bind_value(v) for v in col_vals]
        )
        has_mixed = has_mixed or omitted is not None
        col_defaults.append(
            ([not f for f in omitted], c.default_sql) if omitted is not None else None
        )
    return im_cols, col_arrays, col_defaults if has_mixed else None
