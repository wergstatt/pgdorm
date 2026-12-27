"""Helper dataclasses and validators for `Insert[T]` and `InsertMany[T]` AST builders."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.enums import RowLockMode
from pgdorm.model import (
    Assign,
    BoolPredicate,
    ColBase,
    Create,
    ExprBase,
    ParamRef,
    PgType,
    QueryBuildError,
    Table,
    UnsetType,
    UntypedParamRef,
    coerce_bool_predicate,
)
from pgdorm.query._ast._dml import _check_assign_column, _normalize_exclude
from pgdorm.query._ast._sources import _pg_types_compatible
from pgdorm.query._clauses import excluded


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictSpec:
    """`ON CONFLICT (...) DO NOTHING | DO UPDATE SET ... | DO SELECT [FOR ...]` specification."""

    kind: str  # "nothing" | "update" | "select"
    target_cols: tuple[str, ...] = ()
    target_where: ExprBase | None = None
    update_assignments: tuple[tuple[str, object], ...] = ()
    update_by_name: bool = False
    update_exclude: tuple[str, ...] = ()
    update_where: ExprBase | None = None
    for_lock: RowLockMode | None = None


def normalize_conflict_targets(table: type[Table], targets: Sequence[object]) -> tuple[str, ...]:
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    names: list[str] = []
    for item in targets:
        if not isinstance(item, ColBase):
            raise QueryBuildError(
                f"on_conflict target must be a Table column, got {type(item).__name__}"
            )
        owner = getattr(item, "owner", None)
        if owner is not None and not issubclass(table, owner):
            raise QueryBuildError(f"Column '{item.name}' does not belong to {table.__name__}")
        if item.name not in t_cols:
            raise QueryBuildError(f"Unknown column '{item.name}' on {table.__name__}")
        if item.name in names:
            raise QueryBuildError(f"Duplicate conflict target column '{item.name}'")
        names.append(item.name)
    return tuple(names)


def collect_oc_update_cols(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    update_cols: Sequence[ColBase],
) -> list[tuple[str, object]]:
    pairs: list[tuple[str, object]] = []
    for ucol in update_cols:
        owner = getattr(ucol, "owner", None)
        bad_owner = owner is not None and not issubclass(table, owner)
        if not isinstance(ucol, ColBase) or ucol.name not in t_cols or bad_owner:
            raise QueryBuildError(
                f"Unknown column '{getattr(ucol, 'name', ucol)}' on {table.__name__}"
            )
        _check_assign_column(table, ucol.name, context="on_conflict_do_update", allow_stamps=True)
        pairs.append((ucol.name, excluded(ucol)))
    return pairs


def collect_oc_assignments[A](
    table: type[Table],
    assignments: Assign[A] | Sequence[Assign[A]],
    kwargs: Mapping[str, object],
) -> list[tuple[str, object]]:
    seq = (assignments,) if isinstance(assignments, Assign) else assignments
    pairs: list[tuple[str, object]] = []
    for assign in seq:
        if not isinstance(assign, Assign):
            raise TypeError(
                f"assignments= expects Col.to(...) Assign items, got {type(assign).__name__}"
            )
        col = assign.col
        assert isinstance(col, ColBase)
        owner = getattr(col, "owner", None)
        if owner is not None and not issubclass(table, owner):
            raise QueryBuildError(f"Column '{col.name}' does not belong to {table.__name__}")
        if isinstance(assign.value, UnsetType):
            continue
        _check_assign_column(table, col.name, context="on_conflict_do_update", allow_stamps=True)
        pairs.append((col.name, assign.value))
    for k, v in kwargs.items():
        if isinstance(v, UnsetType):
            continue
        _check_assign_column(table, k, context="on_conflict_do_update", allow_stamps=True)
        pairs.append((k, v))
    return pairs


def build_on_conflict_update[A](
    table: type[Table],
    targets: Sequence[object],
    *,
    update_cols: Sequence[ColBase] = (),
    assignments: Assign[A] | Sequence[Assign[A]] = (),
    by_name: bool = False,
    exclude: Sequence[object] | None = None,
    where: BoolPredicate | None = None,
    kwargs: Mapping[str, object],
) -> OnConflictSpec:
    if not targets:
        raise QueryBuildError("on_conflict_do_update() requires at least one conflict target")
    target_names = normalize_conflict_targets(table, targets)
    excl_names = _normalize_exclude(exclude, by_name=by_name)
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    for ex in excl_names:
        if ex not in t_cols:
            raise QueryBuildError(f"Unknown exclude column '{ex}' on {table.__name__}")
    pairs = collect_oc_update_cols(table, t_cols, update_cols)
    pairs.extend(collect_oc_assignments(table, assignments, kwargs))
    if not pairs and not by_name:
        raise QueryBuildError("on_conflict_do_update() requires at least one column assignment")
    where_pred = (
        coerce_bool_predicate(where, context="on_conflict_do_update(where=...)")
        if where is not None
        else None
    )
    return OnConflictSpec(
        kind="update",
        target_cols=target_names,
        update_assignments=tuple(pairs),
        update_by_name=by_name,
        update_exclude=excl_names,
        update_where=where_pred,
    )


def validate_from_select_cols(table: type[Table], columns: Sequence[ColBase]) -> tuple[str, ...]:
    if not columns:
        raise QueryBuildError("Insert.from_select(columns=...) requires at least one column")
    seen: set[str] = set()
    col_names: list[str] = []
    for c in columns:
        if not isinstance(c, ColBase) or getattr(c, "owner", None) is not table:
            raise QueryBuildError(f"Column {c!r} does not belong to {table.__name__}")
        if getattr(c, "generated", None) is not None:
            raise QueryBuildError(
                f"Cannot insert into generated column '{c.name}' on {table.__name__}"
            )
        if c.name in seen:
            raise QueryBuildError(f"Duplicate target column '{c.name}' in Insert.from_select()")
        seen.add(c.name)
        col_names.append(c.name)
    return tuple(col_names)


def validate_by_name_source_obj(row: object) -> None:
    if isinstance(row, (Mapping, Table, Create)):
        return
    cls = type(row)
    if (
        hasattr(cls, "__dataclass_fields__")
        or (isinstance(row, tuple) and hasattr(cls, "_fields"))
        or hasattr(cls, "model_fields")
    ):
        return
    raise QueryBuildError(f"by_name=True unsupported source type: {cls.__name__}")


def _source_field_names(row: object) -> set[str]:
    if row is None:
        return set()
    if isinstance(row, Mapping):
        return {str(k) for k in row}
    if isinstance(row, Create):
        return set(getattr(row, "_values", {}).keys())
    cls = type(row)
    for attr in ("__pg_columns__", "__dataclass_fields__", "model_fields"):
        if hasattr(cls, attr):
            return set(getattr(cls, attr, {}).keys())
    if isinstance(row, tuple) and hasattr(cls, "_fields"):
        return set(getattr(cls, "_fields", ()))
    return set()


def _source_col_pg_types(row: object) -> dict[str, str]:
    src_tbl = (
        row._target if isinstance(row, Create) else (type(row) if isinstance(row, Table) else None)
    )
    if src_tbl is None:
        return {}
    return {c: col.pg_type for c, col in getattr(src_tbl, "__pg_columns__", {}).items()}


def _validate_override_entry(
    table: type[Table], t_cols: Mapping[str, ColBase], k: str, v: object, *, validate_col: bool
) -> None:
    if k not in t_cols:
        raise QueryBuildError(f"Unknown override column '{k}' on {table.__name__}")
    col = t_cols[k]
    if getattr(col, "generated", None) is not None:
        raise QueryBuildError(f"Cannot override generated column '{k}' on {table.__name__}")
    if validate_col and not isinstance(v, (ExprBase, ParamRef, UntypedParamRef, UnsetType)):
        col._validate_col_value(v)


def _is_required_insert_col(table: type[Table], cname: str, col: ColBase) -> bool:
    inh = getattr(table, "__pg_inheritance__", None)
    disc_col = getattr(inh, "discriminator_col", None) if inh is not None else None
    if disc_col is not None and cname == str(disc_col):
        return False
    if (
        getattr(col, "nullable", False)
        or getattr(col, "identity", False)
        or getattr(col, "generated", None) is not None
        or getattr(col, "server_managed", False)
        or getattr(col, "is_created_at", False)
        or getattr(col, "is_updated_at", False)
        or getattr(col, "is_public_id", False)
        or getattr(col, "default_sql", None) is not None
        or getattr(col, "default_factory", None) is not None
    ):
        return False
    return isinstance(getattr(col, "default", UnsetType()), UnsetType)


def _check_one_by_name_field(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    fname: str,
    src_pg: Mapping[str, str],
    *,
    is_tbl_row: bool,
) -> None:
    col = t_cols.get(fname)
    if col is None:
        raise QueryBuildError(
            f"Source field '{fname}' does not match a writable column on {table.__name__}"
        )
    if getattr(col, "generated", None) is not None:
        if is_tbl_row:
            return
        raise QueryBuildError(
            f"Source field '{fname}' does not match a writable column on {table.__name__}"
        )
    if fname in src_pg and not getattr(col, "identity", False):
        a = PgType.parse(col.pg_type).canonical
        b = PgType.parse(src_pg[fname]).canonical
        if not _pg_types_compatible(a, b):
            raise QueryBuildError(
                f"Incompatible column type for '{fname}': "
                f"target {col.pg_type!r} vs {src_pg[fname]!r}"
            )


def _check_by_name_source_fields(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    row: object,
    src_names: set[str],
    excl_set: set[str],
    overrides: Mapping[str, object],
) -> None:
    is_tbl_row = isinstance(row, Table)
    src_pg = _source_col_pg_types(row)
    for fname in src_names:
        if fname not in excl_set and fname not in overrides:
            _check_one_by_name_field(table, t_cols, fname, src_pg, is_tbl_row=is_tbl_row)
    provided = (src_names - excl_set) | set(overrides.keys())
    missing = [
        c
        for c, col in t_cols.items()
        if _is_required_insert_col(table, c, col) and c not in provided
    ]
    if missing:
        raise QueryBuildError(f"by_name=True missing required cols {missing} on {table.__name__}")


def validate_insert_values_args(
    table: type[Table],
    row: object,
    *,
    by_name: bool,
    exclude: Sequence[str],
    overrides: Mapping[str, object],
) -> None:
    t_cols: Mapping[str, ColBase] = getattr(table, "__pg_columns__", {})
    src_names = _source_field_names(row)
    excl_set = set(exclude)
    for ex in exclude:
        if ex not in t_cols and ex not in src_names:
            raise QueryBuildError(f"Unknown exclude column '{ex}' on {table.__name__}")
    for k, v in overrides.items():
        _validate_override_entry(table, t_cols, k, v, validate_col=(row is None))
    if row is None:
        missing = [
            c
            for c, col in t_cols.items()
            if _is_required_insert_col(table, c, col) and c not in overrides
        ]
        if missing:
            raise QueryBuildError(
                f"Insert.values() missing required cols {missing} on {table.__name__}"
            )
    elif by_name:
        _check_by_name_source_fields(table, t_cols, row, src_names, excl_set, overrides)


def _check_homogeneous_create_rows[T: Table](first: Create[T], rest: tuple[object, ...]) -> None:
    for r in rest:
        if not isinstance(r, Create) or r._target is not first._target:
            raise QueryBuildError(
                f"insert_many() expected Create[{first._target.__name__}], got {type(r).__name__}"
            )


def _check_homogeneous_by_name_rows(row_tuple: tuple[object, ...]) -> None:
    if len(row_tuple) <= 1:
        return
    first, rest = row_tuple[0], row_tuple[1:]
    if isinstance(first, Mapping):
        if any(not isinstance(r, Mapping) for r in rest):
            raise QueryBuildError("insert_many() expected homogeneous Mapping rows")
        return
    if isinstance(first, Create):
        _check_homogeneous_create_rows(first, rest)
        return
    first_cls = type(first)
    for r in rest:
        if type(r) is not first_cls:
            raise QueryBuildError(
                f"insert_many() expected homogeneous {first_cls.__name__} rows, "
                f"got {type(r).__name__}"
            )


def _validate_by_name_many_row(r: object) -> None:
    validate_by_name_source_obj(r)
    if isinstance(r, Mapping) and any(isinstance(v, ExprBase) for v in r.values()):
        raise QueryBuildError(
            "insert_many() does not support SQL Expr values; "
            "use pg.insert(...).values(...) or pipe.stage(...) + pg.merge(...)"
        )


def _validate_by_name_insert_many(
    tbl: type[Table],
    row_tuple: tuple[object, ...],
    overrides: Mapping[str, object],
    exclude: Sequence[str],
) -> None:
    if not row_tuple:
        return
    first = row_tuple[0]
    t_cols: Mapping[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    excl_set, ov_keys = set(exclude), set(overrides.keys())
    if isinstance(first, (Mapping, Create)):
        union_keys: set[str] = set(ov_keys)
        for r in row_tuple:
            _validate_by_name_many_row(r)
            union_keys.update(_source_field_names(r) - excl_set)
        _check_homogeneous_by_name_rows(row_tuple)
    else:
        validate_by_name_source_obj(first)
        _check_homogeneous_by_name_rows(row_tuple)
        union_keys = ov_keys | (_source_field_names(first) - excl_set)
    if not any(c in t_cols for c in union_keys):
        raise QueryBuildError("insert_many(by_name=True) matched 0 columns")


def validate_insert_many_rows(
    tbl: type[Table],
    row_tuple: tuple[object, ...],
    *,
    by_name: bool,
    overrides: Mapping[str, object],
    exclude: Sequence[str] = (),
) -> None:
    for k, v in overrides.items():
        if isinstance(v, ExprBase):
            raise QueryBuildError(
                f"insert_many() does not support SQL Expr override '{k}'; "
                "use pg.insert(...).values(...) or pipe.stage(...) + pg.merge(...)"
            )
    if by_name:
        _validate_by_name_insert_many(tbl, row_tuple, overrides, exclude)
        return
    for r in row_tuple:
        if not isinstance(r, (tbl, Create)):
            raise TypeError(
                f"insert_many() expects {tbl.__name__} or Create instances (or pass by_name=True)"
            )


def validate_homogeneous_supplied_sets(table: type[Table], rows: tuple[object, ...]) -> None:
    if len(rows) <= 1:
        return
    first = rows[0]
    if isinstance(first, Mapping):
        first_keys = frozenset(first.keys())
        for r in rows[1:]:
            if not isinstance(r, Mapping) or frozenset(r.keys()) != first_keys:
                raise QueryBuildError(
                    "on_conflict_do_update(by_name=True) cannot infer update columns across "
                    "mapping rows with heterogeneous keys"
                )
        return
    if isinstance(first, table):
        first_mask = getattr(first, "_pg_supplied_mask", None)
        for r in rows[1:]:
            if getattr(r, "_pg_supplied_mask", None) != first_mask:
                raise QueryBuildError(
                    "on_conflict_do_update(by_name=True) cannot infer update columns across "
                    "Table rows with heterogeneous supplied sets"
                )
