from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Mapping
from typing import Any, ClassVar, cast

from pgdorm.model._types import TypeFormLike, get_type_origin


# typing-boundary: Python metaclass class-namespace mapping holds arbitrary attribute values
def extract_class_annotations(ns: Mapping[str, Any]) -> dict[str, TypeFormLike]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        # typing-boundary: annotationlib returns Any | ForwardRef (not yet PEP 747 TypeForm)
        return cast(dict[str, TypeFormLike], call_annotate_function(annotate, Format.FORWARDREF))
    raw = ns.get("__annotations__", {})
    return dict(raw) if isinstance(raw, Mapping) else {}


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
                inherited_slots: set[str] = set()
                mixin_cols: list[str] = []
                for base in bases:
                    for anc in reversed(base.__mro__):
                        if anc is object or anc.__name__ == "Table":
                            continue
                        if getattr(anc, "__pg_abstract__", False):
                            for col_name in getattr(anc, "__pg_mixin_order__", ()):
                                if col_name not in mixin_cols:
                                    mixin_cols.append(col_name)
                        else:
                            inherited_slots.update(getattr(anc, "__slots__", ()))

                anns = extract_class_annotations(namespace)
                own_cols = [
                    name
                    for name, ann in anns.items()
                    if not name.startswith("_")
                    and get_type_origin(ann) is not ClassVar
                    and not str(ann).startswith("ClassVar")
                ]
                slot_names: list[str] = []
                for name in (*mixin_cols, *own_cols):
                    slot = f"_col_{name}"
                    if slot not in inherited_slots and slot not in slot_names:
                        slot_names.append(slot)
                namespace["__slots__"] = tuple(slot_names)
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)
