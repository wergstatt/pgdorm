"""Lookup `TypeTable` (`IntEnum` subclass) metaclass, alias, and IR builder."""

import annotationlib
from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import EnumType, IntEnum
from typing import ClassVar, Self, overload

from pgdorm.model._expr import (
    ColNode,
    ResolvedType,
    SchemaLintError,
    _FieldSpec,
    auto_pk_ident,
    auto_uq_ident,
    to_snake_case,
    validate_comment,
    validate_schema_name,
)
from pgdorm.model._fields import Col, ColBase
from pgdorm.model._rules import (
    TYPE_TABLE_BASE_SYNC_FIELDS,
    ColumnIrSpec,
    TableInfo,
    TableIrSpec,
    set_table_meta,
    sync_dunder_write,
    try_table_info,
)


class TypeTableAlias:
    """Aliased reference to a `TypeTable` for `JOIN` / `UPDATE ... FROM` / `DELETE ... USING`."""

    __slots__ = (
        "__pg_alias__",
        "__pg_columns__",
        "__pg_meta__",
        "__pg_schema__",
        "__pg_table__",
        "__pg_table_cls__",
        "code",
        "pk",
    )

    def __init__(self, tt_cls: type[TypeTable], alias_name: str) -> None:
        base_meta = tt_cls.__pg_meta__
        self.__pg_table_cls__ = tt_cls
        self.__pg_alias__ = alias_name
        self.__pg_schema__ = base_meta.schema
        self.__pg_table__ = base_meta.table
        self.pk: ColBase = tt_cls.pk.for_alias(alias_name)
        self.code: ColBase = tt_cls.code.for_alias(alias_name)
        self.__pg_columns__ = {
            self.pk.name: self.pk,
            "code": self.code,
        }
        self.__pg_meta__ = replace(
            base_meta,
            alias=alias_name,
            table_cls=tt_cls,
            columns=self.__pg_columns__,
        )

    def __getattr__(self, name: str) -> ColBase:
        if name in self.__pg_columns__:
            return self.__pg_columns__[name]
        raise AttributeError(f"TypeTableAlias({self.__pg_alias__!r}) has no attribute {name!r}")

    @property
    def alias_name(self) -> str:
        return self.__pg_alias__

    @property
    def __name__(self) -> str:
        return f"{self.__pg_table_cls__.__name__}({self.__pg_alias__})"


def _extract_tt_anns(classdict: Mapping[str, object]) -> Mapping[str, object]:
    if "__annotations__" in classdict:
        anns = classdict.get("__annotations__", {})
        return anns if isinstance(anns, Mapping) else {}
    annotate = classdict.get("__annotate_func__")
    if callable(annotate):
        res = annotationlib.call_annotate_function(  # ty: ignore[no-matching-overload]
            annotate,
            annotationlib.Format.FORWARDREF,
        )
        return res if isinstance(res, Mapping) else {}
    return {}


def _check_type_table_class_body(
    name: str,
    classdict: Mapping[str, object],
    *,
    abstract: bool,
    schema: str | None,
    codes: Mapping[object, str] | None,
    kwargs: dict[str, object],
    allow_reserved: bool = False,
) -> None:
    if "name" in kwargs:
        raise SchemaLintError(
            f"{name}: explicit `name=` table overrides are forbidden; rename the Python class."
        )
    if "enum" in kwargs:
        raise SchemaLintError(f"{name}: pg.TypeTable subclasses IntEnum directly; remove `enum=`.")
    if any(not k.startswith("_") for k in _extract_tt_anns(classdict)):
        raise SchemaLintError(
            f"{name}: pg.TypeTable cannot declare additional columns; use `@property`, "
            "`code_fn=`, or a regular `pg.Table`."
        )
    for reserved in ("code", "pk"):
        if reserved in classdict:
            raise SchemaLintError(
                f"{name}.{reserved}: member collides with reserved attribute '{reserved}'."
            )
    if abstract:
        if schema is not None:
            validate_schema_name(schema, allow_reserved=allow_reserved)
        if codes is not None:
            raise SchemaLintError(f"{name}: abstract TypeTable cannot specify `codes=`.")
        return
    if not schema or not str(schema).strip():
        raise SchemaLintError(
            f'{name}: explicit `schema="..."` is required on concrete TypeTables.'
        )
    validate_schema_name(schema, allow_reserved=allow_reserved)
    if not name.endswith("Type"):
        raise SchemaLintError(f"{name}: concrete TypeTable class name must end with `Type`.")


