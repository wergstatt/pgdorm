"""Lookup `TypeTable` (`IntEnum` subclass) metaclass, alias, and IR builder."""

import annotationlib
from collections.abc import Callable, Mapping
from dataclasses import replace
from enum import EnumType, IntEnum, _EnumDict
from typing import ClassVar, Never, Self, overload

from pgdorm.model._expr import (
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
    Generated,
    Policy,
    TableConstraint,
    TableInfo,
    TableIrSpec,
    set_table_meta,
    sync_dunder_write,
    try_table_info,
)
from pgdorm.model._schema._instance import as_aliased_type
from pgdorm.model._schema._meta_build import extract_own_annotations
from pgdorm.model._schema._table_build import validate_ident_byte_len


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

    def __call__(self, *args: Never, **kwargs: Never) -> Never:
        del args, kwargs
        raise TypeError(
            f"Cannot instantiate TypeTableAlias {self.__pg_alias__!r} directly; "
            f"use {self.__pg_table_cls__.__name__} members instead."
        )

    @property
    def alias_name(self) -> str:
        return self.__pg_alias__

    @property
    def __name__(self) -> str:
        return f"{self.__pg_table_cls__.__name__}({self.__pg_alias__})"


def _extract_tt_anns(classdict: Mapping[str, object]) -> Mapping[str, object]:
    return extract_own_annotations(classdict, annotationlib.Format.FORWARDREF)


def _check_tt_unknown_kwargs(name: str, kwargs: dict[str, object]) -> None:
    if "name" in kwargs:
        raise SchemaLintError(
            f"{name}: explicit `name=` table overrides are forbidden; rename the Python class."
        )
    if "enum" in kwargs:
        raise SchemaLintError(f"{name}: pg.TypeTable subclasses IntEnum directly; remove `enum=`.")
    if kwargs:
        raise TypeError(f"{name}: unexpected TypeTable keyword argument(s): {sorted(kwargs)}")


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
    _check_tt_unknown_kwargs(name, kwargs)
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
    code_fn: Callable[..., object] | None,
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
    code_fn: Callable[..., object] | None,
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


def _parse_tt_opt_types(
    cls_name: str,
    class_kwargs: dict[str, object],
) -> tuple[str | None, bool, Callable[..., object] | None, Mapping[object, str] | None, str | None]:
    schema_raw = class_kwargs.pop("schema", None)
    if schema_raw is not None and not isinstance(schema_raw, str):
        raise TypeError(f"{cls_name}: `schema=` must be a str, got {type(schema_raw).__name__}")
    abstract = bool(class_kwargs.pop("abstract", False))
    code_fn_raw = class_kwargs.pop("code_fn", None)
    if code_fn_raw is not None and not callable(code_fn_raw):
        raise TypeError(
            f"{cls_name}: `code_fn=` must be callable, got {type(code_fn_raw).__name__}"
        )
    codes_raw = class_kwargs.pop("codes", None)
    if codes_raw is not None and not isinstance(codes_raw, Mapping):
        raise TypeError(f"{cls_name}: `codes=` must be a Mapping, got {type(codes_raw).__name__}")
    comment_raw = class_kwargs.pop("comment", None)
    return schema_raw, abstract, code_fn_raw, codes_raw, validate_comment(comment_raw)


def _resolve_tt_class_options(
    cls_name: str,
    bases: tuple[type, ...],
    class_kwargs: dict[str, object],
) -> tuple[str | None, bool, Callable[..., object] | None, Mapping[object, str] | None, str | None]:
    schema, abstract, code_fn, codes, comment = _parse_tt_opt_types(cls_name, class_kwargs)
    inherited_schema: str | None = None
    inherited_code_fn: Callable[..., object] | None = None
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
        comment,
    )


