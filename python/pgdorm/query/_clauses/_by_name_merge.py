import dataclasses
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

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
)
from pgdorm.query._clauses._funcs import _excluded_raw
from pgdorm.query._clauses._projection import pg_type_family
from pgdorm.query._clauses._select_cols import (
    CurrvalRef,
    UpdateValue,
)

type InsertOverrideValue = PgValue | ExprBase | CurrvalRef | ParamRefBase | UnsetType


def is_col_omitted(inst: Table, col_idx: int, c: ColBase, val: PgValue) -> bool:
    return bool((inst._pg_omitted_mask >> col_idx) & 1) or (
        val is None
        and not c.nullable
        and (c.identity or c.default_sql is not None or c.server_managed)
    )


def reject_str_exclude(exclude: Sequence[ColBase | str], context: str) -> None:
    if isinstance(exclude, str):
        raise QueryBuildError(f"{context}(exclude=...) expects a sequence, not a bare str")


def extract_excluded(
    exclude: Sequence[ColBase | str], valid_names: Collection[str], context: str
) -> set[str]:
    reject_str_exclude(exclude, context)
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


def table_supplied_cols(instances: Sequence[Table]) -> frozenset[str]:
    src_cls = type(instances[0])
    first_mask = instances[0]._pg_supplied_mask
    if any(type(r) is not src_cls or r._pg_supplied_mask != first_mask for r in instances[1:]):
        raise QueryBuildError(
            f"insert_many({src_cls.__name__}, ...).on_conflict_do_update(by_name=True) requires "
            "every row to supply the same set of columns (found heterogeneous supplied sets); "
            "pass explicit update_cols=... or normalize row construction."
        )
    return frozenset(
        name
        for name, bit in src_cls.__pg_col_bits__.items()
        if src_cls.__pg_columns__[name].generated is None and (first_mask & bit)
    )


def plan_supplied_cols(source: PlanSource, source_cols: frozenset[str]) -> frozenset[str]:
    match source:
        case TableRows(rows=rows):
            return table_supplied_cols(rows) & source_cols
        case MappingRows(rows=rows):
            first_keys = frozenset(rows[0])
            if any(frozenset(r) != first_keys for r in rows[1:]):
                raise QueryBuildError(
                    "insert_many(..., by_name=True).on_conflict_do_update(by_name=True) requires "
                    "every mapping row to have the same key set (found heterogeneous keys); "
                    "pass explicit update_cols=... or normalize input mappings."
                )
            return source_cols
        case _:
            return source_cols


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
        name: _excluded_raw(c)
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
    assignments: Sequence[Assign],
    sets: Mapping[str, UpdateValue | UnsetType],
) -> set[str]:
    explicit: set[str] = set()
    if update_cols is not None:
        for c in update_cols:
            if c.name not in table.__pg_columns__:
                raise QueryBuildError(
                    f"Unknown column {c.name!r} in update_cols for {table.__name__}"
                )
            merged[c.name] = _excluded_raw(c)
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
    if isinstance(obj, tuple) and isinstance(
        nt_fields := getattr(type(obj), "_fields", None), tuple
    ):
        return [str(f) for f in nt_fields]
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
