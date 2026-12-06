from collections.abc import Mapping
from enum import Enum

from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    CtiSubtypeInfo,
    DiscriminatedRootInfo,
    InheritanceInfo,
    StiVariantInfo,
    TableIrSpec,
    _FieldSpec,
    fixed_variant,
)
from pgdorm.model._inheritance import build_inheritance_checks, init_cti_subclass
from pgdorm.model._ir_specs import build_table_ir_spec
from pgdorm.model._meta import iter_own_field_specs
from pgdorm.model._object_specs import TriggerSpec
from pgdorm.model._rules import InheritanceTableCls
from pgdorm.model._table_builder import find_concrete_parent
from pgdorm.model._types import (
    UNSET,
    PgValue,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    UnsetType,
    resolve_pg_type,
)


def apply_abstract_mixins(
    cls: TableRef,
    mro: tuple[type[object], ...],
    table_base: type[object],
    columns: dict[str, ColBase],
    order: list[str],
    own_anns: Mapping[str, TypeFormLike],
) -> None:
    for base in reversed(mro[1:]):
        if issubclass(base, table_base) and getattr(base, "__pg_abstract__", False):
            mixin_order: tuple[str, ...] = getattr(base, "__pg_mixin_order__", ())
            mixin_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
                base, "__pg_mixin_specs__", {}
            )
            for m_name in mixin_order:
                if m_name in columns or m_name in own_anns:
                    continue
                m_ann, m_spec = mixin_specs[m_name]
                desc: ColBase = Col.from_resolved(
                    name=m_name,
                    resolved=resolve_pg_type(m_ann, col_origin=Col),
                    owner=cls,
                    spec=m_spec,
                )
                setattr(cls, m_name, desc)
                columns[m_name] = desc
                order.append(m_name)


def register_mixin_specs(
    cls_dict: Mapping[str, object],
    mro: tuple[type[object], ...],
    table_base: type[object],
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
) -> tuple[dict[str, tuple[TypeFormLike, _FieldSpec]], tuple[str, ...]]:
    mixin_specs: dict[str, tuple[TypeFormLike, _FieldSpec]] = {}
    mixin_order: list[str] = []
    for base in reversed(mro[1:]):
        if issubclass(base, table_base) and getattr(base, "__pg_abstract__", False):
            base_order: tuple[str, ...] = getattr(base, "__pg_mixin_order__", ())
            base_specs: Mapping[str, tuple[TypeFormLike, _FieldSpec]] = getattr(
                base, "__pg_mixin_specs__", {}
            )
            for m_name in base_order:
                if m_name not in mixin_specs:
                    mixin_specs[m_name] = base_specs[m_name]
                    mixin_order.append(m_name)
    for field_name, ann, spec in iter_own_field_specs(cls_dict, own_anns, all_hints):
        mixin_specs[field_name] = (ann, spec)
        if field_name not in mixin_order:
            mixin_order.append(field_name)
    return mixin_specs, tuple(mixin_order)


def build_joined_subtype_info[T](
    cls: InheritanceTableCls,
    mro: tuple[type[object], ...],
    table_base: type[T],
    all_hints: dict[str, TypeFormLike],
    own_anns: dict[str, TypeFormLike],
    *,
    schema: str | None,
    variant: Enum | PgValue | None,
) -> tuple[CtiSubtypeInfo[type[T]], type[T], Enum | None]:
    cti_parent = find_concrete_parent(mro, table_base)
    if cti_parent is None:
        raise SchemaLintError(f"{cls.__name__}(joined=True) must subclass a concrete Table")
    pk_name, disjoint_spec, cti_variant = init_cti_subclass(
        cls,
        parent=cti_parent,  # ty: ignore[invalid-argument-type]
        all_hints=all_hints,
        own_anns=own_anns,
        schema=schema,
        variant=variant,
    )
    info = CtiSubtypeInfo(parent=cti_parent, pk_name=pk_name, disjoint=disjoint_spec)
    return info, cti_parent, cti_variant


def seed_inherited_columns(
    cls: TableRef,
    mro: tuple[type[object], ...],
    table_base: type[object],
    columns: dict[str, ColBase],
    order: list[str],
    own_anns: Mapping[str, TypeFormLike],
    sti_root: type[object] | None,
) -> None:
    if sti_root is None:
        apply_abstract_mixins(cls, mro, table_base, columns, order, own_anns)
        return
    root_order: tuple[str, ...] = getattr(sti_root, "__pg_column_order__", ())
    root_cols: Mapping[str, ColBase] = getattr(sti_root, "__pg_columns__", {})
    for col_name in root_order:
        if col_name in sti_root.__dict__:
            columns[col_name] = root_cols[col_name]
            order.append(col_name)


