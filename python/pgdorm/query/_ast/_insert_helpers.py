"""Helper dataclasses and validators for `Insert[T]` and `InsertMany[T]` AST builders."""

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm._compat import HasModelFieldsProto, NamedTupleProto
from pgdorm.enums import RowLockMode
from pgdorm.model import (
    AliasedExpr,
    Assign,
    BoolPredicate,
    ColBase,
    ColNode,
    Create,
    ExprBase,
    LitNode,
    ParamRef,
    PgType,
    QueryBuildError,
    Table,
    UnsetType,
    UntypedParamRef,
    coerce_bool_predicate,
)
from pgdorm.query._ast._dml import _check_assign_column, _normalize_exclude
from pgdorm.query._ast._setop_cte import raw_projected_entries
from pgdorm.query._ast._sources import ReadQuery, _pg_types_compatible, as_select_like
from pgdorm.query._clauses import UnsafeDmlError, excluded


@dataclass(frozen=True, kw_only=True, slots=True)
class OnConflictSpec:
    """`ON CONFLICT (...) [WHERE ...] DO NOTHING | DO UPDATE SET ... | DO SELECT [FOR ...]`."""

    kind: str  # "nothing" | "update" | "select"
    target_cols: tuple[str, ...] = ()
    target_items: tuple[str | ExprBase, ...] = ()
    target_where: ExprBase | None = None
    update_assignments: tuple[tuple[str, object], ...] = ()
    update_by_name: bool = False
    update_exclude: tuple[str, ...] = ()
    update_where: ExprBase | None = None
    for_lock: RowLockMode | None = None


def _validate_conflict_expr(table: type[Table], expr: ExprBase) -> None:
    if expr.contains_aggregate() or expr.contains_window():
        raise QueryBuildError("on_conflict expression target cannot contain aggregates or windows")
    if expr._subqueries:
        raise QueryBuildError("on_conflict expression target cannot contain subqueries")
    t_cols = table.__pg_meta__.columns
    t_name = table.__pg_meta__.table
    stack = [expr.node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ColNode) and (
            (cur.table is not None and cur.table != t_name) or cur.name not in t_cols
        ):
            raise QueryBuildError(
                f"on_conflict expression references unknown column '{cur.name}' on {table.__name__}"
            )
        stack.extend(cur.children())


def _validate_conflict_col(
    table: type[Table], t_cols: Mapping[str, ColBase], item: ColBase, col_names: list[str]
) -> str:
    if item.owner is not None and not issubclass(table, item.owner):
        raise QueryBuildError(f"Column '{item.name}' does not belong to {table.__name__}")
    if item.name not in t_cols:
        raise QueryBuildError(f"Unknown column '{item.name}' on {table.__name__}")
    if item.name in col_names:
        raise QueryBuildError(f"Duplicate conflict target column '{item.name}'")
    return item.name


def normalize_conflict_targets(
    table: type[Table], targets: Sequence[object]
) -> tuple[tuple[str, ...], tuple[str | ExprBase, ...]]:
    t_cols = table.__pg_meta__.columns
    col_names: list[str] = []
    items: list[str | ExprBase] = []
    seen_expr_nodes: list[object] = []
    for item in targets:
        if isinstance(item, ColBase):
            cname = _validate_conflict_col(table, t_cols, item, col_names)
            col_names.append(cname)
            items.append(cname)
        elif isinstance(item, ExprBase):
            _validate_conflict_expr(table, item)
            if item.node in seen_expr_nodes:
                raise QueryBuildError("Duplicate conflict target expression")
            seen_expr_nodes.append(item.node)
            items.append(item)
        else:
            raise QueryBuildError(
                f"on_conflict target must be a Table column or Expr, got {type(item).__name__}"
            )
    return tuple(col_names), tuple(items)


def coerce_conflict_target_where(
    targets: Sequence[object], target_where: BoolPredicate | None
) -> ExprBase | None:
    if target_where is None:
        return None
    if not targets:
        raise QueryBuildError("on_conflict(target_where=...) requires at least one conflict target")
    return coerce_bool_predicate(target_where, context="on_conflict(target_where=...)")


