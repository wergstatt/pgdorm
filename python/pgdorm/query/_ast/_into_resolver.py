"""Nested `.into(RowModel)` resolution for joined tables, outer-join nullability, and includes."""

from collections.abc import Sequence
from typing import Any

from pgdorm.model import (
    ColBase,
    ColNode,
    NamedExpr,
    QueryBuildError,
    TableMeta,
    TypeTableMeta,
)
from pgdorm.query._ast._into_bindings import (
    SourceBinding,
    assign_include_col_indices,
    compute_source_bindings,
    resolve_explicit_columns_into,
    resolve_explicit_columns_with_includes,
)
from pgdorm.query._ast._into_bindings import is_collection_of_model as _is_collection_of_model
from pgdorm.query._ast._into_bindings import is_nested_model_ann as _is_nested_model_ann
from pgdorm.query._ast._into_bindings import is_pure_container_dto as _is_pure_container_dto
from pgdorm.query._ast._into_bindings import is_scalar_col_field as _is_scalar_col_field
from pgdorm.query._ast._into_bindings import table_col_map as _table_col_map
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
)
from pgdorm.query._ast._sources import unwrap_table_cls
from pgdorm.query._clauses import (
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedScalarSlot,
    extract_row_model_fields,
    is_optional_annotation,
    is_row_model_cls,
    resolve_field_post,
    unwrap_optional_inner,
    validate_into_model_cls,
    wrap_flat_into_target,
    wrap_nested_into_target,
)


def _match_binding_for_field(
    field_name: str,
    child_cls: type[object],
    bindings: Sequence[SourceBinding],
    *,
    is_table_field: bool,
) -> SourceBinding:
    if is_table_field:
        return _match_table_field_binding(field_name, child_cls, bindings)
    explicit_alias = [
        b
        for b in bindings
        if b.alias == field_name and b.alias != getattr(b.table_cls, "__pg_table__", "")
    ]
    if len(explicit_alias) == 1:
        return explicit_alias[0]
    by_tname = [b for b in bindings if getattr(b.table_cls, "__pg_table__", "") == field_name]
    if len(by_tname) == 1:
        return by_tname[0]
    if len(by_tname) > 1:
        raise QueryBuildError(f"Field '{field_name}' ambiguously matches multiple joined tables")
    exact_alias = [b for b in bindings if b.alias == field_name]
    if len(exact_alias) == 1:
        return exact_alias[0]
    return _match_dto_by_column_coverage(field_name, child_cls, bindings)


def _match_table_field_binding(
    field_name: str, child_cls: type[object], bindings: Sequence[SourceBinding]
) -> SourceBinding:
    exact_alias = [b for b in bindings if b.alias == field_name]
    if len(exact_alias) == 1:
        b = exact_alias[0]
        if issubclass(b.table_cls, child_cls):
            return b
        raise QueryBuildError(
            f"Field '{field_name}' matched {b.table_cls.__name__}, "
            f"which is not a {child_cls.__name__}"
        )
    by_cls = [b for b in bindings if issubclass(b.table_cls, child_cls)]
    if len(by_cls) == 1:
        return by_cls[0]
    if len(by_cls) > 1:
        raise QueryBuildError(
            f"Field '{field_name}' ambiguously matches multiple joined tables for "
            f"{child_cls.__name__}"
        )
    raise QueryBuildError(
        f"Field '{field_name}' ({child_cls.__name__}) does not match any FROM/JOIN table"
    )


def _match_dto_by_column_coverage(
    field_name: str, child_cls: type[object], bindings: Sequence[SourceBinding]
) -> SourceBinding:
    child_fields = extract_row_model_fields(child_cls)
    scalar_names = [
        fn
        for fn, ann in child_fields
        if not _is_nested_model_ann(ann) and not _is_collection_of_model(ann)[0]
    ]
    if not scalar_names:
        raise QueryBuildError(f"Field '{field_name}' does not match any joined table")
    cov = [b for b in bindings if all(sn in _table_col_map(b.table_cls) for sn in scalar_names)]
    if len(cov) == 1:
        return cov[0]
    if len(cov) > 1:
        raise QueryBuildError(f"Field '{field_name}' ambiguously matches multiple joined tables")
    raise QueryBuildError(f"Field '{field_name}' does not match any joined table")


