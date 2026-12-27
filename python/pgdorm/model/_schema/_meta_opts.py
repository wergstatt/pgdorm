"""Class-keyword option parsing, PEP 649 annotation extraction, and slot-namespace helpers."""

import annotationlib
from collections.abc import Mapping
from dataclasses import dataclass

from pgdorm.enums import OnCommit
from pgdorm.model._expr import SchemaLintError, _FieldSpec, validate_comment
from pgdorm.model._fields import ColBase

_TABLE_KNOWN_KWARGS = frozenset(
    {
        "schema",
        "abstract",
        "temp",
        "unlogged",
        "read_only",
        "optimistic_lock",
        "variant",
        "rls",
        "force_rls",
        "comment",
    }
)


@dataclass(frozen=True, kw_only=True, slots=True)
class TableMetaOpts:
    """Parsed class-keyword options for `class MyTable(pg.Table, ...):`."""

    schema: str | None = None
    abstract: bool = False
    temp: OnCommit | None = None
    unlogged: bool = False
    read_only: bool = False
    optimistic_lock: bool = False
    variant: object = None
    rls: bool | None = None
    force_rls: bool | None = None
    comment: str | None = None


@dataclass(frozen=True, kw_only=True, slots=True)
class InheritedTableMeta:
    """Inherited column, schema, and RLS metadata collected from `Table` base classes."""

    cols: dict[str, ColBase]
    order: list[str]
    specs: dict[str, _FieldSpec]
    schema: str | None
    rls: bool
    force_rls: bool
    concrete_parent: type[object] | None


def parse_table_meta_opts(cls_name: str, raw_kwargs: dict[str, object]) -> TableMetaOpts:
    extra = {k: v for k, v in raw_kwargs.items() if k not in _TABLE_KNOWN_KWARGS}
    if "name" in extra:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; rename the Python class."
        )
    if "enum" in extra:
        raise SchemaLintError(f"{cls_name}: `enum=` is only valid on pg.TypeTable.")
    if extra:
        raise TypeError(f"{cls_name}: unexpected Table keyword argument(s): {sorted(extra)}")
    temp = raw_kwargs.get("temp")
    if temp is not None and not isinstance(temp, OnCommit):
        raise TypeError(f"{cls_name}: temp must be a OnCommit enum member, got {temp!r}")
    unlogged = bool(raw_kwargs.get("unlogged", False))
    if unlogged and temp is not None:
        raise SchemaLintError(
            f"{cls_name}: unlogged=True cannot be combined with temp=OnCommit (temporary tables)."
        )
    rls = raw_kwargs.get("rls")
    force_rls = raw_kwargs.get("force_rls")
    if rls is not None and not isinstance(rls, bool):
        raise TypeError(f"{cls_name}: `rls=` must be a bool, got {rls!r}")
    if force_rls is not None and not isinstance(force_rls, bool):
        raise TypeError(f"{cls_name}: `force_rls=` must be a bool, got {force_rls!r}")
    raw_schema = raw_kwargs.get("schema")
    raw_comment = raw_kwargs.get("comment")
    return TableMetaOpts(
        schema=raw_schema if isinstance(raw_schema, str) else None,
        abstract=bool(raw_kwargs.get("abstract", False)),
        temp=temp,
        unlogged=unlogged,
        read_only=bool(raw_kwargs.get("read_only", False)),
        optimistic_lock=bool(raw_kwargs.get("optimistic_lock", False)),
        variant=raw_kwargs.get("variant"),
        rls=rls,
        force_rls=force_rls,
        comment=validate_comment(raw_comment),  # ty: ignore[invalid-argument-type]
    )


def extract_own_annotations(namespace: Mapping[str, object]) -> dict[str, object]:
    anns = namespace.get("__annotations__")
    if isinstance(anns, Mapping):
        return dict(anns)
    annotate = namespace.get("__annotate_func__")
    if callable(annotate):
        res = annotationlib.call_annotate_function(  # ty: ignore[no-matching-overload]
            annotate, annotationlib.Format.VALUE
        )
        return dict(res) if isinstance(res, Mapping) else {}
    return {}


def extract_inherited_meta(bases: tuple[type, ...]) -> InheritedTableMeta:
    cols: dict[str, ColBase] = {}
    order: list[str] = []
    specs: dict[str, _FieldSpec] = {}
    schema: str | None = None
    inh_rls = False
    inh_force = False
    concrete_parent: type[object] | None = None

    for base in reversed(bases):
        if not getattr(base, "__pg_is_table__", False) or base.__name__ == "Table":
            continue
        if not getattr(base, "__pg_abstract__", False):
            concrete_parent = base
        base_cols: dict[str, ColBase] = getattr(base, "__pg_columns__", {})
        for cname in getattr(base, "__pg_column_order__", ()):
            cols[cname] = base_cols[cname]
            if cname not in order:
                order.append(cname)
        specs.update(getattr(base, "__pg_field_specs__", {}))
        base_schema = getattr(base, "__pg_schema__", None)
        if base_schema is not None:
            schema = base_schema
        if getattr(base, "__pg_rls_enabled__", False):
            inh_rls = True
            inh_force = bool(getattr(base, "__pg_rls_forced__", True))
    return InheritedTableMeta(
        cols=cols,
        order=order,
        specs=specs,
        schema=schema,
        rls=inh_rls,
        force_rls=inh_force,
        concrete_parent=concrete_parent,
    )


def build_slot_namespace(
    namespace: dict[str, object],
    bases: tuple[type, ...],
    inh_cols: dict[str, ColBase],
) -> tuple[dict[str, object], dict[str, _FieldSpec], dict[str, object]]:
    own_specs: dict[str, _FieldSpec] = {}
    clean_ns = dict(namespace)
    for k, v in list(clean_ns.items()):
        if isinstance(v, _FieldSpec):
            own_specs[k] = v
            clean_ns.pop(k)
    own_anns = extract_own_annotations(namespace)
    slot_names = [f"_col_{k}" for k in own_anns if not k.startswith("_") and k not in inh_cols]
    if not any(getattr(b, "__pg_has_base_slots__", False) for b in bases):
        slot_names.extend(["_pg_supplied_mask", "_pg_omitted_mask", "_pg_xmin"])
        clean_ns.update(__pg_has_base_slots__=True)
    clean_ns.update(__slots__=tuple(slot_names))
    return clean_ns, own_specs, own_anns


__all__ = [
    "InheritedTableMeta",
    "TableMetaOpts",
    "build_slot_namespace",
    "extract_inherited_meta",
    "extract_own_annotations",
    "parse_table_meta_opts",
]
