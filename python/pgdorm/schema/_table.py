from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import (
    Any,
    ClassVar,
    Literal,
    Self,
    cast,
    dataclass_transform,
    get_origin,
    get_type_hints,
)

from pgdorm._pgdorm import render_svg_erd
from pgdorm.schema._columns import Col, col, discriminator, fk, generated, pk
from pgdorm.schema._inheritance import build_inheritance_checks, init_cti_subclass
from pgdorm.schema._pydantic import build_table_core_schema
from pgdorm.schema._rules import (
    camel_to_snake,
    resolve_constraints,
    resolve_discriminator_pg_type,
    resolve_type_table_seeds,
    validate_primary_key,
    validate_type_table_pk,
    validate_variant_member,
)
from pgdorm.schema._types import (
    _UNSET,
    ColumnIrSpec,
    DiscriminatorSpec,
    PartitionBy,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    SchemaLintError,
    TableIrSpec,
    _FieldSpec,
    resolve_pg_type,
)


def _extract_class_annotations(ns: dict[str, Any]) -> dict[str, Any]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        return call_annotate_function(annotate, Format.FORWARDREF)
    return ns.get("__annotations__", {})


def _hydrate_value(c: Col[Any], val: Any) -> Any:
    if val is not None and c.enum_type is not None and not isinstance(val, c.enum_type):
        return c.enum_type(val)
    return val


class TableMeta(type):
    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        namespace: dict[str, Any],
        **kwargs: Any,
    ) -> Any:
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

                anns = _extract_class_annotations(namespace)
                own_cols = [
                    name
                    for name, ann in anns.items()
                    if not name.startswith("_")
                    and get_origin(ann) is not ClassVar
                    and not str(ann).startswith("ClassVar")
                ]
                slot_names: list[str] = []
                for name in (*mixin_cols, *own_cols):
                    slot = f"_col_{name}"
                    if slot not in inherited_slots and slot not in slot_names:
                        slot_names.append(slot)
                namespace["__slots__"] = tuple(slot_names)
        return super().__new__(mcs, cls_name, bases, namespace, **kwargs)


