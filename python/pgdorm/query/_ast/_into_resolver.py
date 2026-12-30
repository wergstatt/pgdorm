"""Nested `.into(RowModel)` resolution for joined tables, outer-join nullability, and includes."""

from collections.abc import Mapping, Sequence
from typing import Any

from pgdorm.model import (
    ColBase,
    ColNode,
    NamedExpr,
    QueryBuildError,
    TableInfo,
    TableMeta,
    TypeTableMeta,
)
from pgdorm.query._ast._into_bindings import (
    SourceBinding,
    _projected_name,
    assign_include_col_indices,
    check_to_one_not_collection,
    check_unused_explicit_and_includes,
    compute_source_bindings,
    index_explicit_columns,
    is_collection_of_model,
    is_nested_model_ann,
    is_pure_container_dto,
    is_scalar_col_field,
    resolve_explicit_columns_into,
    resolve_explicit_columns_with_includes,
    resolve_scalar_explicit_slot,
    table_col_map,
)
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
)
from pgdorm.query._ast._sources import (
    Cte,
    CteRef,
    RecursiveCte,
    WriteCte,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    FieldPostSpec,
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedScalarSlot,
    RowModelField,
    extract_row_model_field_specs,
    is_optional_annotation,
    is_row_model_cls,
    resolve_field_post,
    resolve_model_field_key,
    resolve_required_model_fields,
    unwrap_optional_inner,
    validate_into_model_cls,
    wrap_flat_into_target,
    wrap_nested_into_target,
)


def _match_binding_for_field(
    field_names: Sequence[str],
    child_cls: type[object],
    bindings: Sequence[SourceBinding],
    *,
    is_table_field: bool,
) -> SourceBinding:
    primary_name = field_names[0]
    if is_table_field:
        return _match_table_field_binding(field_names, child_cls, bindings)
    for fn in field_names:
        for b in bindings:
            if b.alias == fn and b.alias != b.table_cls.__pg_meta__.table:
                return b
        by_tname = [b for b in bindings if b.table_cls.__pg_meta__.table == fn]
        if len(by_tname) == 1:
            return by_tname[0]
        if len(by_tname) > 1:
            raise QueryBuildError(f"Field '{fn}' ambiguously matches multiple joined tables")
    return _match_dto_by_column_coverage(primary_name, child_cls, bindings)


def _match_table_field_binding(
    field_names: Sequence[str], child_cls: type[object], bindings: Sequence[SourceBinding]
) -> SourceBinding:
    primary_name = field_names[0]
    for fn in field_names:
        exact_alias = [b for b in bindings if b.alias == fn]
        if len(exact_alias) == 1:
            b = exact_alias[0]
            if issubclass(b.table_cls, child_cls):
                return b
            raise QueryBuildError(
                f"Field '{fn}' matched {b.table_cls.__name__}, which is not a {child_cls.__name__}"
            )
    by_cls = [b for b in bindings if issubclass(b.table_cls, child_cls)]
    if len(by_cls) == 1:
        return by_cls[0]
    if len(by_cls) > 1:
        raise QueryBuildError(
            f"Field '{primary_name}' ambiguously matches multiple joined tables for "
            f"{child_cls.__name__}"
        )
    raise QueryBuildError(
        f"Field '{primary_name}' ({child_cls.__name__}) does not match any FROM/JOIN table"
    )


def _match_dto_by_column_coverage(
    field_name: str, child_cls: type[object], bindings: Sequence[SourceBinding]
) -> SourceBinding:
    child_specs = extract_row_model_field_specs(child_cls)
    scalar_specs = [
        fs
        for fs in child_specs
        if not is_nested_model_ann(fs.annotation) and not is_collection_of_model(fs.annotation)[0]
    ]
    if not scalar_specs:
        raise QueryBuildError(f"Field '{field_name}' does not match any joined table")
    cov = [
        b
        for b in bindings
        if all(
            resolve_model_field_key(sf, table_col_map(b.table_cls)) is not None
            for sf in scalar_specs
        )
    ]
    if len(cov) == 1:
        return cov[0]
    if len(cov) > 1:
        raise QueryBuildError(f"Field '{field_name}' ambiguously matches multiple joined tables")
    raise QueryBuildError(f"Field '{field_name}' does not match any joined table")