def collect_oc_update_cols(
    table: type[Table],
    t_cols: Mapping[str, ColBase],
    update_cols: Sequence[ColBase],
) -> list[tuple[str, object]]:
    pairs: list[tuple[str, object]] = []
    for ucol in update_cols:
        if not isinstance(ucol, ColBase):
            raise QueryBuildError(f"Unknown column '{ucol}' on {table.__name__}")
        if ucol.name not in t_cols or (
            ucol.owner is not None and not issubclass(table, ucol.owner)
        ):
            raise QueryBuildError(f"Unknown column '{ucol.name}' on {table.__name__}")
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
        if col.owner is not None and not issubclass(table, col.owner):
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
    if table.__pg_meta__.append_only:
        raise UnsafeDmlError(
            f"Cannot use on_conflict_do_update() on append-only table '{table.__name__}' "
            "(append_only=True)"
        )
    if not targets:
        raise QueryBuildError("on_conflict_do_update() requires at least one conflict target")
    target_names, target_items = normalize_conflict_targets(table, targets)
    excl_names = _normalize_exclude(exclude, by_name=by_name)
    t_cols = table.__pg_meta__.columns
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
        target_items=target_items,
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
        if not isinstance(c, ColBase) or c.owner is None or not issubclass(table, c.owner):
            raise QueryBuildError(f"Column {c!r} does not belong to {table.__name__}")
        if c.generated is not None:
            raise QueryBuildError(
                f"Cannot insert into generated column '{c.name}' on {table.__name__}"
            )
        if c.name in seen:
            raise QueryBuildError(f"Duplicate target column '{c.name}' in Insert.from_select()")
        seen.add(c.name)
        col_names.append(c.name)
    return tuple(col_names)


def infer_from_select_cols(table: type[Table], query: ReadQuery[object]) -> tuple[str, ...]:
    """Match projected column names of `query` against writable columns on `table`."""
    entries = raw_projected_entries(query)
    if not entries:
        raise QueryBuildError(
            f"Insert.from_select() could not infer projected column names for {table.__name__}; "
            "use .columns(...) on the source query or pass columns=(...)"
        )
    t_cols = table.__pg_meta__.columns
    seen: set[str] = set()
    col_names: list[str] = []
    for idx, (cname, _, _) in enumerate(entries):
        if cname is None:
            raise QueryBuildError(
                f"Insert.from_select() projection at position {idx} has no column name; "
                "use .alias(...) or pass columns=(...)"
            )
        if cname in seen:
            raise QueryBuildError(
                f"Insert.from_select() has duplicate projected column name {cname!r}; "
                "use .alias(...) or pass columns=(...)"
            )
        col = t_cols.get(cname)
        if col is None:
            raise QueryBuildError(
                f"Insert.from_select() column {cname!r} does not exist on {table.__name__}; "
                "use .alias(...) or pass columns=(...)"
            )
        if col.generated is not None:
            raise QueryBuildError(
                f"Cannot insert into generated column {cname!r} on {table.__name__}; "
                "use .select_except(...) or pass columns=(...)"
            )
        seen.add(cname)
        col_names.append(cname)
    return tuple(col_names)


def validate_from_select_sti_disc(
    table: type[Table], col_names: tuple[str, ...], query: ReadQuery[object]
) -> None:
    """Reject non-matching STI discriminator projections in `Insert.from_select()`."""
    meta = table.__pg_meta__
    inh = meta.inheritance
    if inh is None or inh.discriminator_col is None or meta.variant is None:
        return
    disc_col = inh.discriminator_col
    if disc_col not in col_names:
        return
    idx = col_names.index(disc_col)
    sel = as_select_like(query)
    if sel is not None and sel.explicit_columns and idx < len(sel.explicit_columns):
        proj = sel.explicit_columns[idx]
        if isinstance(proj, AliasedExpr):
            proj = proj.inner
        if (
            isinstance(proj, ExprBase)
            and isinstance(node := proj.to_expr_node(), LitNode)
            and node.value == meta.variant
        ):
            return
    raise QueryBuildError(
        f"Insert.from_select() into STI variant {table.__name__} cannot assign a different "
        f"value to discriminator column {disc_col!r} (expected {meta.variant!r}); "
        f"omit {disc_col!r} to let pgdorm set it automatically"
    )