def _match_include(
    field_name: str, elem_cls: type[object], includes: Sequence[IncludeSpec]
) -> IncludeSpec | None:
    for inc in includes:
        if inc.alias == field_name:
            actual_tbl = unwrap_table_cls(inc.target)
            if isinstance(elem_cls, (TableMeta, TypeTableMeta)) and not issubclass(
                actual_tbl, elem_cls
            ):
                raise QueryBuildError(
                    f"Field '{field_name}' matched {actual_tbl.__name__}, "
                    f"which is not a {elem_cls.__name__}"
                )
            return inc
    matching = [
        inc
        for inc in includes
        if isinstance(elem_cls, (TableMeta, TypeTableMeta))
        and issubclass(unwrap_table_cls(inc.target), elem_cls)
    ]
    if len(matching) == 1:
        return matching[0]
    if len(matching) > 1:
        raise QueryBuildError(f"Field '{field_name}' ambiguously matches multiple includes")
    if is_row_model_cls(elem_cls):
        dto_fields = [fn for fn, _ in extract_row_model_fields(elem_cls)]
        cov = [
            inc
            for inc in includes
            if all(fn in _table_col_map(unwrap_table_cls(inc.target)) for fn in dto_fields)
        ]
        if len(cov) == 1:
            return cov[0]
        if len(cov) > 1:
            raise QueryBuildError(f"Field '{field_name}' ambiguously matches multiple includes")
    return None


def _build_table_node(
    binding: SourceBinding, *, optional: bool, proj_cols: list[object]
) -> NestedIntoPlan:
    cols_map = _table_col_map(binding.table_cls)
    scalars: list[NestedScalarSlot] = []
    pres_indices: list[int] = []
    pk_set = set(getattr(binding.table_cls, "__pg_pk_order__", ()))
    for cname, col in cols_map.items():
        bound_col = (
            getattr(binding.source, cname)
            if getattr(col, "table_alias", None) != binding.alias
            else col
        )
        idx = len(proj_cols)
        proj_cols.append(bound_col)
        if cname in pk_set or not pres_indices:
            pres_indices.append(idx)
        scalars.append(NestedScalarSlot(field_name=cname, col_index=idx))
    if getattr(binding.table_cls, "__pg_optimistic_lock__", False) and "xmin" not in cols_map:
        xmin_idx = len(proj_cols)
        xmin_node = ColNode(table=binding.alias, name="xmin", pg_type="xid")
        proj_cols.append(NamedExpr(xmin_node, name="xmin", pg_type="xid"))
        scalars.append(NestedScalarSlot(field_name="xmin", col_index=xmin_idx))
    return NestedIntoPlan(
        model_cls=binding.table_cls,
        is_table=True,
        optional=optional,
        presence_indices=tuple(pres_indices),
        scalars=tuple(scalars),
        children=(),
    )


def _resolve_scalar_from_bindings(
    fname: str,
    ann: object,
    owner_cls_name: str,
    primary: SourceBinding | None,
    all_bindings: Sequence[SourceBinding],
    *,
    skip_outer_null_check: bool = False,
) -> tuple[SourceBinding, ColBase]:
    if primary is not None and fname in _table_col_map(primary.table_cls):
        binding = primary
    else:
        hits = [b for b in all_bindings if fname in _table_col_map(b.table_cls)]
        if len(hits) == 1:
            binding = hits[0]
        elif len(hits) > 1:
            raise QueryBuildError(
                f"Field '{fname}' on {owner_cls_name} is ambiguous across joined tables"
            )
        else:
            root_name = primary.table_cls.__name__ if primary is not None else "source"
            raise QueryBuildError(
                f"Field '{fname}' on {owner_cls_name} does not exist on {root_name}"
            )
    if binding.nullable_via_outer and not skip_outer_null_check and not is_optional_annotation(ann):
        raise QueryBuildError(
            f"Field '{fname}' on {owner_cls_name} targets an outer-joined table "
            "and must be typed as optional (| None)"
        )
    return binding, getattr(binding.source, fname)


