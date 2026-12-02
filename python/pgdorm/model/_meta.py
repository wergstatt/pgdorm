from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Iterator, Mapping
from typing import Annotated, Any, ClassVar, cast, get_args

from pgdorm.model._columns import Col
from pgdorm.model._constraints import _FieldSpec
from pgdorm.model._types import UNSET, TypeFormLike, get_type_origin


def extract_class_annotations(ns: Mapping[str, object]) -> dict[str, TypeFormLike]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        # typing-boundary: annotationlib returns Any | ForwardRef (not yet PEP 747 TypeForm)
        return cast(dict[str, TypeFormLike], call_annotate_function(annotate, Format.FORWARDREF))
    raw = ns.get("__annotations__", {})
    return dict(raw) if isinstance(raw, Mapping) else {}


def _peel_annotated(ann: TypeFormLike) -> object:
    cur: object = ann
    while get_type_origin(cur) is Annotated:
        cur = get_args(cur)[0]
    return cur


def is_column_annotation(name: str, ann: TypeFormLike) -> bool:
    if name.startswith("__"):
        return False
    if name.startswith("_"):
        return get_type_origin(_peel_annotated(ann)) is Col
    return get_type_origin(ann) is not ClassVar


def iter_own_field_specs(
    # typing-boundary: Python class __dict__ mapping holds arbitrary attribute values
    cls_dict: Mapping[str, Any],
    own_anns: Mapping[str, TypeFormLike],
    all_hints: Mapping[str, TypeFormLike],
    spec_id_to_name: dict[int, str] | None = None,
) -> Iterator[tuple[str, TypeFormLike, _FieldSpec]]:
    """Yield `(field_name, resolved_hint, _FieldSpec)` for every non-ClassVar column on a class."""
    for field_name in own_anns:
        ann = all_hints[field_name]
        if not is_column_annotation(field_name, ann):
            continue
        raw_spec = cls_dict.get(field_name, UNSET)
        if isinstance(raw_spec, _FieldSpec):
            if spec_id_to_name is not None:
                spec_id_to_name[id(raw_spec)] = field_name
            spec = raw_spec
        else:
            spec = _FieldSpec(default=raw_spec)
        yield field_name, ann, spec


def _collect_inherited_slots_and_mixins(bases: tuple[type, ...]) -> tuple[set[str], list[str]]:
    inherited_slots: set[str] = set()
    mixin_cols: list[str] = []
    ancestors = (
        anc
        for base in bases
        for anc in reversed(base.__mro__)
        if anc is not object and anc.__name__ != "Table"
    )
    for anc in ancestors:
        if getattr(anc, "__pg_abstract__", False):
            mixin_cols.extend(
                c for c in getattr(anc, "__pg_mixin_order__", ()) if c not in mixin_cols
            )
        else:
            inherited_slots.update(getattr(anc, "__slots__", ()))
    return inherited_slots, mixin_cols


def _compute_table_slots(
    bases: tuple[type, ...], namespace: Mapping[str, object]
) -> tuple[str, ...]:
    inherited_slots, mixin_cols = _collect_inherited_slots_and_mixins(bases)
    anns = extract_class_annotations(namespace)
    own_cols = [name for name, ann in anns.items() if is_column_annotation(name, ann)]
    slot_names: list[str] = []
    for name in (*mixin_cols, *own_cols):
        slot = f"_col_{name}"
        if slot not in inherited_slots and slot not in slot_names:
            slot_names.append(slot)
    return tuple(slot_names)


class TableMeta(type):
    # typing-boundary: Python metaclass __new__ accepts arbitrary class namespace dicts & kwargs
    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],  # typing-boundary: metaclass __new__ class namespace dict
        **kwargs: Any,  # typing-boundary: metaclass __new__ keyword arguments
    ) -> TableMeta:
        if bases and "__slots__" not in namespace:
            if kwargs.get("abstract", False):
                # Abstract mixins stay slot-free so multiple mixins never cause layout conflicts.
                namespace["__slots__"] = ()
            else:
                namespace["__slots__"] = _compute_table_slots(bases, namespace)
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)