def validate_by_name_source_obj(row: object) -> None:
    if isinstance(row, (Mapping, Table, Create)):
        return
    cls = type(row)
    if (
        dataclasses.is_dataclass(cls)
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
        return set(row._values.keys())
    if isinstance(row, Table):
        return set(type(row).__pg_meta__.columns.keys())
    cls = type(row)
    if dataclasses.is_dataclass(cls):
        return set(cls.__dataclass_fields__.keys())
    return (
        set(cls.model_fields.keys())
        if isinstance(cls, HasModelFieldsProto) and isinstance(cls.model_fields, Mapping)
        else (
            set(cls._fields)
            if isinstance(row, tuple) and isinstance(cls, NamedTupleProto)
            else set()
        )
    )


def _source_col_pg_types(row: object) -> dict[str, str]:
    src_tbl = (
        row._target if isinstance(row, Create) else (type(row) if isinstance(row, Table) else None)
    )
    if src_tbl is None:
        return {}
    return {c: col.pg_type for c, col in src_tbl.__pg_meta__.columns.items()}


def _validate_override_entry(
    table: type[Table], t_cols: Mapping[str, ColBase], k: str, v: object, *, validate_col: bool
) -> None:
    if k not in t_cols:
        raise QueryBuildError(f"Unknown override column '{k}' on {table.__name__}")
    col = t_cols[k]
    if col.generated is not None:
        raise QueryBuildError(f"Cannot override generated column '{k}' on {table.__name__}")
    if validate_col and not isinstance(v, (ExprBase, ParamRef, UntypedParamRef, UnsetType)):
        col._validate_col_value(v)


def _is_required_insert_col(table: type[Table], cname: str, col: ColBase) -> bool:
    inh = table.__pg_meta__.inheritance
    if inh is not None and cname == inh.discriminator_col:
        return False
    if (
        col.nullable
        or col.identity
        or col.generated is not None
        or col.server_managed
        or col.is_created_at
        or col.is_updated_at
        or col.is_public_id
        or col.default_sql is not None
        or col.default_factory is not None
    ):
        return False
    return isinstance(col.default, UnsetType)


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
    if col.generated is not None:
        if is_tbl_row:
            return
        raise QueryBuildError(
            f"Source field '{fname}' does not match a writable column on {table.__name__}"
        )
    if fname in src_pg and not col.identity:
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
    t_cols = table.__pg_meta__.columns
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
                f"insert().values() expected Create[{first._target.__name__}], "
                f"got {type(r).__name__}"
            )


def _check_homogeneous_by_name_rows(row_tuple: tuple[object, ...]) -> None:
    if len(row_tuple) <= 1:
        return
    first, rest = row_tuple[0], row_tuple[1:]
    if isinstance(first, Mapping):
        if any(not isinstance(r, Mapping) for r in rest):
            raise QueryBuildError("insert().values() expected homogeneous Mapping rows")
        return
    if isinstance(first, Create):
        _check_homogeneous_create_rows(first, rest)
        return
    first_cls = type(first)
    for r in rest:
        if type(r) is not first_cls:
            raise QueryBuildError(
                f"insert().values() expected homogeneous {first_cls.__name__} rows, "
                f"got {type(r).__name__}"
            )


def _validate_by_name_many_row(r: object) -> None:
    validate_by_name_source_obj(r)
    if isinstance(r, Mapping) and any(isinstance(v, ExprBase) for v in r.values()):
        raise QueryBuildError(
            "insert().values() does not support SQL Expr values; "
            "use single-row pgd.insert(...).values(...) or pipe.stage(...) + pgd.merge(...)"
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
    t_cols = tbl.__pg_meta__.columns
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
        raise QueryBuildError("insert().values(by_name=True) matched 0 columns")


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
                f"insert().values() does not support SQL Expr override '{k}'; "
                "use single-row pgd.insert(...).values(...) or pipe.stage(...) + pgd.merge(...)"
            )
    if by_name:
        _validate_by_name_insert_many(tbl, row_tuple, overrides, exclude)
        return
    for r in row_tuple:
        if not isinstance(r, (tbl, Create)):
            raise TypeError(
                f"insert().values() expects {tbl.__name__} or Create instances "
                "(or pass by_name=True)"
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
        first_mask = first._pg_supplied_mask
        for r in rows[1:]:
            if not isinstance(r, Table) or r._pg_supplied_mask != first_mask:
                raise QueryBuildError(
                    "on_conflict_do_update(by_name=True) cannot infer update columns across "
                    "Table rows with heterogeneous supplied sets"
                )