class TypeTableMeta(EnumType):
    """Metaclass for `pg.TypeTable` lookup enums backed by 2-column PostgreSQL tables."""

    __pg_meta__: TableInfo

    @classmethod
    def __prepare__(
        metacls,  # noqa: N804
        cls: str,
        bases: tuple[type, ...],
        **kwds: object,
    ) -> _EnumDict:
        del kwds
        return super().__prepare__(cls, bases)

    def __new__(
        metacls,
        cls_name: str,
        bases: tuple[type, ...],
        classdict: _EnumDict,
        **class_kwargs: object,
    ) -> TypeTableMeta:
        if cls_name == "TypeTable" and not any(
            (m := try_table_info(b)) is not None and m.is_type_table for b in bases
        ):
            obj = super().__new__(metacls, cls_name, bases, classdict)
            set_table_meta(
                obj,
                TableInfo(is_type_table=True, abstract=True, table_cls=obj),
                ("is_type_table", "abstract", "schema", "code_fn", "comment"),
            )
            return obj

        eff_schema, abstract, eff_code_fn, codes, eff_comment = _resolve_tt_class_options(
            cls_name, bases, class_kwargs
        )
        cd_map: Mapping[str, object] = classdict
        mod_name = str(cd_map.get("__module__", ""))
        allow_reserved = mod_name.startswith("pgdorm.migrate.")

        _check_type_table_class_body(
            cls_name,
            cd_map,
            abstract=abstract,
            schema=eff_schema,
            codes=codes,
            kwargs=class_kwargs,
            allow_reserved=allow_reserved,
        )
        tt_obj = super().__new__(metacls, cls_name, bases, classdict)
        base_info = TableInfo(
            is_type_table=True,
            abstract=abstract,
            schema=eff_schema,
            code_fn=eff_code_fn,
            comment=eff_comment,
            table_cls=tt_obj,
        )
        assert issubclass(tt_obj, IntEnum)
        tt_enum: type[IntEnum] = tt_obj
        if abstract:
            if list(tt_enum):
                raise SchemaLintError(f"{cls_name}: abstract TypeTable cannot define enum members.")
            set_table_meta(tt_obj, base_info, TYPE_TABLE_BASE_SYNC_FIELDS)
            return tt_obj

        tbl_name = to_snake_case(cls_name)
        pk_name = f"{tbl_name}_id"
        validate_ident_byte_len(
            cls_name,
            "table name",
            tbl_name,
            fix=f"shorten class name '{cls_name}' so its snake_case table name fits in 63 bytes",
        )
        validate_ident_byte_len(
            cls_name,
            "column name",
            pk_name,
            fix=f"shorten class name '{cls_name}' so primary key '{pk_name}' fits in 63 bytes",
        )
        assert eff_schema is not None
        validate_ident_byte_len(
            cls_name,
            "schema name",
            eff_schema,
            fix="shorten the schema name to at most 63 UTF-8 bytes",
        )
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
        return tt_obj

    def __setattr__(cls, name: str, value: object) -> None:
        super().__setattr__(name, value)
        sync_dunder_write(cls, name, value)


class _PkProp:
    __slots__ = ("_fn",)

    def __init__(self, fn: Callable[..., object]) -> None:
        self._fn = fn

    @overload
    def __get__[T](self, instance: None, owner: type[T]) -> Col[T]: ...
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
    __pg_code_fn__: ClassVar[Callable[..., object] | None]
    __pg_comment__: ClassVar[str | None]
    __pg_read_only__: ClassVar[bool]
    __pg_unlogged__: ClassVar[bool] = False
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
        return type(self).__pg_meta__.codes[int(self.value)]

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("TypeTable alias must be a non-empty string.")
        return as_aliased_type(TypeTableAlias(cls, name), cls)

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return ()

    @classmethod
    def __policies__(cls) -> tuple[Policy, ...]:
        return ()

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        meta = cls.__pg_meta__
        if meta.abstract:
            raise TypeError(f"Cannot build IR spec for abstract TypeTable {cls.__name__}.")
        pk_col_name = meta.pk_order[0]
        tbl_name = meta.table
        return TableIrSpec(
            schema=meta.schema,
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
            comment=meta.comment,
        )