def _build_member_lookup(cls: type[object], members: list[IntEnum]) -> dict[object, IntEnum]:
    lookup: dict[object, IntEnum] = {}
    for m in members:
        if m.name in ("code", "pk"):
            raise SchemaLintError(
                f"{cls.__name__}.{m.name}: member collides with reserved attribute '{m.name}'."
            )
        lookup[m.name] = m
        lookup[m.value] = m
        lookup[m] = m
    return lookup


def _resolve_member_code(
    member: IntEnum,
    code_fn: Callable[..., str] | None,
    codes: Mapping[object, str] | None,
) -> object:
    if codes is not None:
        if member in codes:
            return codes[member]
        if member.name in codes:
            return codes[member.name]
    if code_fn is not None:
        return code_fn(member)
    return member.name.lower()


def _compute_member_codes(
    cls: type[IntEnum],
    code_fn: Callable[..., str] | None,
    codes: Mapping[object, str] | None,
) -> dict[int, str]:
    members = list(cls)
    if not members:
        raise SchemaLintError(
            f"{cls.__name__}: concrete TypeTable must define at least one member."
        )
    member_by_key = _build_member_lookup(cls, members)
    if codes is not None:
        bad_keys = [k for k in codes if k not in member_by_key]
        if bad_keys:
            raise SchemaLintError(
                f"{cls.__name__}: codes= contains keys not in {cls.__name__}: {bad_keys}"
            )
    resolved: dict[int, str] = {}
    seen_codes: set[str] = set()
    for m in members:
        c = _resolve_member_code(m, code_fn, codes)
        if not isinstance(c, str) or not c.strip():
            raise SchemaLintError(f"{cls.__name__}.{m.name}: empty/invalid code {c!r}.")
        if c in seen_codes:
            raise SchemaLintError(f"{cls.__name__}: duplicate seeded code {c!r}.")
        seen_codes.add(c)
        resolved[int(m.value)] = c
    return resolved


def _resolve_tt_class_options(
    bases: tuple[type, ...],
    class_kwargs: dict[str, object],
) -> tuple[str | None, bool, Callable[..., str] | None, Mapping[object, str] | None, str | None]:
    schema_raw = class_kwargs.pop("schema", None)
    schema = schema_raw if isinstance(schema_raw, str) else None
    abstract = bool(class_kwargs.pop("abstract", False))
    code_fn_raw = class_kwargs.pop("code_fn", None)
    code_fn: Callable[..., str] | None = code_fn_raw if callable(code_fn_raw) else None  # ty: ignore[invalid-assignment]
    codes_raw = class_kwargs.pop("codes", None)
    codes: Mapping[object, str] | None = codes_raw if isinstance(codes_raw, Mapping) else None
    comment_raw = class_kwargs.pop("comment", None)
    comment = comment_raw if isinstance(comment_raw, str) else None
    inherited_schema: str | None = None
    inherited_code_fn: Callable[..., str] | None = None
    for b in bases:
        b_meta = try_table_info(b)
        if b_meta is None:
            continue
        if inherited_schema is None:
            inherited_schema = b_meta.schema
        if inherited_code_fn is None:
            inherited_code_fn = b_meta.code_fn
    return (
        schema if schema is not None else inherited_schema,
        abstract,
        code_fn if code_fn is not None else inherited_code_fn,
        codes,
        validate_comment(comment),
    )