def format_table_repr(
    inst: object, columns: Mapping[str, ColBase], column_order: tuple[str, ...]
) -> str:
    fields = ", ".join(
        f"{n}='<redacted>'" if columns[n].secret else f"{n}={getattr(inst, columns[n].slot_name)!r}"
        for n in column_order
    )
    return f"{type(inst).__name__}({fields})"


def equal_table_instances(
    left: object,
    right: object,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
) -> bool:
    return all(
        getattr(left, columns[n].slot_name) == getattr(right, columns[n].slot_name)
        for n in column_order
    )


def find_sti_root_in_mro[T](
    cls_name: str,
    mro: tuple[type[object], ...],
    table_base: type[T],
    variant: Enum | PgValue,
) -> tuple[type[T], DiscriminatedRootInfo]:
    for base in mro[1:]:
        if (
            issubclass(base, table_base)
            and base is not table_base
            and not getattr(base, "__pg_abstract__", False)
        ):
            inh: object = getattr(base, "__pg_inheritance__", None)
            root: type[T] = inh.root if isinstance(inh, StiVariantInfo) else base
            root_inh: object = getattr(root, "__pg_inheritance__", None)
            if isinstance(root_inh, DiscriminatedRootInfo):
                return root, root_inh
    raise SchemaLintError(
        f"{cls_name}(variant={variant!r}) must inherit from a Table "
        "declaring a TypeTable-backed `pg.discriminator(...)` column"
    )


def collect_table_triggers(cls: type[object], table_base: type[object]) -> tuple[TriggerSpec, ...]:
    collected: list[TriggerSpec] = []
    for base in reversed(cls.__mro__):
        if base is table_base or base is object:
            continue
        if "__triggers__" in base.__dict__:
            collected.extend(base.__triggers__())  # ty: ignore[missing-attribute]
    for tr in collected:
        tr.validate_for_table(cls)
    return tuple(collected)


def init_table_instance[T](
    inst: object,
    cls_name: str,
    columns: Mapping[str, ColBase],
    column_order: tuple[str, ...],
    inheritance: InheritanceInfo[T],
    kwargs: dict[str, PgValue | UnsetType],
) -> None:
    unknown = [k for k in kwargs if k not in columns]
    if unknown:
        bad = ", ".join(repr(k) for k in sorted(unknown))
        raise TypeError(f"{cls_name}() got unexpected keyword argument(s): {bad}")
    fv = fixed_variant(inheritance)
    if fv is not None and fv[0] not in kwargs:
        kwargs[fv[0]] = fv[1]
    omitted_mask = 0
    for idx, name in enumerate(column_order):
        c = columns[name]
        if name in kwargs and kwargs[name] is not UNSET:
            if c.generated is not None:
                raise ValueError(f"Cannot manually assign generated column {name!r}")
            object.__setattr__(inst, c.slot_name, kwargs[name])
        elif c.default_factory is not None:
            object.__setattr__(inst, c.slot_name, c.default_factory())
        elif c.default is not UNSET:
            object.__setattr__(inst, c.slot_name, c.default)
        elif c.identity or c.default_sql is not None or c.generated is not None or c.server_managed:
            object.__setattr__(inst, c.slot_name, None)
            omitted_mask |= 1 << idx
        else:
            raise TypeError(f"{cls_name}() missing required argument: {name!r}")
    object.__setattr__(inst, "_pg_omitted_mask", omitted_mask)
    object.__setattr__(inst, "_pg_xmin", None)


def build_table_ir_spec_checked[T](
    cls: InheritanceTableCls,
    *,
    is_abstract: bool,
    is_read_only: bool,
    inheritance: InheritanceInfo[T],
) -> TableIrSpec:
    if is_abstract:
        raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
    if is_read_only:
        msg = f"Cannot emit DDL for read_only=True table {cls.__name__!r} ({cls.__pg_table__!r})"
        raise SchemaLintError(msg)
    disc_col = (
        inheritance.discriminator_col
        if isinstance(inheritance, DiscriminatedRootInfo)
        else (
            inheritance.disjoint.discriminator_col
            if isinstance(inheritance, CtiSubtypeInfo) and inheritance.disjoint
            else None
        )
    )
    return build_table_ir_spec(cls, disc_col, build_inheritance_checks(cls))


def validate_table_subclass_kwargs(
    cls_name: str, cls_module: str, resolved_schema: str | None, kwargs: Mapping[str, object]
) -> None:
    if "name" in kwargs:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; "
            "table names are derived strictly from the class name in snake_case."
        )
    if any(k in kwargs for k in ("enum", "code_fn", "codes")):
        raise SchemaLintError(
            f"{cls_name}: `enum=`, `code_fn=`, and `codes=` are only valid on "
            "pg.TypeTable subclasses."
        )
    if resolved_schema == "_pgdorm" and cls_module != "pgdorm.migrate._exec._schema":
        raise SchemaLintError(f"{cls_name}: schema '_pgdorm' is reserved for pgdorm.")
