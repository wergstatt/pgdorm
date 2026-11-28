from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Mapping
from typing import Any, ClassVar, Protocol, cast

from pgdorm.model._columns import ColBase
from pgdorm.model._types import TypeFormLike, get_type_origin


class _AliasTargetCls(Protocol):
    @property
    def __name__(self) -> str: ...
    @property
    def __pg_columns__(self) -> Mapping[str, ColBase]: ...


# typing-boundary: Python metaclass class-namespace mapping holds arbitrary attribute values
def extract_class_annotations(ns: Mapping[str, Any]) -> dict[str, TypeFormLike]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        return cast(dict[str, TypeFormLike], call_annotate_function(annotate, Format.FORWARDREF))
    raw = ns.get("__annotations__", {})
    return dict(raw) if isinstance(raw, Mapping) else {}


class TableMeta(type):
    # typing-boundary: Python metaclass __new__ accepts arbitrary class namespace dicts & kwargs
    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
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


class TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: _AliasTargetCls, alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        self._aliased_cols: dict[str, ColBase] = {
            col_name: col._with_alias(alias_name) for col_name, col in target.__pg_columns__.items()
        }

    @property
    def __name__(self) -> str:
        return f"{self.__pg_alias_target__.__name__}({self.__pg_alias__})"

    @property
    def __pg_columns__(self) -> dict[str, ColBase]:
        return self._aliased_cols

    def __getattr__(self, item: str) -> Any:  # typing-boundary: dynamic proxy to aliased Table cls
        if item in self._aliased_cols:
            return self._aliased_cols[item]
        return getattr(self.__pg_alias_target__, item)