class TypeTableMeta(EnumType):
    """Metaclass for `pg.TypeTable` lookup enums backed by 2-column PostgreSQL tables."""

    __pg_meta__: TableInfo

    @classmethod
    def __prepare__(  # ty: ignore[incompatible-method-override]
        metacls,  # noqa: N804
        cls: str,
        bases: tuple[type, ...],
        **kwds: object,
    ) -> object:
        return super().__prepare__(cls, bases)

    def __new__(
        metacls,
        cls_name: str,
        bases: tuple[type, ...],
        classdict: object,
        **class_kwargs: object,
    ) -> TypeTableMeta:
        if cls_name == "TypeTable" and not any(
            (m := try_table_info(b)) is not None and m.is_type_table for b in bases
        ):
            obj = super().__new__(metacls, cls_name, bases, classdict)  # ty: ignore[invalid-argument-type]
            set_table_meta(
                obj,
                TableInfo(is_type_table=True, abstract=True, table_cls=obj),
                ("is_type_table", "abstract", "schema", "code_fn", "comment"),
            )
            return obj

        eff_schema, abstract, eff_code_fn, codes, eff_comment = _resolve_tt_class_options(
            bases, class_kwargs
        )
        cd_map: Mapping[str, object] = classdict if isinstance(classdict, Mapping) else {}
        mod_name = str(cd_map.get("__module__", ""))
        allow_reserved = mod_name.startswith(("pgdorm.migrate.", "pgdorm.codegraph."))

        _check_type_table_class_body(
            cls_name,
            cd_map,
            abstract=abstract,
            schema=eff_schema,
            codes=codes,
            kwargs=class_kwargs,
            allow_reserved=allow_reserved,
        )
        tt_obj = super().__new__(metacls, cls_name, bases, classdict)  # ty: ignore[invalid-argument-type]
        base_info = TableInfo(
            is_type_table=True,
            abstract=abstract,
            schema=eff_schema,
            code_fn=eff_code_fn,
            comment=eff_comment,
            table_cls=tt_obj,
        )
        tt_enum: type[IntEnum] = tt_obj  # ty: ignore[invalid-assignment]
        if abstract:
            if list(tt_enum):
                raise SchemaLintError(f"{cls_name}: abstract TypeTable cannot define enum members.")
            set_table_meta(tt_obj, base_info, TYPE_TABLE_BASE_SYNC_FIELDS)
            return tt_obj

        tbl_name = to_snake_case(cls_name)
        pk_name = f"{tbl_name}_id"
        pk_col: Col[int] = Col(
            name=pk_name,
            resolved=ResolvedType(
                pg_type="int4", py_type=tt_obj, nullable=False, enum_type=tt_enum
            ),
            owner=tt_obj,
            spec=_FieldSpec(primary_key=True, identity=False),
        )
        code_col: Col[str] = Col(
            name="code",
            resolved=ResolvedType(pg_type="text", py_type=str, nullable=False),
            owner=tt_obj,
            spec=_FieldSpec(unique=True),
        )
        member_codes = _compute_member_codes(tt_enum, eff_code_fn, codes)
        cols_map: dict[str, ColBase] = {pk_name: pk_col, "code": code_col}
        set_table_meta(
            tt_obj,
            replace(
                base_info,
                table=tbl_name,
                pk_order=(pk_name,),
                codes=member_codes,
                columns=cols_map,
                column_order=(pk_name, "code"),
            ),
            (*TYPE_TABLE_BASE_SYNC_FIELDS, "table", "pk_order", "codes", "columns", "column_order"),
        )
        type.__setattr__(tt_obj, pk_name, pk_col)
        type.__setattr__(tt_obj, "_pk_col", pk_col)
        type.__setattr__(tt_obj, "_code_col", code_col)
        return tt_obj

    def __setattr__(cls, name: str, value: object) -> None:
        super().__setattr__(name, value)
        sync_dunder_write(cls, name, value)


class _PkProp:
    __slots__ = ("_fn",)

    def __init__(self, fn: Callable[..., object]) -> None:
        self._fn = fn

    @overload
    def __get__(self, instance: None, owner: type[object]) -> ColBase: ...
    @overload
    def __get__[T](self, instance: T, owner: type[T] | None = None) -> T: ...
    def __get__(self, instance: object, owner: type[object] | None = None) -> object:
        if instance is None:
            meta = try_table_info(owner)
            return meta.columns[meta.pk_order[0]] if (meta is not None and meta.pk_order) else None
        return self._fn(instance)