def _resolve_nested_child_field(
    fname: str,
    ann: object,
    owner_cls_name: str,
    all_bindings: Sequence[SourceBinding],
    proj_cols: list[object],
    include_slots_out: list[tuple[IncludeSpec, NestedIncludeSlot]],
) -> NestedIntoPlan:
    inner = unwrap_optional_inner(ann)
    assert isinstance(inner, type)
    child_opt = is_optional_annotation(ann)
    is_tbl = isinstance(inner, (TableMeta, TypeTableMeta))
    if not is_tbl and _is_pure_container_dto(inner):
        return _build_dto_plan(
            inner,
            None,
            all_bindings,
            (),
            optional=child_opt,
            proj_cols=proj_cols,
            include_slots_out=include_slots_out,
        )
    target_b = _match_binding_for_field(fname, inner, all_bindings, is_table_field=is_tbl)
    if target_b.nullable_via_outer and not child_opt:
        raise QueryBuildError(
            f"Field '{fname}' on {owner_cls_name} targets an outer-joined table "
            f"and must be typed as {inner.__name__} | None"
        )
    if is_tbl:
        return _build_table_node(target_b, optional=child_opt, proj_cols=proj_cols)
    return _build_dto_plan(
        inner,
        target_b,
        all_bindings,
        (),
        optional=child_opt,
        proj_cols=proj_cols,
        include_slots_out=include_slots_out,
    )


def _check_include_proj_conflict(
    include_slots_out: list[tuple[IncludeSpec, NestedIncludeSlot]],
    inc: IncludeSpec,
    slot: NestedIncludeSlot,
) -> None:
    for prev_inc, prev_slot in include_slots_out:
        if prev_inc.alias == inc.alias and prev_slot.col_names != slot.col_names:
            raise QueryBuildError(
                f"Include '{inc.alias}' bound with conflicting projections "
                f"{prev_slot.col_names!r} vs {slot.col_names!r}"
            )


def _build_dto_plan(
    model_cls: type[object],
    primary: SourceBinding | None,
    all_bindings: Sequence[SourceBinding],
    includes: Sequence[IncludeSpec],
    *,
    optional: bool,
    proj_cols: list[object],
    include_slots_out: list[tuple[IncludeSpec, NestedIncludeSlot]],
) -> NestedIntoPlan:
    scalars: list[NestedScalarSlot] = []
    children: list[tuple[str, NestedIntoPlan]] = []
    inc_slots: list[NestedIncludeSlot] = []
    pres_indices: list[int] = []
    field_order: list[str] = []
    for fname, ann in extract_row_model_fields(model_cls):
        field_order.append(fname)
        is_coll, elem_cls, as_tuple = _is_collection_of_model(ann)
        if is_coll and elem_cls is not None:
            inc = _match_include(fname, elem_cls, includes)
            if inc is None:
                raise QueryBuildError(
                    f"Field '{fname}' on {model_cls.__name__} does not match any .include(...)"
                )
            slot = _build_include_slot(fname, elem_cls, inc, as_tuple=as_tuple)
            _check_include_proj_conflict(include_slots_out, inc, slot)
            inc_slots.append(slot)
            include_slots_out.append((inc, slot))
            continue
        if _is_nested_model_ann(ann) and not _is_scalar_col_field(
            fname, ann, primary, all_bindings
        ):
            child_plan = _resolve_nested_child_field(
                fname, ann, model_cls.__name__, all_bindings, proj_cols, include_slots_out
            )
            children.append((fname, child_plan))
            continue
        _, col = _resolve_scalar_from_bindings(
            fname,
            ann,
            model_cls.__name__,
            primary,
            all_bindings,
            skip_outer_null_check=optional,
        )
        idx = len(proj_cols)
        proj_cols.append(col)
        pres_indices.append(idx)
        post = resolve_field_post(col, ann, label=f"{model_cls.__name__}.{fname}")
        scalars.append(NestedScalarSlot(field_name=fname, col_index=idx, post=post))
    return NestedIntoPlan(
        model_cls=model_cls,
        is_table=False,
        optional=optional,
        presence_indices=tuple(pres_indices),
        scalars=tuple(scalars),
        children=tuple(children),
        includes=tuple(inc_slots),
        field_order=tuple(field_order),
    )