def _match_include_by_alias(
    cands: tuple[str, ...], elem_cls: type[object], includes: Sequence[IncludeSpec]
) -> IncludeSpec | None:
    for fn in cands:
        for inc in includes:
            if inc.alias != fn:
                continue
            actual_tbl = unwrap_table_cls(inc.target)
            if isinstance(elem_cls, (TableMeta, TypeTableMeta)) and not issubclass(
                actual_tbl, elem_cls
            ):
                raise QueryBuildError(
                    f"Field '{fn}' matched {actual_tbl.__name__}, "
                    f"which is not a {elem_cls.__name__}"
                )
            return inc
    return None


def _match_include(
    field_names: str | Sequence[str], elem_cls: type[object], includes: Sequence[IncludeSpec]
) -> IncludeSpec | None:
    cands = (field_names,) if isinstance(field_names, str) else tuple(field_names)
    if (matched := _match_include_by_alias(cands, elem_cls, includes)) is not None:
        return matched
    primary_name = cands[0]
    matching = [
        inc
        for inc in includes
        if isinstance(elem_cls, (TableMeta, TypeTableMeta))
        and issubclass(unwrap_table_cls(inc.target), elem_cls)
    ]
    if len(matching) == 1:
        return matching[0]
    if len(matching) > 1:
        raise QueryBuildError(f"Field '{primary_name}' ambiguously matches multiple includes")
    if is_row_model_cls(elem_cls):
        dto_specs = [
            sf
            for sf in extract_row_model_field_specs(elem_cls)
            if not is_collection_of_model(sf.annotation)[0]
        ]
        if dto_specs:
            cov = [
                inc
                for inc in includes
                if all(
                    resolve_model_field_key(sf, table_col_map(unwrap_table_cls(inc.target)))
                    is not None
                    for sf in dto_specs
                )
            ]
            if len(cov) == 1:
                return cov[0]
            if len(cov) > 1:
                raise QueryBuildError(
                    f"Field '{primary_name}' ambiguously matches multiple includes"
                )
    return None


def _bind_table_col(binding: SourceBinding, cname: str, col: ColBase) -> object:
    meta = TableInfo.try_of(binding.source)
    if meta is not None and (raw_col := meta.columns.get(cname)) is not None:
        return raw_col
    node = ColNode(table=binding.alias, name=cname, pg_type=col.pg_type)
    return NamedExpr(node, name=cname, pg_type=col.pg_type)


def _build_table_node(
    binding: SourceBinding, *, optional: bool, proj_cols: list[object]
) -> NestedIntoPlan:
    meta = binding.table_cls.__pg_meta__
    cols_map = meta.columns
    scalars: list[NestedScalarSlot] = []
    pres_indices: list[int] = []
    pk_set = set(meta.pk_order)
    for cname, col in cols_map.items():
        idx = len(proj_cols)
        proj_cols.append(_bind_table_col(binding, cname, col))
        if cname in pk_set or not pres_indices:
            pres_indices.append(idx)
        scalars.append(NestedScalarSlot(field_name=cname, col_index=idx))
    if meta.optimistic_lock and "xmin" not in cols_map:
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


def _find_scalar_binding(
    fspec: RowModelField,
    owner_cls_name: str,
    primary: SourceBinding | None,
    all_bindings: Sequence[SourceBinding],
) -> tuple[SourceBinding, str]:
    for cand in fspec.candidates:
        if primary is not None and cand in table_col_map(primary.table_cls):
            return primary, cand
        hits = [b for b in all_bindings if cand in table_col_map(b.table_cls)]
        if len(hits) == 1:
            return hits[0], cand
        if len(hits) > 1:
            raise QueryBuildError(
                f"Field '{cand}' on {owner_cls_name} is ambiguous across joined tables"
            )
    root_name = primary.table_cls.__name__ if primary is not None else "source"
    raise QueryBuildError(
        f"Field '{fspec.primary_key}' on {owner_cls_name} does not exist on {root_name}"
    )


