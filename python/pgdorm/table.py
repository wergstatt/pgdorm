import re
from annotationlib import Format, call_annotate_function, get_annotate_from_class_namespace
from collections.abc import Sequence
from typing import Any, ClassVar, Literal, dataclass_transform, get_origin, get_type_hints

from pgdorm._pgdorm import render_svg_erd
from pgdorm.columns import Col, col, discriminator, fk, generated, pk
from pgdorm.types import (
    _UNSET,
    Check,
    ForeignKey,
    PartitionBy,
    PrimaryKey,
    Range,
    SetNull,
    TemporalPrimaryKey,
    TemporalUnique,
    Unique,
    _FieldSpec,
    resolve_pg_type,
)

__all__ = ["Col", "Range", "SchemaLintError", "Table", "TableMeta", "to_svg_erd"]


class SchemaLintError(ValueError):
    """Raised when a Table definition violates pgdorm schema hygiene rules."""


def _camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def _extract_class_annotations(ns: dict[str, Any]) -> dict[str, Any]:
    annotate = get_annotate_from_class_namespace(ns)
    if annotate is not None:
        return call_annotate_function(annotate, Format.FORWARDREF)
    return ns.get("__annotations__", {})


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
    __pg_mixin_specs__: ClassVar[dict[str, tuple[Any, _FieldSpec]]] = {}
    __pg_mixin_order__: ClassVar[tuple[str, ...]] = ()
    __pg_discriminator_col__: ClassVar[str | None] = None
    __pg_sti_root__: ClassVar[type[Table] | None] = None
    __pg_variant__: ClassVar[str | None] = None
    __pg_variants__: ClassVar[dict[str, type[Table]]] = {}
    __pg_columns__: ClassVar[dict[str, Col[Any]]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[dict[str, Any], ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[dict[str, Any], ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[dict[str, Any], ...]] = ()
    __pg_resolved_checks__: ClassVar[list[dict[str, Any]]] = []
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
        variant: str | None = None,
        partition_by: PartitionBy | None = None,
        strict_pk: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        cls.__pg_abstract__ = abstract
        cls.__pg_partition_by__ = partition_by
        cls.__pg_variants__ = {}
        cls.__pg_variant__ = variant
        cls.__pg_sti_root__ = None
        cls.__pg_discriminator_col__ = None
        cls.__pg_resolved_checks__ = []

        all_hints = get_type_hints(cls, include_extras=True)
        own_anns = _extract_class_annotations(dict(cls.__dict__))

        if abstract:
            cls._register_mixin(all_hints, own_anns)
            return

        sti_root = cls._find_sti_root(variant) if variant is not None else None
        if sti_root is not None:
            cls.__pg_sti_root__ = sti_root
            cls.__pg_schema__ = sti_root.__pg_schema__
            cls.__pg_table__ = sti_root.__pg_table__
            cls.__pg_temp_mode__ = sti_root.__pg_temp_mode__
        else:
            cls.__pg_schema__ = schema
            cls.__pg_table__ = name or _camel_to_snake(cls.__name__)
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
        else:
            for base in reversed(cls.__mro__[1:]):
                if issubclass(base, Table) and base.__pg_abstract__:
                    for m_name in base.__pg_mixin_order__:
                        if m_name in columns or m_name in own_anns:
                            continue
                        m_ann, m_spec = base.__pg_mixin_specs__[m_name]
                        pg_ty, nullable = resolve_pg_type(m_ann, col_origin=Col)
                        desc: Col[Any] = Col(
                            name=m_name,
                            pg_type=pg_ty,
                            nullable=nullable,
                            owner=cls,
                            spec=m_spec,
                        )
                        setattr(cls, m_name, desc)
                        columns[m_name] = desc
                        order.append(m_name)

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
            pg_ty, nullable = resolve_pg_type(ann, col_origin=Col)
            if spec.is_discriminator:
                cls.__pg_discriminator_col__ = field_name
                cls.__pg_sti_root__ = cls
            descriptor: Col[Any] = Col(
                name=field_name, pg_type=pg_ty, nullable=nullable, owner=cls, spec=spec
            )
            setattr(cls, field_name, descriptor)
            columns[field_name] = descriptor
            if field_name not in order:
                order.append(field_name)

            if sti_root is not None:
                if not nullable:
                    own_variant_required_cols.append(field_name)
                if field_name not in sti_root.__pg_columns__:
                    root_desc: Col[Any] = Col(
                        name=field_name,
                        pg_type=pg_ty,
                        nullable=True,
                        owner=sti_root,
                        spec=_FieldSpec(default=None),
                    )
                    sti_root.__pg_columns__[field_name] = root_desc
                    sti_root.__pg_column_order__ = (*sti_root.__pg_column_order__, field_name)

        cls.__pg_columns__ = columns
        cls.__pg_column_order__ = tuple(order)

        if sti_root is not None and variant is not None:
            sti_root.__pg_variants__[variant] = cls
            disc_col = sti_root.__pg_discriminator_col__
            assert disc_col is not None
            if own_variant_required_cols:
                checks_sql = " AND ".join(f'"{c}" IS NOT NULL' for c in own_variant_required_cols)
                escaped_v = variant.replace("'", "''")
                sti_root.__pg_resolved_checks__.append(
                    {
                        "name": f"chk_{sti_root.__pg_table__}_{variant}",
                        "expr_sql": f"\"{disc_col}\" <> '{escaped_v}' OR ({checks_sql})",
                    }
                )

        cls._resolve_constraints(columns, order, spec_id_to_name)
        if strict_pk and sti_root is None and cls.__pg_temp_mode__ is None:
            cls._validate_primary_key(columns, order)

    @classmethod
    def _validate_primary_key(cls, columns: dict[str, Col[Any]], order: list[str]) -> None:
        if any(tc["is_primary_key"] for tc in cls.__pg_resolved_temporal__):
            return
        expected_pk = f"{cls.__pg_table__}_id"
        pk_cols = [n for n in order if columns[n].primary_key]
        if cls.__pg_partition_by__ is not None:
            part_cols = cls.__pg_partition_by__.columns
            required = {expected_pk, *part_cols}
            if set(pk_cols) != required:
                needed = ", ".join((expected_pk, *(c for c in part_cols if c != expected_pk)))
                raise SchemaLintError(
                    f"Partitioned table {cls.__name__!r} ({cls.__pg_table__!r}) must declare "
                    f"primary key ({needed}) to satisfy both own-PK hygiene and PostgreSQL "
                    f"partitioning, got {tuple(pk_cols)!r} (or pass strict_pk=False)."
                )
            return
        if not pk_cols:
            raise SchemaLintError(
                f"Table {cls.__name__!r} ({cls.__pg_table__!r}) must declare primary key column "
                f"{expected_pk!r} (or pass strict_pk=False)."
            )
        if len(pk_cols) > 1:
            raise SchemaLintError(
                f"Table {cls.__name__!r} ({cls.__pg_table__!r}) declares composite PK "
                f"{tuple(pk_cols)!r}; give every table its own {expected_pk!r} PK and use "
                f"pg.Unique(...) for composite uniqueness (or pass strict_pk=False)."
            )
        if pk_cols[0] != expected_pk:
            raise SchemaLintError(
                f"Table {cls.__name__!r} ({cls.__pg_table__!r}) primary key must be named "
                f"{expected_pk!r}, got {pk_cols[0]!r} (or pass strict_pk=False)."
            )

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
    def _find_sti_root(cls, variant: str) -> type[Table]:
        for base in cls.__mro__[1:]:
            if issubclass(base, Table) and base is not Table and not base.__pg_abstract__:
                root = base.__pg_sti_root__ or base
                if root.__pg_discriminator_col__ is not None:
                    return root
        raise TypeError(
            f"{cls.__name__}(variant={variant!r}) must inherit from a Table "
            "declaring a `pg.discriminator()` column"
        )

    @classmethod
    def _resolve_constraints(
        cls,
        columns: dict[str, Col[Any]],
        order: list[str],
        spec_id_to_name: dict[int, str],
    ) -> None:
        def _resolve_ref(ref: Any) -> str:
            if isinstance(ref, str):
                return ref
            if isinstance(ref, Col):
                return ref.name
            if id(ref) in spec_id_to_name:
                return spec_id_to_name[id(ref)]
            raise TypeError(f"Unrecognized column reference in constraint: {ref!r}")

        resolved_fks: list[dict[str, Any]] = []
        for col_name in order:
            c = columns[col_name]
            if c.fk is not None:
                resolved_fks.append(
                    {
                        "name": None,
                        "columns": [c.name],
                        "ref_schema": c.fk.ref_schema,
                        "ref_table": c.fk.ref_table,
                        "ref_columns": [c.fk.ref_column],
                        "on_delete": c.fk.on_delete,
                        "on_delete_columns": [],
                        "auto_index": c.fk.auto_index,
                    }
                )

        resolved_uniques: list[dict[str, Any]] = []
        resolved_temporal: list[dict[str, Any]] = []
        for constraint in cls.__dict__.get("__constraints__", ()):
            if isinstance(constraint, PrimaryKey):
                for ref in constraint.col_refs:
                    columns[_resolve_ref(ref)].primary_key = True
            elif isinstance(constraint, Unique):
                resolved_uniques.append(
                    {
                        "name": constraint.name,
                        "columns": [_resolve_ref(r) for r in constraint.col_refs],
                    }
                )
            elif isinstance(constraint, Check):
                cls.__pg_resolved_checks__.append(
                    {"name": constraint.name, "expr_sql": constraint.expr_sql}
                )
            elif isinstance(constraint, ForeignKey):
                local_cols = [_resolve_ref(r) for r in constraint.local_refs]
                if not constraint.ref_cols:
                    raise ValueError("ForeignKey requires referenced columns")
                if len(local_cols) != len(constraint.ref_cols):
                    raise ValueError("ForeignKey local and referenced column counts must match")
                ref_owner = constraint.ref_cols[0].owner
                ref_cols = [c.name for c in constraint.ref_cols]
                on_del: str | None
                on_del_cols: list[str] = []
                if isinstance(constraint.on_delete, SetNull):
                    on_del = "set_null"
                    on_del_cols = [_resolve_ref(r) for r in constraint.on_delete.col_refs]
                else:
                    on_del = constraint.on_delete
                resolved_fks.append(
                    {
                        "name": constraint.name,
                        "columns": local_cols,
                        "ref_schema": ref_owner.__pg_schema__,
                        "ref_table": ref_owner.__pg_table__,
                        "ref_columns": ref_cols,
                        "on_delete": on_del,
                        "on_delete_columns": on_del_cols,
                        "auto_index": constraint.auto_index,
                    }
                )
            elif isinstance(constraint, (TemporalPrimaryKey, TemporalUnique)):
                names = [_resolve_ref(ref) for ref in constraint.col_refs]
                resolved_temporal.append(
                    {
                        "name": constraint.name,
                        "columns": names[:-1],
                        "range_column": names[-1],
                        "is_primary_key": isinstance(constraint, TemporalPrimaryKey),
                    }
                )
        cls.__pg_resolved_fks__ = tuple(resolved_fks)
        cls.__pg_resolved_uniques__ = tuple(resolved_uniques)
        cls.__pg_resolved_temporal__ = tuple(resolved_temporal)

    def __init__(self, **kwargs: Any) -> None:
        cls = type(self)
        if cls.__pg_variant__ is not None and cls.__pg_sti_root__ is not None:
            disc = cls.__pg_sti_root__.__pg_discriminator_col__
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
            elif c.identity or c.default_sql is not None or c.generated is not None:
                object.__setattr__(self, c.slot_name, None)
            else:
                raise TypeError(f"{cls.__name__}() missing required argument: {name!r}")

    @classmethod
    def _from_row[RowT: "Table"](cls: type[RowT], row: tuple[Any, ...]) -> RowT:
        if cls.__pg_variants__ and cls.__pg_discriminator_col__ is not None:
            row_map = dict(zip(cls.__pg_column_order__, row, strict=True))
            disc_val = row_map.get(cls.__pg_discriminator_col__)
            target_cls: type[Any] = cls.__pg_variants__.get(str(disc_val), cls)
            inst = object.__new__(target_cls)
            for name in target_cls.__pg_column_order__:
                object.__setattr__(inst, target_cls.__pg_columns__[name].slot_name, row_map[name])
            return inst  # type: ignore[return-value]
        inst = object.__new__(cls)
        for name, val in zip(cls.__pg_column_order__, row, strict=True):
            object.__setattr__(inst, cls.__pg_columns__[name].slot_name, val)
        return inst

    @classmethod
    def _to_ir_spec(cls) -> dict[str, Any]:
        if cls.__pg_abstract__:
            raise TypeError(f"Cannot create database table for abstract mixin {cls.__name__!r}")
        cols_spec = [
            {
                "name": c.name,
                "pg_type": c.pg_type,
                "nullable": c.nullable,
                "primary_key": c.primary_key,
                "unique": c.unique,
                "identity": c.identity,
                "default_sql": c.default_sql,
                "generated": (
                    {"expr_sql": c.generated.expr_sql, "stored": c.generated.stored}
                    if c.generated is not None
                    else None
                ),
            }
            for name in cls.__pg_column_order__
            for c in (cls.__pg_columns__[name],)
        ]
        checks = list(cls.__pg_resolved_checks__)
        if cls.__pg_variants__ and cls.__pg_discriminator_col__ is not None:
            disc = cls.__pg_discriminator_col__
            vals = ", ".join("'" + v.replace("'", "''") + "'" for v in cls.__pg_variants__)
            checks.append(
                {
                    "name": f"chk_{cls.__pg_table__}_{disc}_variants",
                    "expr_sql": f'"{disc}" IN ({vals})',
                }
            )
        part_spec = (
            {
                "strategy": cls.__pg_partition_by__.strategy,
                "columns": list(cls.__pg_partition_by__.columns),
            }
            if cls.__pg_partition_by__ is not None
            else None
        )
        return {
            "schema": cls.__pg_schema__,
            "name": cls.__pg_table__,
            "columns": cols_spec,
            "foreign_keys": list(cls.__pg_resolved_fks__),
            "unique_constraints": list(cls.__pg_resolved_uniques__),
            "indexes": [],
            "temporal_constraints": list(cls.__pg_resolved_temporal__),
            "checks": checks,
            "partition_by": part_spec,
            "temp_mode": cls.__pg_temp_mode__,
        }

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


def to_svg_erd(*tables: type[Table]) -> str:
    return render_svg_erd([t._to_ir_spec() for t in tables])
