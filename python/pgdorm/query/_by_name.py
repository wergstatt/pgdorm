import dataclasses
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from pgdorm.model import (
    UNSET,
    Assign,
    ColBase,
    Create,
    CtiSubtypeInfo,
    ParamRefBase,
    PgValue,
    QueryBuildError,
    StiVariantInfo,
    Table,
    UnsetType,
)
from pgdorm.query._agg import excluded
from pgdorm.query._select import CurrvalRef, UpdateValue

type InsertOverrideValue = PgValue | CurrvalRef | ParamRefBase | UnsetType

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


def validate_required_target_cols(
    target: type[Table], provided: Collection[str], context: str
) -> None:
    missing = [
        n
        for n in target.__pg_column_order__
        if n not in provided
        and not (c := target.__pg_columns__[n]).nullable
        and isinstance(c.default, UnsetType)
        and (c.default_factory, c.default_sql, c.generated) == (None, None, None)
        and not (c.identity or c.server_managed)
    ]
    if missing:
        raise QueryBuildError(
            f"{context}(by_name=True) on {target.__name__} missing required cols: {missing}"
        )


def table_present_cols(table: type[Table], instances: Sequence[Table]) -> frozenset[str]:
    return frozenset(
        name
        for idx, name in enumerate(table.__pg_column_order__)
        if (c := table.__pg_columns__[name]).generated is None
        and not all(is_col_omitted(r, idx, c, getattr(r, c.slot_name)) for r in instances)
    )


def merge_assignments(
    table: type[Table], assignments: Sequence[Assign], target_map: dict[str, UpdateValue]
) -> set[str]:
    explicit: set[str] = set()
    for item in assignments:
        col = item.column
        if table.__pg_columns__.get(col.name) is not col:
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


def fixed_variant(target: type[Table]) -> tuple[str, PgValue] | None:
    inh = target.__pg_inheritance__
    if isinstance(inh, StiVariantInfo):
        return (inh.discriminator_col, inh.variant)
    if isinstance(inh, CtiSubtypeInfo) and inh.disjoint is not None:
        return (inh.disjoint.discriminator_col, inh.disjoint.variant)
    return None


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
    trows: list[Table] = []
    for r in rows:
        if not isinstance(r, cls):
            raise QueryBuildError(f"{ctx}(by_name=True) expected homogeneous {cls.__name__} rows")
        trows.append(r)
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
    first = rows[0]
    mrows: list[Mapping[str, PgValue]] = []
    if isinstance(first, Create):
        ctbl = first.target
        for r in rows:
            if not isinstance(r, Create) or r.target is not ctbl:
                raise QueryBuildError(f"{ctx}(by_name=True) expected Create[{ctbl.__name__}] rows")
            mrows.append(r._values)
        fields = list(dict.fromkeys(k for m in mrows for k in m))
        types = {} if ctbl is target else {k: ctbl.__pg_columns__[k].pg_type for k in fields}
        return MappingRows(rows=tuple(mrows)), fields, types, {}
    for r in rows:
        if not isinstance(r, Mapping):
            raise QueryBuildError(f"{ctx}(by_name=True) expected homogeneous Mapping rows")
        mrows.append(r)
    return (
        MappingRows(rows=tuple(mrows)),
        list(dict.fromkeys(str(k) for m in mrows for k in m)),
        {},
        {},
    )


def classify_rows(rows: tuple[object, ...], target: type[Table], ctx: str) -> ClassifiedRows:
    first = rows[0]
    if isinstance(first, Table):
        return _classify_table_rows(rows, type(first), target, ctx)
    if isinstance(first, (Create, Mapping)):
        return _classify_mapping_rows(rows, target, ctx)
    if (names := attr_field_names(first)) is not None:
        if any(type(r) is not type(first) for r in rows):
            raise QueryBuildError(
                f"{ctx}(by_name=True) expected homogeneous {type(first).__name__} rows"
            )
        return AttrRows(rows=rows), names, {}, {}
    raise QueryBuildError(f"{ctx}(by_name=True) unsupported source type: {type(first).__name__}")


def can_default_insert(tbl: type[Table]) -> bool:
    """Return True when every non-generated column is nullable, identity, or has a default."""
    return all(
        c.generated is not None
        or c.nullable
        or c.identity
        or c.default_sql is not None
        or c.default is not UNSET
        or c.default_factory is not None
        for c in tbl.__pg_columns__.values()
    )


def default_insert_nulls(tbl: type[Table]) -> tuple[str, ...]:
    """Nullable columns without any default: a default-only insert binds them to NULL."""
    return tuple(
        name
        for name, c in tbl.__pg_columns__.items()
        if c.generated is None
        and c.nullable
        and not c.identity
        and c.default_sql is None
        and c.default is UNSET
        and c.default_factory is None
    )