def _build_include_slot(
    field_name: str, elem_cls: type[object], inc: IncludeSpec, *, as_tuple: bool
) -> NestedIncludeSlot:
    target_tbl = unwrap_table_cls(inc.target)
    t_cols = _table_col_map(target_tbl)
    if isinstance(elem_cls, (TableMeta, TypeTableMeta)):
        names = list(t_cols.keys())
        if getattr(target_tbl, "__pg_optimistic_lock__", False) and "xmin" not in names:
            names.append("xmin")
        col_names = tuple(names)
        posts = tuple(
            resolve_field_post(
                t_cols[c],
                Any,  # typing-boundary: Table-typed child hydrates via table column metadata
                label=f"{target_tbl.__name__}.{c}",
            )
            if c in t_cols
            else None
            for c in col_names
        )
    else:
        dto_fields = extract_row_model_fields(elem_cls)
        col_names = tuple(fn for fn, _ in dto_fields)
        missing = [fn for fn in col_names if fn not in t_cols]
        if missing:
            raise QueryBuildError(
                f"Fields {missing} on {elem_cls.__name__} do not exist on {target_tbl.__name__}"
            )
        posts = tuple(
            resolve_field_post(t_cols[fn], ann, label=f"{elem_cls.__name__}.{fn}")
            for fn, ann in dto_fields
        )
    has_array = any(t_cols[c].pg_type.endswith("[]") for c in col_names if c in t_cols)
    is_jsonb = inc.limit is not None or inc.on_expr is not None or has_array
    return NestedIncludeSlot(
        field_name=field_name,
        alias=inc.alias,
        elem_cls=elem_cls,
        col_indices=(),
        col_names=col_names,
        as_tuple=as_tuple,
        is_jsonb_rows=is_jsonb,
        post_specs=posts,
    )


def resolve_select_into(
    model_cls_obj: object,
    root: object,
    joins: Sequence[JoinSpec],
    laterals: Sequence[LateralJoinSpec],
    asofs: Sequence[AsofJoinSpec],
    knns: Sequence[KnnJoinSpec],
    includes: Sequence[IncludeSpec],
    explicit_columns: tuple[object, ...],
) -> tuple[object, tuple[object, ...], tuple[tuple[IncludeSpec, NestedIncludeSlot], ...]]:
    """Resolve `.into(RowModel)` for a `Select`, returning `(target, proj_cols, include_slots)`."""
    model_cls = validate_into_model_cls(model_cls_obj)
    bindings, outer_aliases = compute_source_bindings(root, joins, laterals, asofs, knns)
    if explicit_columns and not includes:
        return (
            resolve_explicit_columns_into(model_cls, explicit_columns, outer_aliases),
            explicit_columns,
            (),
        )
    if explicit_columns and includes:
        return resolve_explicit_columns_with_includes(
            model_cls,
            explicit_columns,
            includes,
            outer_aliases,
            is_coll_fn=_is_collection_of_model,
            match_inc_fn=_match_include,
            build_slot_fn=_build_include_slot,
        )
    fields = extract_row_model_fields(model_cls)
    if not bindings and hasattr(root, "_projected_cols") and not includes:
        cte_cols = tuple(root.col(fn, object) for fn, _ in fields)  # ty: ignore[missing-attribute]
        col_map: dict[str, ColBase | None] = dict.fromkeys(fn for fn, _ in fields)
        return wrap_flat_into_target(model_cls, col_map), cte_cols, ()
    primary_opt = bindings[0] if bindings else None
    has_nested = any(
        (_is_nested_model_ann(ann) and not _is_scalar_col_field(fn, ann, primary_opt, bindings))
        or _is_collection_of_model(ann)[0]
        for fn, ann in fields
    )
    if not has_nested and not includes and len(bindings) == 1:
        root_b = bindings[0]
        t_cols = _table_col_map(root_b.table_cls)
        missing = [fn for fn, _ in fields if fn not in t_cols]
        if missing:
            raise QueryBuildError(
                f"Fields {missing} on {model_cls.__name__} do not exist on "
                f"{root_b.table_cls.__name__}"
            )
        cols = tuple(getattr(root_b.source, fn) for fn, _ in fields)
        col_map = {fn: getattr(root_b.source, fn) for fn, _ in fields}
        return wrap_flat_into_target(model_cls, col_map), cols, ()
    proj_cols: list[object] = []
    inc_slots_out: list[tuple[IncludeSpec, NestedIncludeSlot]] = []
    plan = _build_dto_plan(
        model_cls,
        primary_opt,
        bindings,
        includes,
        optional=False,
        proj_cols=proj_cols,
        include_slots_out=inc_slots_out,
    )
    plan, indexed_pairs = assign_include_col_indices(plan, inc_slots_out, len(proj_cols))
    return wrap_nested_into_target(plan), tuple(proj_cols), indexed_pairs


__all__ = ["SourceBinding", "compute_source_bindings", "resolve_select_into"]
