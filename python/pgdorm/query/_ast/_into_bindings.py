"""Source-binding computation and outer-join nullability analysis for `.into(...)`."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, get_args, get_origin

from pgdorm.enums import JoinKind, LateralJoinKind
from pgdorm.model import (
    AliasedExpr,
    ColBase,
    ColNode,
    ExprBase,
    ExprNode,
    FuncNode,
    LitNode,
    NamedExpr,
    QueryBuildError,
    Table,
    TableInfo,
    TableMeta,
    TypeTable,
    TypeTableMeta,
)
from pgdorm.query._ast._joins import (
    AsofJoinSpec,
    IncludeSpec,
    JoinSpec,
    KnnJoinSpec,
    LateralJoinSpec,
)
from pgdorm.query._ast._proj_infer import item_source_col
from pgdorm.query._ast._sources import (
    AnyTableLike,
    is_concrete_table,
    source_alias_name,
    unwrap_table_cls,
)
from pgdorm.query._clauses import (
    NestedIncludeSlot,
    NestedIntoPlan,
    NestedScalarSlot,
    RowModelField,
    child_expr_nodes,
    extract_row_model_field_specs,
    extract_row_model_fields,
    is_optional_annotation,
    is_row_model_cls,
    resolve_field_post,
    resolve_model_field_key,
    unwrap_optional_inner,
    unwrap_type_annotation,
    wrap_flat_into_target,
    wrap_nested_into_target,
)


def is_collection_of_model(ann: object) -> tuple[bool, type[object] | None, bool]:
    unwrapped = unwrap_type_annotation(ann)
    origin, args = get_origin(unwrapped), get_args(unwrapped)
    if origin is list and len(args) == 1:
        elem = unwrap_type_annotation(args[0])
        if isinstance(elem, type) and (
            isinstance(elem, (TableMeta, TypeTableMeta)) or is_row_model_cls(elem)
        ):
            return True, elem, False
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        elem = unwrap_type_annotation(args[0])
        if isinstance(elem, type) and (
            isinstance(elem, (TableMeta, TypeTableMeta)) or is_row_model_cls(elem)
        ):
            return True, elem, True
    return False, None, False


def is_nested_model_ann(ann: object) -> bool:
    inner = unwrap_optional_inner(ann)
    return inner is not None and (
        isinstance(inner, (TableMeta, TypeTableMeta)) or is_row_model_cls(inner)
    )


def table_col_map(tbl: type[Table | TypeTable]) -> Mapping[str, ColBase]:
    return tbl.__pg_meta__.columns


def is_scalar_col_field(
    fname: str | RowModelField,
    ann: object,
    primary: SourceBinding | None,
    all_bindings: Sequence[SourceBinding],
) -> bool:
    inner = unwrap_optional_inner(ann)
    if inner is None:
        return False
    cands = fname.candidates if isinstance(fname, RowModelField) else (fname,)
    for cand in cands:
        if primary is not None and cand in table_col_map(primary.table_cls):
            col = table_col_map(primary.table_cls)[cand]
            return isinstance(inner, TypeTableMeta) or col.is_jsonb
        hits = [b for b in all_bindings if cand in table_col_map(b.table_cls)]
        if len(hits) == 1:
            col = table_col_map(hits[0].table_cls)[cand]
            return isinstance(inner, TypeTableMeta) or col.is_jsonb
    return False


def is_pure_container_dto(cls: type[object]) -> bool:
    if not is_row_model_cls(cls):
        return False
    fields = extract_row_model_fields(cls)
    return bool(fields) and all(
        is_nested_model_ann(ann) or is_collection_of_model(ann)[0] for _, ann in fields
    )


@dataclass(frozen=True, kw_only=True, slots=True)
class SourceBinding:
    """Tracks a FROM/JOIN table binding and whether an outer join can nullify its columns."""

    alias: str
    source: AnyTableLike
    table_cls: type[Table | TypeTable]
    nullable_via_outer: bool


def _append_table_binding(
    bindings: list[SourceBinding],
    outer_aliases: set[str],
    target: AnyTableLike,
    *,
    nullable: bool,
) -> None:
    alias = source_alias_name(target)
    if nullable:
        outer_aliases.add(alias)
    bindings.append(
        SourceBinding(
            alias=alias,
            source=target,
            table_cls=unwrap_table_cls(target),
            nullable_via_outer=nullable,
        )
    )


def _join_is_outer_null(j: JoinSpec, outer_aliases: set[str]) -> bool:
    if j.kind in (JoinKind.LEFT, JoinKind.FULL):
        return True
    if j.kind is not JoinKind.INNER or not outer_aliases:
        return False
    return (j.resolved_pair is not None and j.resolved_pair.left_alias in outer_aliases) or (
        j.on_expr is not None and _expr_references_outer(j.on_expr, outer_aliases)
    )


def compute_source_bindings(
    root: object,
    joins: Sequence[JoinSpec],
    laterals: Sequence[LateralJoinSpec],
    asofs: Sequence[AsofJoinSpec],
    knns: Sequence[KnnJoinSpec],
) -> tuple[list[SourceBinding], set[str]]:
    """Compute ordered table bindings and the set of aliases made nullable by outer joins."""
    bindings: list[SourceBinding] = []
    outer_aliases: set[str] = set()
    if is_concrete_table(root):
        _append_table_binding(
            bindings,
            outer_aliases,
            root,
            nullable=False,
        )
    for j in joins:
        if j.kind in (JoinKind.RIGHT, JoinKind.FULL):
            outer_aliases.update(b.alias for b in bindings)
        is_right_null = _join_is_outer_null(j, outer_aliases)
        if is_concrete_table(j.target):
            _append_table_binding(
                bindings,
                outer_aliases,
                j.target,
                nullable=is_right_null,
            )
        elif is_right_null:
            outer_aliases.add(source_alias_name(j.target))
    for lat in laterals:
        if lat.kind is LateralJoinKind.LEFT:
            outer_aliases.add(lat.source.alias_name)
    for af in asofs:
        _append_table_binding(
            bindings, outer_aliases, af.target, nullable=af.kind is LateralJoinKind.LEFT
        )
    for kn in knns:
        _append_table_binding(
            bindings, outer_aliases, kn.target, nullable=kn.kind is LateralJoinKind.LEFT
        )
    updated = [
        SourceBinding(
            alias=b.alias,
            source=b.source,
            table_cls=b.table_cls,
            nullable_via_outer=b.nullable_via_outer or (b.alias in outer_aliases),
        )
        for b in bindings
    ]
    return updated, outer_aliases


def _col_owner_alias(col: ColBase) -> str | None:
    if col.table_alias is not None:
        return col.table_alias
    meta = TableInfo.try_of(col.owner)
    return meta.table if meta is not None else None


def _expr_is_guaranteed_non_null(expr: object, outer_aliases: set[str]) -> bool:
    if isinstance(expr, AliasedExpr):
        return _node_guaranteed_non_null(expr.node, outer_aliases)
    if isinstance(expr, ColBase):
        return _col_owner_alias(expr) not in outer_aliases and not expr.nullable
    if isinstance(expr, ExprBase) and isinstance(expr.node, FuncNode):
        fn = expr.node.name.lower()
        if fn == "count":
            return True
        if fn == "coalesce":
            return any(_node_guaranteed_non_null(arg, outer_aliases) for arg in expr.node.args)
    return False


def _node_guaranteed_non_null(node: ExprNode, outer_aliases: set[str]) -> bool:
    if isinstance(node, LitNode):
        return not node.is_null_lit and node.value is not None
    if isinstance(node, ColNode):
        return node.table is not None and node.table not in outer_aliases
    if isinstance(node, FuncNode):
        fn = node.name.lower()
        if fn == "count":
            return True
        if fn == "coalesce":
            return any(_node_guaranteed_non_null(arg, outer_aliases) for arg in node.args)
    return False


def _expr_references_outer(expr: object, outer_aliases: set[str]) -> bool:
    if not outer_aliases:
        return False
    if isinstance(expr, AliasedExpr):
        return _node_references_outer(expr.node, outer_aliases)
    if isinstance(expr, ColBase):
        return _col_owner_alias(expr) in outer_aliases
    if isinstance(expr, ExprBase):
        return _node_references_outer(expr.node, outer_aliases)
    return False


def _node_references_outer(node: ExprNode, outer_aliases: set[str]) -> bool:
    if isinstance(node, ColNode):
        return node.table in outer_aliases
    return any(_node_references_outer(child, outer_aliases) for child in child_expr_nodes(node))


def _projected_name(item: object) -> str | None:
    if isinstance(item, (ColBase, AliasedExpr, NamedExpr)):
        return item.name
    return None


def resolve_explicit_columns_into(
    model_cls: type[object],
    columns: Sequence[object],
    outer_aliases: set[str],
) -> object:
    """Validate and build a flat `.into(model_cls)` target against explicit `.columns(...)`."""
    field_specs = extract_row_model_field_specs(model_cls)
    by_name: dict[str, object] = {}
    for item in columns:
        if (name := _projected_name(item)) is not None:
            if name in by_name:
                raise ValueError(f"Duplicate column name {name!r} in .columns(...).into(...)")
            by_name[name] = item
    col_map: dict[str, ColBase | None] = {}
    for fspec in field_specs:
        key = resolve_model_field_key(fspec, by_name)
        if key is None:
            if fspec.has_default:
                continue
            raise QueryBuildError(
                f"Field '{fspec.primary_key}' on {model_cls.__name__} "
                "does not match any projected column"
            )
        proj = by_name[key]
        if (
            outer_aliases
            and not is_optional_annotation(fspec.annotation)
            and _expr_references_outer(proj, outer_aliases)
            and not _expr_is_guaranteed_non_null(proj, outer_aliases)
        ):
            raise QueryBuildError(
                f"Field '{key}' on {model_cls.__name__} targets an outer-joined table "
                "and must be typed as optional (| None)"
            )
        col_map[key] = item_source_col(proj)
    return wrap_flat_into_target(model_cls, col_map)


def index_explicit_columns(columns: Sequence[object]) -> dict[str, tuple[int, object]]:
    by_name: dict[str, tuple[int, object]] = {}
    for idx, item in enumerate(columns):
        name = _projected_name(item)
        if not name:
            raise QueryBuildError(
                "Expression in .columns(...) with .into(...) requires .alias(...)"
            )
        if name in by_name:
            raise QueryBuildError(f"Duplicate projected column name '{name}' in .columns(...)")
        by_name[name] = (idx, item)
    return by_name


_index_explicit_columns = index_explicit_columns


def resolve_scalar_explicit_slot(
    model_cls: type[object],
    fspec: RowModelField,
    proj_map: dict[str, tuple[int, object]],
    outer_aliases: set[str],
    *,
    col_index_override: int | None = None,
) -> NestedScalarSlot:
    key = resolve_model_field_key(fspec, proj_map)
    if key is None:
        raise QueryBuildError(
            f"Field '{fspec.primary_key}' on {model_cls.__name__} "
            "does not match any projected column"
        )
    idx, item = proj_map[key]
    if (
        outer_aliases
        and not is_optional_annotation(fspec.annotation)
        and _expr_references_outer(item, outer_aliases)
        and not _expr_is_guaranteed_non_null(item, outer_aliases)
    ):
        raise QueryBuildError(
            f"Field '{key}' on {model_cls.__name__} targets an outer-joined table "
            "and must be typed as optional (| None)"
        )
    col = item_source_col(item)
    post = resolve_field_post(col, fspec.annotation, label=f"{model_cls.__name__}.{key}")
    return NestedScalarSlot(
        field_name=key,
        col_index=idx if col_index_override is None else col_index_override,
        post=post,
    )


_resolve_scalar_explicit_slot = resolve_scalar_explicit_slot


def check_unused_explicit_and_includes(
    model_cls: type[object],
    proj_map: dict[str, tuple[int, object]],
    includes: Sequence[IncludeSpec],
    used_proj: set[str],
    used_inc: set[str],
) -> None:
    unused_proj = [n for n in proj_map if n not in used_proj]
    if unused_proj:
        raise QueryBuildError(
            f"Projected column(s) {unused_proj!r} are not mapped on {model_cls.__name__}"
        )
    unused_inc = [inc.alias for inc in includes if inc.alias not in used_inc]
    if unused_inc:
        raise QueryBuildError(
            f"Select.include(...) alias(es) {unused_inc!r} are not mapped on {model_cls.__name__}"
        )


_check_unused_explicit_and_includes = check_unused_explicit_and_includes


class _BuildIncludeSlotFn(Protocol):
    def __call__(
        self,
        py_name: str,
        elem_cls: type[object],
        inc: IncludeSpec,
        /,
        *,
        as_tuple: bool,
        to_one: bool = False,
        optional: bool = False,
    ) -> NestedIncludeSlot: ...


def check_to_one_not_collection(
    fspec: RowModelField, elem_cls: type[object], inc: IncludeSpec
) -> None:
    if not inc.to_one:
        return
    expected = f"{elem_cls.__name__} | None" if inc.to_one_nullable else elem_cls.__name__
    raise QueryBuildError(
        f"Include '{inc.alias}' follows a foreign key to its parent (at most one row); "
        f"declare field '{fspec.py_name}' as '{expected}' instead of a list/tuple"
    )


def resolve_explicit_columns_with_includes(
    model_cls: type[object],
    columns: Sequence[object],
    includes: Sequence[IncludeSpec],
    outer_aliases: set[str],
    *,
    is_coll_fn: Callable[[object], tuple[bool, type[object] | None, bool]],
    match_inc_fn: Callable[
        [tuple[str, ...], type[object], Sequence[IncludeSpec]], IncludeSpec | None
    ],
    build_slot_fn: _BuildIncludeSlotFn,
    match_to_one_fn: Callable[
        [RowModelField, str, Sequence[IncludeSpec]],
        tuple[IncludeSpec, type[object], bool] | None,
    ],
) -> tuple[object, tuple[object, ...], tuple[tuple[IncludeSpec, NestedIncludeSlot], ...]]:
    """Validate 1-to-1 parity between `.columns(...)` + `.include(...)` and `model_cls`."""
    proj_map = _index_explicit_columns(columns)
    inc_aliases = {inc.alias for inc in includes}
    for name in proj_map:
        if name in inc_aliases:
            raise QueryBuildError(f"Name '{name}' collides between .columns(...) and .include(...)")
    scalars: list[NestedScalarSlot] = []
    inc_slots: list[NestedIncludeSlot] = []
    inc_pairs: list[tuple[IncludeSpec, NestedIncludeSlot]] = []
    used_proj: set[str] = set()
    used_inc: set[str] = set()
    field_order: list[str] = []
    for fspec in extract_row_model_field_specs(model_cls):
        is_coll, elem_cls, as_tuple = is_coll_fn(fspec.annotation)
        if is_coll and elem_cls is not None:
            inc = match_inc_fn(fspec.candidates, elem_cls, includes)
            if inc is None:
                raise QueryBuildError(
                    f"Field '{fspec.primary_key}' on {model_cls.__name__} "
                    "does not match any .include(...)"
                )
            check_to_one_not_collection(fspec, elem_cls, inc)
            slot = build_slot_fn(fspec.py_name, elem_cls, inc, as_tuple=as_tuple)
            inc_slots.append(slot)
            inc_pairs.append((inc, slot))
            used_inc.add(inc.alias)
            field_order.append(fspec.py_name)
        elif (to_one_hit := match_to_one_fn(fspec, model_cls.__name__, includes)) is not None:
            inc, inner_cls, is_opt = to_one_hit
            slot = build_slot_fn(
                fspec.py_name, inner_cls, inc, as_tuple=False, to_one=True, optional=is_opt
            )
            inc_slots.append(slot)
            inc_pairs.append((inc, slot))
            used_inc.add(inc.alias)
            field_order.append(fspec.py_name)
        else:
            sc_slot = _resolve_scalar_explicit_slot(model_cls, fspec, proj_map, outer_aliases)
            scalars.append(sc_slot)
            used_proj.add(sc_slot.field_name)
            field_order.append(sc_slot.field_name)
    _check_unused_explicit_and_includes(model_cls, proj_map, includes, used_proj, used_inc)
    plan = NestedIntoPlan(
        model_cls=model_cls,
        is_table=False,
        optional=False,
        presence_indices=tuple(s.col_index for s in scalars),
        scalars=tuple(scalars),
        children=(),
        includes=tuple(inc_slots),
        field_order=tuple(field_order),
    )
    plan, indexed = assign_include_col_indices(plan, inc_pairs, len(columns))
    return wrap_nested_into_target(plan), tuple(columns), indexed


def assign_include_col_indices(
    plan: NestedIntoPlan,
    inc_pairs: list[tuple[IncludeSpec, NestedIncludeSlot]],
    base_col_count: int,
) -> tuple[NestedIntoPlan, tuple[tuple[IncludeSpec, NestedIncludeSlot], ...]]:
    """Assign final result-column indices to every `NestedIncludeSlot` after base projections."""
    if not inc_pairs:
        return plan, ()
    cursor = base_col_count
    updated_pairs: list[tuple[IncludeSpec, NestedIncludeSlot]] = []
    by_field: dict[str, NestedIncludeSlot] = {}
    for inc, slot in inc_pairs:
        width = 1 if slot.packed_record else len(slot.col_names)
        new_slot = NestedIncludeSlot(
            field_name=slot.field_name,
            alias=slot.alias,
            elem_cls=slot.elem_cls,
            col_indices=tuple(range(cursor, cursor + width)),
            col_names=slot.col_names,
            as_tuple=slot.as_tuple,
            row_wrapped_cols=slot.row_wrapped_cols,
            post_specs=slot.post_specs,
            children=slot.children,
            field_order=slot.field_order,
            packed_record=slot.packed_record,
            to_one=slot.to_one,
            optional=slot.optional,
        )
        cursor += width
        updated_pairs.append((inc, new_slot))
        by_field[slot.field_name] = new_slot
    new_plan = NestedIntoPlan(
        model_cls=plan.model_cls,
        is_table=plan.is_table,
        optional=plan.optional,
        presence_indices=plan.presence_indices,
        scalars=plan.scalars,
        children=plan.children,
        includes=tuple(by_field.get(s.field_name, s) for s in plan.includes),
        field_order=plan.field_order,
    )
    return new_plan, tuple(updated_pairs)