class _CodeProp:
    __slots__ = ("_fn",)

    def __init__(self, fn: Callable[..., str]) -> None:
        self._fn = fn

    @overload
    def __get__(self, instance: None, owner: type[object]) -> Col[str]: ...
    @overload
    def __get__(self, instance: object, owner: type[object] | None = None) -> str: ...
    def __get__(self, instance: object, owner: type[object] | None = None) -> object:
        if instance is None:
            meta = try_table_info(owner)
            return meta.columns.get("code") if meta is not None else None
        return self._fn(instance)


class TypeTable(IntEnum, metaclass=TypeTableMeta):
    """Base class for integer-keyed PostgreSQL lookup tables (`species_type`, etc.)."""

    __pg_meta__: ClassVar[TableInfo]
    __pg_is_table__: ClassVar[bool] = False
    __pg_is_type_table__: ClassVar[bool] = True
    __pg_abstract__: ClassVar[bool]
    __pg_schema__: ClassVar[str | None]
    __pg_table__: ClassVar[str]
    __pg_columns__: ClassVar[dict[str, ColBase]]
    __pg_column_order__: ClassVar[tuple[str, ...]]
    __pg_pk_order__: ClassVar[tuple[str, ...]]
    __pg_codes__: ClassVar[dict[int, str]]
    __pg_code_fn__: ClassVar[Callable[..., str] | None]
    __pg_comment__: ClassVar[str | None]
    __pg_read_only__: ClassVar[bool]
    __pg_temp_mode__: ClassVar[object]
    __pg_rls_enabled__: ClassVar[bool]
    __pg_rls_forced__: ClassVar[bool]
    __pg_resolved_policies__: ClassVar[tuple[object, ...]]
    __pg_resolved_fks__: ClassVar[tuple[object, ...]]
    __pg_logical_fks__: ClassVar[tuple[object, ...]]
    __pg_resolved_uniques__: ClassVar[tuple[object, ...]]
    __pg_resolved_indexes__: ClassVar[tuple[object, ...]]
    __pg_resolved_temporal__: ClassVar[tuple[object, ...]]
    __pg_resolved_excludes__: ClassVar[tuple[object, ...]]
    __pg_resolved_checks__: ClassVar[tuple[object, ...]]
    __pg_extensions__: ClassVar[tuple[object, ...]]
    __pg_frozen__: ClassVar[bool]

    @_PkProp
    def pk(self) -> Self:
        return self

    @_CodeProp
    def code(self) -> str:
        return type(self).__pg_codes__[int(self.value)]

    @classmethod
    def alias(cls, name: str) -> TypeTableAlias:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("TypeTable alias must be a non-empty string.")
        return TypeTableAlias(cls, name)

    @classmethod
    def __constraints__(cls) -> tuple[object, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[object, ...]:
        return ()

    @classmethod
    def __policies__(cls) -> tuple[object, ...]:
        return ()

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        if cls.__pg_abstract__:
            raise TypeError(f"Cannot build IR spec for abstract TypeTable {cls.__name__}.")
        pk_col_name = cls.__pg_pk_order__[0]
        tbl_name = cls.__pg_table__
        return TableIrSpec(
            schema=cls.__pg_schema__,
            name=tbl_name,
            columns=(
                ColumnIrSpec(name=pk_col_name, pg_type="int4", nullable=False, primary_key=True),
                ColumnIrSpec(
                    name="code",
                    pg_type="text",
                    nullable=False,
                    unique=True,
                    unique_name=auto_uq_ident(tbl_name, ("code",)),
                ),
            ),
            pk_order=(pk_col_name,),
            pk_name=auto_pk_ident(tbl_name, (pk_col_name,)),
            comment=cls.__pg_comment__,
        )


def type_table_pk_node(tt: type[TypeTable]) -> ColNode:
    return ColNode(
        table=tt.__pg_table__, schema=tt.__pg_schema__, name=tt.__pg_pk_order__[0], pg_type="int4"
    )


__all__ = ["TypeTable", "TypeTableAlias", "TypeTableMeta", "auto_pk_ident", "type_table_pk_node"]