def _resolve_scalar_from_bindings(
    fspec: RowModelField,
    owner_cls_name: str,
    primary: SourceBinding | None,
    all_bindings: Sequence[SourceBinding],
    *,
    skip_outer_null_check: bool = False,
) -> tuple[SourceBinding, ColBase, str]:
    binding, col_name = _find_scalar_binding(fspec, owner_cls_name, primary, all_bindings)
    if (
        binding.nullable_via_outer
        and not skip_outer_null_check
        and not is_optional_annotation(fspec.annotation)
    ):
        raise QueryBuildError(
            f"Field '{col_name}' on {owner_cls_name} targets an outer-joined table "
            "and must be typed as optional (| None)"
        )
    return binding, TableInfo.of(binding.source).columns[col_name], col_name


def _resolve_nested_child_field(
    fspec: RowModelField,
    owner_cls_name: str,
    all_bindings: Sequence[SourceBinding],
    proj_cols: list[object],
    include_slots_out: list[tuple[IncludeSpec, NestedIncludeSlot]],
) -> NestedIntoPlan:
    inner = unwrap_optional_inner(fspec.annotation)
    assert isinstance(inner, type)
    child_opt = is_optional_annotation(fspec.annotation)
    is_tbl = isinstance(inner, (TableMeta, TypeTableMeta))
    if not is_tbl and is_pure_container_dto(inner):
        return _build_dto_plan(
            inner,
            None,
            all_bindings,
            (),
            optional=child_opt,
            proj_cols=proj_cols,
            include_slots_out=include_slots_out,
        )
    target_b = _match_binding_for_field(
        fspec.candidates, inner, all_bindings, is_table_field=is_tbl
    )
    if target_b.nullable_via_outer and not child_opt:
        raise QueryBuildError(
            f"Field '{fspec.primary_key}' on {owner_cls_name} targets an outer-joined table "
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
        if prev_inc.alias == inc.alias and (
            prev_slot.col_names != slot.col_names or prev_slot.children != slot.children
        ):
            raise QueryBuildError(
                f"Include '{inc.alias}' bound with conflicting projections "
                f"{prev_slot.col_names!r} vs {slot.col_names!r}"
            )


def _match_to_one_include(
    fspec: RowModelField,
    owner_name: str,
    includes: Sequence[IncludeSpec],
) -> tuple[IncludeSpec, type[object], bool] | None:
    if not is_nested_model_ann(fspec.annotation):
        return None
    to_one_incs = [inc for inc in includes if inc.to_one]
    if not to_one_incs:
        return None
    inner_cls = unwrap_optional_inner(fspec.annotation)
    assert isinstance(inner_cls, type)
    inc = _match_include(fspec.candidates, inner_cls, to_one_incs)
    if inc is None:
        return None
    is_opt = is_optional_annotation(fspec.annotation)
    if inc.to_one_nullable and not is_opt:
        raise QueryBuildError(
            f"Field '{fspec.py_name}' on {owner_name} follows a nullable or filtered to-one "
            f"include '{inc.alias}' and must be typed as optional ({inner_cls.__name__} | None)"
        )
    return inc, inner_cls, is_opt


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
    for fspec in extract_row_model_field_specs(model_cls):
        is_coll, elem_cls, as_tuple = is_collection_of_model(fspec.annotation)
        if is_coll and elem_cls is not None:
            inc = _match_include(fspec.candidates, elem_cls, includes)
            if inc is None:
                raise QueryBuildError(
                    f"Field '{fspec.primary_key}' on {model_cls.__name__} "
                    "does not match any .include(...)"
                )
            check_to_one_not_collection(fspec, elem_cls, inc)
            slot = _build_include_slot(fspec.py_name, elem_cls, inc, as_tuple=as_tuple)
            _check_include_proj_conflict(include_slots_out, inc, slot)
            inc_slots.append(slot)
            include_slots_out.append((inc, slot))
            field_order.append(fspec.py_name)
            continue
        if (to_one_hit := _match_to_one_include(fspec, model_cls.__name__, includes)) is not None:
            inc, inner_cls, is_opt = to_one_hit
            slot = _build_include_slot(
                fspec.py_name, inner_cls, inc, as_tuple=False, to_one=True, optional=is_opt
            )
            _check_include_proj_conflict(include_slots_out, inc, slot)
            inc_slots.append(slot)
            include_slots_out.append((inc, slot))
            field_order.append(fspec.py_name)
            continue
        if is_nested_model_ann(fspec.annotation) and not is_scalar_col_field(
            fspec, fspec.annotation, primary, all_bindings
        ):
            child_plan = _resolve_nested_child_field(
                fspec, model_cls.__name__, all_bindings, proj_cols, include_slots_out
            )
            children.append((fspec.py_name, child_plan))
            field_order.append(fspec.py_name)
            continue
        _, col, col_name = _resolve_scalar_from_bindings(
            fspec,
            model_cls.__name__,
            primary,
            all_bindings,
            skip_outer_null_check=optional,
        )
        idx = len(proj_cols)
        proj_cols.append(col)
        pres_indices.append(idx)
        post = resolve_field_post(col, fspec.annotation, label=f"{model_cls.__name__}.{col_name}")
        scalars.append(NestedScalarSlot(field_name=col_name, col_index=idx, post=post))
        field_order.append(col_name)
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


def _resolve_nested_inc_child_field(
    fspec: RowModelField,
    elem_cls: type[object],
    inc: IncludeSpec,
) -> tuple[IncludeSpec, NestedIncludeSlot] | None:
    is_coll, child_elem_cls, child_as_tuple = is_collection_of_model(fspec.annotation)
    if is_coll and child_elem_cls is not None:
        child_inc = _match_include(fspec.candidates, child_elem_cls, inc.children)
        if child_inc is None:
            raise QueryBuildError(
                f"Field '{fspec.primary_key}' on {elem_cls.__name__} "
                "does not match any nested .include(...)"
            )
        check_to_one_not_collection(fspec, child_elem_cls, child_inc)
        return child_inc, _build_include_slot(
            fspec.py_name,
            child_elem_cls,
            child_inc,
            as_tuple=child_as_tuple,
            ancestor_packed=True,
        )
    if (to_one_hit := _match_to_one_include(fspec, elem_cls.__name__, inc.children)) is not None:
        child_inc, inner_cls, is_opt = to_one_hit
        return child_inc, _build_include_slot(
            fspec.py_name,
            inner_cls,
            child_inc,
            as_tuple=False,
            ancestor_packed=True,
            to_one=True,
            optional=is_opt,
        )
    return None


def _build_dto_include_slot(
    field_name: str,
    elem_cls: type[object],
    inc: IncludeSpec,
    *,
    as_tuple: bool,
    packed: bool,
    to_one: bool = False,
    optional: bool = False,
) -> NestedIncludeSlot:
    target_tbl = unwrap_table_cls(inc.target)
    t_cols = table_col_map(target_tbl)
    scalar_names: list[str] = []
    scalar_posts: list[FieldPostSpec | None] = []
    child_slots: list[NestedIncludeSlot] = []
    used_child_aliases: set[str] = set()
    field_order: list[str] = []
    missing: list[str] = []
    for fspec in extract_row_model_field_specs(elem_cls):
        if (child_hit := _resolve_nested_inc_child_field(fspec, elem_cls, inc)) is not None:
            child_inc, c_slot = child_hit
            child_slots.append(c_slot)
            used_child_aliases.add(child_inc.alias)
            field_order.append(fspec.py_name)
            continue
        key = resolve_model_field_key(fspec, t_cols)
        if key is None:
            missing.append(fspec.primary_key)
        else:
            scalar_names.append(key)
            scalar_posts.append(
                resolve_field_post(
                    t_cols[key], fspec.annotation, label=f"{elem_cls.__name__}.{key}"
                )
            )
            field_order.append(key)
    if missing:
        raise QueryBuildError(
            f"Fields {missing} on {elem_cls.__name__} do not exist on {target_tbl.__name__}"
        )
    unused_children = [c.alias for c in inc.children if c.alias not in used_child_aliases]
    if unused_children:
        raise QueryBuildError(
            f"Nested include(s) {unused_children!r} under '{inc.alias}' "
            f"are not mapped on {elem_cls.__name__}"
        )
    col_names = tuple(scalar_names)
    row_wrapped = (
        ()
        if packed or to_one
        else tuple(
            i for i, c in enumerate(col_names) if c in t_cols and t_cols[c].pg_type.endswith("[]")
        )
    )
    return NestedIncludeSlot(
        field_name=field_name,
        alias=inc.alias,
        elem_cls=elem_cls,
        col_indices=(),
        col_names=col_names,
        as_tuple=as_tuple,
        row_wrapped_cols=row_wrapped,
        post_specs=tuple(scalar_posts),
        children=tuple(child_slots),
        field_order=tuple(field_order),
        packed_record=packed,
        to_one=to_one,
        optional=optional,
    )


def _build_include_slot(
    field_name: str,
    elem_cls: type[object],
    inc: IncludeSpec,
    *,
    as_tuple: bool,
    ancestor_packed: bool = False,
    to_one: bool = False,
    optional: bool = False,
) -> NestedIncludeSlot:
    packed = ancestor_packed or bool(inc.children)
    if not isinstance(elem_cls, (TableMeta, TypeTableMeta)):
        return _build_dto_include_slot(
            field_name,
            elem_cls,
            inc,
            as_tuple=as_tuple,
            packed=packed,
            to_one=to_one,
            optional=optional,
        )
    if inc.children:
        nested = [c.alias for c in inc.children]
        raise QueryBuildError(
            f"Nested include(s) {nested!r} under '{inc.alias}' "
            f"require a row-model DTO (not {elem_cls.__name__})"
        )
    target_tbl = unwrap_table_cls(inc.target)
    t_cols = table_col_map(target_tbl)
    names = list(t_cols.keys())
    if target_tbl.__pg_meta__.optimistic_lock and "xmin" not in names:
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
    row_wrapped = (
        ()
        if packed or to_one
        else tuple(
            i for i, c in enumerate(col_names) if c in t_cols and t_cols[c].pg_type.endswith("[]")
        )
    )
    return NestedIncludeSlot(
        field_name=field_name,
        alias=inc.alias,
        elem_cls=elem_cls,
        col_indices=(),
        col_names=col_names,
        as_tuple=as_tuple,
        row_wrapped_cols=row_wrapped,
        post_specs=posts,
        children=(),
        field_order=col_names,
        packed_record=packed,
        to_one=to_one,
        optional=optional,
    )


def _match_top_include_field(
    fspec: RowModelField,
    owner_name: str,
    includes: Sequence[IncludeSpec],
) -> tuple[IncludeSpec, NestedIncludeSlot] | None:
    is_coll, elem_cls, as_tuple = is_collection_of_model(fspec.annotation)
    if is_coll and elem_cls is not None:
        inc = _match_include(fspec.candidates, elem_cls, includes)
        if inc is None:
            raise QueryBuildError(
                f"Field '{fspec.primary_key}' on {owner_name} does not match any .include(...)"
            )
        check_to_one_not_collection(fspec, elem_cls, inc)
        return inc, _build_include_slot(fspec.py_name, elem_cls, inc, as_tuple=as_tuple)
    if (to_one_hit := _match_to_one_include(fspec, owner_name, includes)) is not None:
        inc, inner_cls, is_opt = to_one_hit
        return inc, _build_include_slot(
            fspec.py_name, inner_cls, inc, as_tuple=False, to_one=True, optional=is_opt
        )
    return None


def _check_proj_include_collisions(
    proj_map: Mapping[str, object], includes: Sequence[IncludeSpec]
) -> None:
    inc_aliases = {inc.alias for inc in includes}
    for name in proj_map:
        if name in inc_aliases:
            raise QueryBuildError(f"Name '{name}' collides between .columns(...) and .include(...)")


def _resolve_explicit_with_nested_into(
    model_cls: type[object],
    bindings: Sequence[SourceBinding],
    includes: Sequence[IncludeSpec],
    explicit_columns: tuple[object, ...],
    outer_aliases: set[str],
) -> tuple[object, tuple[object, ...], tuple[tuple[IncludeSpec, NestedIncludeSlot], ...]]:
    proj_map = index_explicit_columns(explicit_columns)
    _check_proj_include_collisions(proj_map, includes)
    proj_cols: list[object] = []
    scalars: list[NestedScalarSlot] = []
    children: list[tuple[str, NestedIntoPlan]] = []
    inc_slots: list[NestedIncludeSlot] = []
    inc_pairs: list[tuple[IncludeSpec, NestedIncludeSlot]] = []
    used_proj: set[str] = set()
    used_inc: set[str] = set()
    field_order: list[str] = []
    primary_opt = bindings[0] if bindings else None
    for fspec in extract_row_model_field_specs(model_cls):
        if resolve_model_field_key(fspec, proj_map) is None:
            if (
                inc_hit := _match_top_include_field(fspec, model_cls.__name__, includes)
            ) is not None:
                inc, slot = inc_hit
                _check_include_proj_conflict(inc_pairs, inc, slot)
                inc_slots.append(slot)
                inc_pairs.append((inc, slot))
                used_inc.add(inc.alias)
                field_order.append(fspec.py_name)
                continue
            if is_nested_model_ann(fspec.annotation) and not is_scalar_col_field(
                fspec, fspec.annotation, primary_opt, bindings
            ):
                child_plan = _resolve_nested_child_field(
                    fspec, model_cls.__name__, bindings, proj_cols, inc_pairs
                )
                children.append((fspec.py_name, child_plan))
                field_order.append(fspec.py_name)
                continue
            if fspec.has_non_none_default:
                continue
        col_idx = len(proj_cols)
        sc_slot = resolve_scalar_explicit_slot(
            model_cls, fspec, proj_map, outer_aliases, col_index_override=col_idx
        )
        proj_cols.append(proj_map[sc_slot.field_name][1])
        scalars.append(sc_slot)
        used_proj.add(sc_slot.field_name)
        field_order.append(sc_slot.field_name)
    check_unused_explicit_and_includes(model_cls, proj_map, includes, used_proj, used_inc)
    plan = NestedIntoPlan(
        model_cls=model_cls,
        is_table=False,
        optional=False,
        presence_indices=tuple(s.col_index for s in scalars),
        scalars=tuple(scalars),
        children=tuple(children),
        includes=tuple(inc_slots),
        field_order=tuple(field_order),
    )
    plan, indexed = assign_include_col_indices(plan, inc_pairs, len(proj_cols))
    return wrap_nested_into_target(plan), tuple(proj_cols), indexed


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
    field_specs = extract_row_model_field_specs(model_cls)
    primary_opt = bindings[0] if bindings else None
    has_nested_tables = any(
        is_nested_model_ann(fs.annotation)
        and not is_scalar_col_field(fs, fs.annotation, primary_opt, bindings)
        for fs in field_specs
    )
    if explicit_columns:
        proj_names = {
            name for item in explicit_columns if (name := _projected_name(item)) is not None
        }
        has_unprojected_nested = any(
            resolve_model_field_key(fs, proj_names) is None
            and is_nested_model_ann(fs.annotation)
            and not is_scalar_col_field(fs, fs.annotation, primary_opt, bindings)
            for fs in field_specs
        )
        if has_unprojected_nested and bindings:
            return _resolve_explicit_with_nested_into(
                model_cls, bindings, includes, explicit_columns, outer_aliases
            )
        if not includes:
            return (
                resolve_explicit_columns_into(model_cls, explicit_columns, outer_aliases),
                explicit_columns,
                (),
            )
        return resolve_explicit_columns_with_includes(
            model_cls,
            explicit_columns,
            includes,
            outer_aliases,
            is_coll_fn=is_collection_of_model,
            match_inc_fn=_match_include,
            build_slot_fn=_build_include_slot,
        )
    if not bindings and isinstance(root, (Cte, WriteCte, RecursiveCte, CteRef)) and not includes:
        keys = tuple(
            resolve_model_field_key(fs, root._projected_cols) or fs.primary_key
            for fs in field_specs
        )
        cte_cols = tuple(root.col(k) for k in keys)
        col_map: dict[str, ColBase | None] = {k: root._projected_col_defs.get(k) for k in keys}
        return wrap_flat_into_target(model_cls, col_map), cte_cols, ()
    has_nested = has_nested_tables or any(
        is_collection_of_model(fs.annotation)[0] for fs in field_specs
    )
    if not has_nested and not includes and len(bindings) == 1:
        root_b = bindings[0]
        resolved_pairs = resolve_required_model_fields(
            model_cls,
            field_specs,
            table_col_map(root_b.table_cls),
            target_name=root_b.table_cls.__name__,
        )
        root_cols = TableInfo.of(root_b.source).columns
        cols = tuple(root_cols[fn] for fn, _ in resolved_pairs)
        col_map = {fn: root_cols[fn] for fn, _ in resolved_pairs}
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