@dataclass_transform(
    kw_only_default=True,
    field_specifiers=(col, pk, fk, generated, discriminator),
)
class Table(metaclass=TableMeta):
    __slots__ = ()
    __pg_schema__: ClassVar[str | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[Literal["delete_rows", "drop"] | None] = None
    __pg_abstract__: ClassVar[bool] = False
    __pg_read_only__: ClassVar[bool] = False
    __pg_is_type_table__: ClassVar[bool] = False
    __pg_type_enum__: ClassVar[type[Enum] | None] = None
    __pg_type_seeds__: ClassVar[tuple[tuple[Enum, str], ...]] = ()
    __pg_mixin_specs__: ClassVar[dict[str, tuple[Any, _FieldSpec]]] = {}
    __pg_mixin_order__: ClassVar[tuple[str, ...]] = ()
    __pg_discriminator_col__: ClassVar[str | None] = None
    __pg_discriminator_spec__: ClassVar[DiscriminatorSpec | None] = None
    __pg_sti_root__: ClassVar[type[Table] | None] = None
    __pg_variant__: ClassVar[Enum | None] = None
    __pg_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_variant_own_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_variant_required_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_cti_parent__: ClassVar[type[Table] | None] = None
    __pg_cti_pk__: ClassVar[str | None] = None
    __pg_cti_variants__: ClassVar[dict[Enum, type[Table]]] = {}
    __pg_columns__: ClassVar[dict[str, Col[Any]]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_own_columns__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __constraints__: ClassVar[Sequence[Any]] = ()

    def __init_subclass__(
        cls,
        *,
        schema: str | None = None,
        name: str | None = None,
        temp: bool = False,
        on_commit: Literal["delete_rows", "drop"] = "delete_rows",
        abstract: bool = False,
        read_only: bool = False,
        variant: Any = None,
        joined: bool = False,
        partition_by: PartitionBy | None = None,
        strict_pk: bool = True,
        enum: type[Enum] | None = None,
        code_fn: Callable[[Any], str] | None = None,
        codes: Mapping[Any, str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        cls.__pg_abstract__ = abstract
        cls.__pg_read_only__ = read_only
        cls.__pg_is_type_table__ = False
        cls.__pg_type_enum__ = None
        cls.__pg_type_seeds__ = ()
        cls.__pg_partition_by__ = partition_by
        cls.__pg_variants__ = {}
        cls.__pg_variant_own_cols__ = {}
        cls.__pg_variant_required_cols__ = {}
        cls.__pg_cti_parent__ = None
        cls.__pg_cti_pk__ = None
        cls.__pg_cti_variants__ = {}
        cls.__pg_variant__ = None
        cls.__pg_sti_root__ = None
        cls.__pg_discriminator_col__ = None
        cls.__pg_discriminator_spec__ = None
        cls.__pg_resolved_checks__ = []

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = _extract_class_annotations(dict(cls.__dict__))

        if abstract:
            cls._register_mixin(all_hints, own_anns)
            return

        is_type_table = any(b.__name__ == "TypeTable" and b is not cls for b in cls.__mro__[1:])
        if not is_type_table and (enum is not None or code_fn is not None or codes is not None):
            raise SchemaLintError(
                f"{cls.__name__}: `enum=`, `code_fn=`, and `codes=` are only valid on "
                "pg.TypeTable subclasses."
            )
        if is_type_table:
            if enum is None:
                raise SchemaLintError(
                    f"TypeTable {cls.__name__!r} must specify `enum=<IntEnum|UUID Enum>`."
                )
            cls.__pg_is_type_table__ = True
            cls.__pg_type_enum__ = enum
            cls.__pg_type_seeds__ = resolve_type_table_seeds(
                cls.__name__, enum, code_fn=code_fn, codes=codes
            )

        if joined:
            init_cti_subclass(
                cls,
                parent=cls._find_concrete_parent(),
                all_hints=all_hints,
                own_anns=own_anns,
                schema=schema,
                name=name,
                variant=variant,
            )
            return

        concrete_parent = cls._find_concrete_parent()
        if concrete_parent is not None and variant is None:
            raise SchemaLintError(
                f"{cls.__name__} subclasses concrete table {concrete_parent.__name__!r}; "
                "specify `joined=True` for Class-Table Inheritance (separate table) or "
                "`variant=<EnumMember>` for Single-Table Inheritance."
            )

        sti_root = cls._find_sti_root(variant) if variant is not None else None
        validated_variant: Enum | None = None
        if sti_root is not None:
            validated_variant = validate_variant_member(
                cls.__name__, variant, sti_root, sti_root.__pg_variants__
            )
            cls.__pg_variant__ = validated_variant
            cls.__pg_sti_root__ = sti_root
            cls.__pg_schema__ = sti_root.__pg_schema__
            cls.__pg_table__ = sti_root.__pg_table__
            cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        else:
            cls.__pg_schema__ = schema
            cls.__pg_table__ = name or camel_to_snake(cls.__name__)
            cls.__pg_temp_mode__ = on_commit if temp else None

        columns: dict[str, Col[Any]] = {}
        order: list[str] = []
        spec_id_to_name: dict[int, str] = {}

        if sti_root is not None:
            for col_name in sti_root.__pg_column_order__:
                root_col = sti_root.__pg_columns__[col_name]
                if col_name in sti_root.__dict__ and not any(
                    col_name in v.__dict__ for v in sti_root.__pg_variants__.values()
                ):
                    columns[col_name] = root_col
                    order.append(col_name)
        elif not is_type_table:
            cls._apply_abstract_mixins(columns, order, own_anns)

        own_variant_cols: list[str] = []
        own_variant_required_cols: list[str] = []
        for field_name in own_anns:
            ann = all_hints[field_name]
            if field_name.startswith("_") or get_origin(ann) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            if isinstance(raw_spec, _FieldSpec):
                spec_id_to_name[id(raw_spec)] = field_name
                spec = raw_spec
            else:
                spec = _FieldSpec(default=raw_spec)
            resolved = resolve_pg_type(ann, col_origin=Col)
            pg_ty = resolved.pg_type
            enum_ty = resolved.enum_type
            py_ty = resolved.py_type
            if spec.discriminator is not None:
                pg_ty, enum_ty = resolve_discriminator_pg_type(
                    cls.__name__, field_name, resolved, spec.discriminator
                )
                py_ty = enum_ty
                cls.__pg_discriminator_col__ = field_name
                cls.__pg_discriminator_spec__ = spec.discriminator
                cls.__pg_sti_root__ = cls
            descriptor: Col[Any] = Col(
                name=field_name,
                pg_type=pg_ty,
                nullable=resolved.nullable,
                owner=cls,
                spec=spec,
                py_type=py_ty,
                enum_type=enum_ty,
                max_length=resolved.max_length,
                numeric_precision=resolved.numeric_precision,
                numeric_scale=resolved.numeric_scale,
            )
            setattr(cls, field_name, descriptor)
            columns[field_name] = descriptor
            if field_name not in order:
                order.append(field_name)

            if sti_root is not None:
                own_variant_cols.append(field_name)
                if not resolved.nullable:
                    own_variant_required_cols.append(field_name)
                if field_name not in sti_root.__pg_columns__:
                    root_desc: Col[Any] = Col(
                        name=field_name,
                        pg_type=pg_ty,
                        nullable=True,
                        owner=sti_root,
                        spec=_FieldSpec(default=None),
                        py_type=py_ty,
                        enum_type=enum_ty,
                        max_length=resolved.max_length,
                        numeric_precision=resolved.numeric_precision,
                        numeric_scale=resolved.numeric_scale,
                    )
                    sti_root.__pg_columns__[field_name] = root_desc
                    sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)
                    sti_root.__pg_own_columns__ = sti_root.__pg_column_order__

        if is_type_table:
            # Place TypeTable's own PK first, then inherited `code` + any mixin columns.
            cls._apply_abstract_mixins(columns, order, own_anns)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)
        cls.__pg_own_columns__ = tuple(order)

        if sti_root is not None and validated_variant is not None:
            sti_root.__pg_variants__[validated_variant] = cls
            sti_root.__pg_variant_own_cols__[validated_variant] = tuple(own_variant_cols)
            sti_root.__pg_variant_required_cols__[validated_variant] = tuple(
                own_variant_required_cols
            )

        resolve_constraints(cls, columns, order, spec_id_to_name)
        if strict_pk and not read_only and sti_root is None and cls.__pg_temp_mode__ is None:
            validate_primary_key(cls, columns, order)

        if is_type_table and enum is not None:
            pk_col = columns[f"{cls.__pg_table__}_id"]
            validate_type_table_pk(cls.__name__, cls.__pg_table__, pk_col, enum)
            code_col = columns.get("code")
            if code_col is None or not code_col.unique or code_col.pg_type != "text":
                raise SchemaLintError(
                    f"TypeTable {cls.__name__!r} must keep a unique TEXT `code` column."
                )

    @classmethod
    def _apply_abstract_mixins(
        cls,
        columns: dict[str, Col[Any]],
        order: list[str],
        own_anns: dict[str, Any],
    ) -> None:
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name in columns or m_name in own_anns:
                        continue
                    m_ann, m_spec = base.__pg_mixin_specs__[m_name]
                    resolved = resolve_pg_type(m_ann, col_origin=Col)
                    desc: Col[Any] = Col(
                        name=m_name,
                        pg_type=resolved.pg_type,
                        nullable=resolved.nullable,
                        owner=cls,
                        spec=m_spec,
                        py_type=resolved.py_type,
                        enum_type=resolved.enum_type,
                        max_length=resolved.max_length,
                        numeric_precision=resolved.numeric_precision,
                        numeric_scale=resolved.numeric_scale,
                    )
                    setattr(cls, m_name, desc)
                    columns[m_name] = desc
                    order.append(m_name)

    @classmethod
    def _find_concrete_parent(cls) -> type[Table] | None:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                return base
        return None

    @classmethod
    def _register_mixin(cls, all_hints: dict[str, Any], own_anns: dict[str, Any]) -> None:
        mixin_specs: dict[str, tuple[Any, _FieldSpec]] = {}
        mixin_order: list[str] = []
        for base in reversed(cls.__mro__[1:]):
            if issubclass(base, Table) and base.__pg_abstract__:
                for m_name in base.__pg_mixin_order__:
                    if m_name not in mixin_specs:
                        mixin_specs[m_name] = base.__pg_mixin_specs__[m_name]
                        mixin_order.append(m_name)
        for field_name in own_anns:
            if field_name.startswith("_") or get_origin(all_hints[field_name]) is ClassVar:
                continue
            raw_spec = cls.__dict__.get(field_name, _UNSET)
            spec = raw_spec if isinstance(raw_spec, _FieldSpec) else _FieldSpec(default=raw_spec)
            mixin_specs[field_name] = (all_hints[field_name], spec)
            if field_name not in mixin_order:
                mixin_order.append(field_name)
        cls.__pg_mixin_specs__ = mixin_specs
        cls.__pg_mixin_order__ = tuple(mixin_order)

    @classmethod
    def _find_sti_root(cls, variant: Any) -> type[Table]:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                root = base.__pg_sti_root__ or base
                if root.__pg_discriminator_col__ is not None:
                    return root
        raise SchemaLintError(
            f"{cls.__name__}(variant={variant!r}) must inherit from a Table "
            "declaring a TypeTable-backed `pg.discriminator(...)` column"
        )

    def __init__(self, **kwargs: Any) -> None:
        cls = type(self)
        if cls.__pg_variant__ is not None:
            disc = (
                cls.__pg_sti_root__.__pg_discriminator_col__
                if cls.__pg_sti_root__ is not None
                else cls.__pg_discriminator_col__
            )
            if disc is not None and disc not in kwargs:
                kwargs[disc] = cls.__pg_variant__
        for name in self.__pg_column_order__:
            c = self.__pg_columns__[name]
            if name in kwargs:
                if c.generated is not None:
                    raise ValueError(f"Cannot manually assign generated column {name!r}")
                object.__setattr__(self, c.slot_name, kwargs[name])
            elif c.default_factory is not None:
                object.__setattr__(self, c.slot_name, c.default_factory())
            elif c.default is not _UNSET:
                object.__setattr__(self, c.slot_name, c.default)
            elif (
                c.identity
                or c.default_sql is not None
                or c.generated is not None
                or c.server_managed
            ):
                object.__setattr__(self, c.slot_name, None)
            else:
                raise TypeError(f"{cls.__name__}() missing required argument: {name!r}")

    @classmethod
    def _from_row[RowT: "Table"](cls: type[RowT], row: tuple[Any, ...]) -> RowT:
        if cls.__pg_variants__ and cls.__pg_discriminator_col__ is not None:
            row_map = {
                name: _hydrate_value(cls.__pg_columns__[name], val)
                for name, val in zip(cls.__pg_column_order__, row, strict=True)
            }
            disc_val = row_map.get(cls.__pg_discriminator_col__)
            target_cls: type[Any] = cls.__pg_variants__.get(disc_val, cls)
            inst = object.__new__(target_cls)
            for name in target_cls.__pg_column_order__:
                object.__setattr__(inst, target_cls.__pg_columns__[name].slot_name, row_map[name])
            return inst  # type: ignore[return-value]
        inst = object.__new__(cls)
        for name, val in zip(cls.__pg_column_order__, row, strict=True):
            c = cls.__pg_columns__[name]
            object.__setattr__(inst, c.slot_name, _hydrate_value(c, val))
        return inst

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        if cls.__pg_abstract__:
            raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
        if cls.__pg_read_only__:
            raise SchemaLintError(
                f"Cannot emit DDL for read_only=True table {cls.__name__!r} ({cls.__pg_table__!r})"
            )
        cols_spec = tuple(
            ColumnIrSpec(
                name=c.name,
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                unique=c.unique,
                identity=c.identity,
                is_discriminator=c.name == cls.__pg_discriminator_col__,
                default_sql=c.default_sql,
                generated=c.generated,
            )
            for name in cls.__pg_own_columns__
            for c in (cls.__pg_columns__[name],)
        )
        return TableIrSpec(
            schema=cls.__pg_schema__,
            name=cls.__pg_table__,
            columns=cols_spec,
            foreign_keys=cls.__pg_resolved_fks__,
            unique_constraints=cls.__pg_resolved_uniques__,
            indexes=cls.__pg_resolved_indexes__,
            temporal_constraints=cls.__pg_resolved_temporal__,
            checks=tuple(build_inheritance_checks(cls)),
            partition_by=cls.__pg_partition_by__,
            temp_mode=cls.__pg_temp_mode__,
        )

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        """Return a typed table alias handle (`mgr = Employee.alias('mgr')`) for self-joins."""
        if not name or not name.strip():
            raise ValueError("Table alias must be a non-empty string")
        return cast(type[Self], _TableAlias(cls, name))

    @classmethod
    def __get_pydantic_core_schema__(cls, source_type: Any, handler: Any) -> Any:
        return build_table_core_schema(cls, handler)

    def __repr__(self) -> str:
        fields = ", ".join(
            f"{name}={getattr(self, self.__pg_columns__[name].slot_name)!r}"
            for name in self.__pg_column_order__
        )
        return f"{type(self).__name__}({fields})"

    def __eq__(self, other: object) -> bool:
        if type(self) is not type(other):
            return NotImplemented
        return all(
            getattr(self, self.__pg_columns__[n].slot_name)
            == getattr(other, self.__pg_columns__[n].slot_name)
            for n in self.__pg_column_order__
        )


class _TableAlias:
    """Lightweight typed alias proxy returned by `Table.alias('name')`."""

    __slots__ = ("__pg_alias__", "__pg_alias_target__", "_aliased_cols")

    def __init__(self, target: type[Table], alias_name: str) -> None:
        self.__pg_alias__ = alias_name
        self.__pg_alias_target__ = target
        self._aliased_cols = {
            col_name: col._with_alias(alias_name) for col_name, col in target.__pg_columns__.items()
        }

    @property
    def __name__(self) -> str:
        return f"{self.__pg_alias_target__.__name__}({self.__pg_alias__})"

    @property
    def __pg_columns__(self) -> dict[str, Col[Any]]:
        return self._aliased_cols

    def __getattr__(self, item: str) -> Any:
        if item in self._aliased_cols:
            return self._aliased_cols[item]
        return getattr(self.__pg_alias_target__, item)


class TypeTable(Table, abstract=True):
    """Lookup table base class backed by a Python Enum (enforces unique `code` column)."""

    code: Col[str] = col(unique=True)


def to_svg_erd(*tables: type[Table]) -> str:
    return render_svg_erd([t._to_ir_spec() for t in tables])
