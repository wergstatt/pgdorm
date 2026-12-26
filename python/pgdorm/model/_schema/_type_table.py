from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum, EnumType, IntEnum
from typing import Any, ClassVar, Self, overload

from pgdorm._compat import frozendict
from pgdorm.enums import OnCommit
from pgdorm.model._expr import (
    Expr,
    Extension,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    _FieldSpec,
    validate_comment,
)
from pgdorm.model._fields import (
    PLAIN_INHERITANCE,
    Col,
    ColBase,
    ExternalPartition,
    Generated,
    PartitionBy,
    PlainInheritance,
    Policy,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
    TableConstraint,
    TableIrSpec,
    alias_table,
    build_table_ir_spec,
    extract_class_annotations,
)
from pgdorm.model._rules import (
    camel_to_snake,
    validate_required_schema,
    validate_reserved_schema,
    validate_table_naming,
)


def _resolve_one_code[E: IntEnum](
    cls_name: str,
    member: E,
    *,
    codes: Mapping[int | str, str] | None,
    code_fn: Callable[[E], str] | None,
) -> str:
    if codes is not None and (member.name in codes or member.value in codes):
        raw_code: object = codes[member.name] if member.name in codes else codes[member.value]
    else:
        raw_code = code_fn(member) if code_fn is not None else member.name.lower()
    if not isinstance(raw_code, str) or not raw_code.strip():
        raise SchemaLintError(
            f"TypeTable {cls_name!r} produced empty/invalid code for {member!r}: {raw_code!r}"
        )
    return raw_code


def _resolve_unified_seeds[E: IntEnum](
    cls_name: str,
    members: list[E],
    *,
    codes: Mapping[int | str, str] | None,
    code_fn: Callable[[E], str] | None,
) -> tuple[tuple[E, str], ...]:
    if not members:
        raise SchemaLintError(f"TypeTable {cls_name!r} must define at least one member.")
    if codes is not None:
        valid_keys: set[int | str] = {m.name for m in members} | {m.value for m in members}
        unknown = [k for k in codes if k not in valid_keys]
        if unknown:
            raise SchemaLintError(
                f"TypeTable {cls_name!r} `codes=` contains keys not in {cls_name}: {unknown!r}"
            )
    seen_codes: set[str] = set()
    seeds: list[tuple[E, str]] = []
    for member in members:
        code_val = _resolve_one_code(cls_name, member, codes=codes, code_fn=code_fn)
        if code_val in seen_codes:
            raise SchemaLintError(
                f"TypeTable {cls_name!r} has duplicate seeded code {code_val!r} for {member!r}"
            )
        seen_codes.add(code_val)
        seeds.append((member, code_val))
    return tuple(seeds)


@dataclass(frozen=True, kw_only=True, slots=True)
class _TypeTableArgsSpec:
    cls_name: str
    module_name: object
    classdict: Mapping[str, object]
    schema: str | None
    kwargs: Mapping[str, object]
    abstract: bool
    codes: Mapping[int | str, str] | None


def _validate_type_table_args(spec: _TypeTableArgsSpec) -> None:
    cls_name = spec.cls_name
    if "name" in spec.kwargs:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; "
            "table names are derived strictly from the class name in snake_case."
        )
    if "enum" in spec.kwargs:
        raise SchemaLintError(
            f"TypeTable {cls_name!r}: `enum=` is no longer accepted; "
            "TypeTable subclasses IntEnum directly — declare members on the class body."
        )
    if spec.abstract and spec.codes is not None:
        raise SchemaLintError(
            f"Abstract TypeTable {cls_name!r} cannot specify `codes=` "
            "(abstract TypeTables define no members)."
        )
    if not spec.abstract:
        validate_required_schema(cls_name, spec.schema)
    validate_reserved_schema(cls_name, spec.schema, module=spec.module_name)
    own_anns = extract_class_annotations(spec.classdict)
    if own_anns:
        bad = ", ".join(sorted(own_anns))
        raise SchemaLintError(
            f"TypeTable {cls_name!r} cannot declare additional columns ({bad}); "
            "every TypeTable has strictly (<table_name>_id, code). Derive extra metadata via "
            "Python `@property` methods on the IntEnum subclass (use `code_fn=` for custom "
            "code casing) or model stateful attributes in a separate pg.Table."
        )


def _init_type_table_class(
    cls: type[TypeTable],
    *,
    schema: str | None,
    codes: Mapping[int | str, str] | None,
    code_fn: Callable[[IntEnum], str] | None,
    comment: str | None = None,
) -> None:
    table_name = camel_to_snake(cls.__name__)
    validate_table_naming(
        cls.__name__, table_name, is_type_table=True, temp_mode=None, read_only=False
    )
    pk_name = f"{table_name}_id"
    members = list(cls)
    reserved = {"pk", "code", pk_name}
    for m in members:
        if m.name in reserved:
            raise SchemaLintError(
                f"TypeTable {cls.__name__!r} member {m.name!r} collides with reserved attribute."
            )
    seeds = _resolve_unified_seeds(cls.__name__, members, codes=codes, code_fn=code_fn)
    pk_col: Col[Any] = Col(  # typing-boundary: polymorphic TypeTable subclass PK descriptor
        name=pk_name,
        resolved=ResolvedColType(pg_type="int4", nullable=False, py_type=cls, enum_type=cls),
        owner=cls,
        spec=_FieldSpec(primary_key=True),
    )
    code_col: Col[str] = Col(
        name="code",
        resolved=ResolvedColType(pg_type="text", nullable=False, py_type=str),
        owner=cls,
        spec=_FieldSpec(unique=True),
    )
    cls.__pg_abstract__ = False
    cls.__pg_schema__, cls.__pg_table__, cls.__pg_comment__ = schema, table_name, comment
    cls.__pg_code_fn__ = staticmethod(code_fn) if code_fn is not None else None
    cls.__pg_type_enum__, cls.__pg_type_seeds__ = cls, seeds
    cls.__pg_code_map__ = frozendict(seeds)
    cls.__pg_pk_col__, cls.__pg_code_col__ = pk_col, code_col
    cls.__pg_columns__ = {pk_name: pk_col, "code": code_col}
    cls.__pg_column_order__ = cls.__pg_own_columns__ = (pk_name, "code")
    cls.__pg_pk_order__ = (pk_name,)
    cls.__pg_variants__ = {}
    cls.__pg_variant_own_cols__, cls.__pg_variant_required_cols__ = {}, {}
    cls.__pg_resolved_checks__ = []


class _TypeTablePkDescriptor:
    @overload
    def __get__[T: TypeTable](self, obj: None, owner: type[T]) -> Col[T]: ...

    @overload
    def __get__[T: TypeTable](self, obj: T, owner: type[T] | None = None) -> T: ...

    def __get__[T: TypeTable](self, obj: T | None, owner: type[T] | None = None) -> Col[T] | T:
        if obj is not None:
            return obj
        assert owner is not None
        return owner.__pg_pk_col__


class _TypeTableCodeDescriptor:
    @overload
    def __get__(self, obj: None, owner: type[TypeTable]) -> Col[str]: ...

    @overload
    def __get__(self, obj: TypeTable, owner: type[TypeTable] | None = None) -> str: ...

    def __get__(
        self, obj: TypeTable | None, owner: type[TypeTable] | None = None
    ) -> Col[str] | str:
        if obj is not None:
            return type(obj).__pg_code_map__[obj]
        assert owner is not None
        return owner.__pg_code_col__


def _resolve_inherited_type_table_defaults(
    bases: tuple[type, ...],
    schema: str | None,
    code_fn: Callable[[IntEnum], str] | None,
) -> tuple[str | None, Callable[[IntEnum], str] | None]:
    abstract_bases = [
        anc
        for base in bases
        for anc in base.__mro__
        if getattr(anc, "__pg_abstract__", False) and getattr(anc, "__pg_is_type_table__", False)
    ]
    resolved_schema = (
        schema
        if schema is not None
        else next(
            (s for b in abstract_bases if (s := getattr(b, "__pg_schema__", None)) is not None),
            None,
        )
    )
    resolved_code_fn = (
        code_fn
        if code_fn is not None
        else next(
            (fn for b in abstract_bases if (fn := getattr(b, "__pg_code_fn__", None)) is not None),
            None,
        )
    )
    return resolved_schema, resolved_code_fn


class TypeTableMeta(EnumType):
    # typing-boundary: EnumType __new__ accepts _EnumDict namespace and arbitrary class kwargs
    def __new__(
        cls,
        cls_name: str,
        bases: tuple[type, ...],
        classdict: Any,  # typing-boundary: EnumType _EnumDict namespace
        *,
        schema: str | None = None,
        codes: Mapping[int | str, str] | None = None,
        code_fn: Callable[[IntEnum], str] | None = None,
        abstract: bool = False,
        comment: str | None = None,
        **kwargs: Any,  # typing-boundary: cooperative EnumType keyword arguments
    ) -> TypeTableMeta:
        is_type_table_sub = any(
            getattr(b, "__pg_is_type_table__", False) and issubclass(b, IntEnum) for b in bases
        )
        resolved_schema, resolved_code_fn = (
            _resolve_inherited_type_table_defaults(bases, schema, code_fn)
            if is_type_table_sub
            else (schema, code_fn)
        )
        validated_comment = (
            validate_comment(comment, context=f"TypeTable {cls_name!r}")
            if is_type_table_sub
            else None
        )
        if is_type_table_sub:
            _validate_type_table_args(
                _TypeTableArgsSpec(
                    cls_name=cls_name,
                    module_name=classdict.get("__module__"),
                    classdict=dict(classdict),
                    schema=resolved_schema,
                    kwargs=kwargs,
                    abstract=abstract,
                    codes=codes,
                )
            )
        created = super().__new__(cls, cls_name, bases, classdict, **kwargs)
        if is_type_table_sub:
            assert issubclass(created, TypeTable)
            if abstract:
                if list(created):
                    raise SchemaLintError(
                        f"Abstract TypeTable {cls_name!r} cannot define enum members."
                    )
                created.__pg_abstract__ = True
                created.__pg_schema__ = resolved_schema
                created.__pg_comment__ = validated_comment
                created.__pg_code_fn__ = (
                    staticmethod(resolved_code_fn) if resolved_code_fn is not None else None
                )
            else:
                _init_type_table_class(
                    created,
                    schema=resolved_schema,
                    codes=codes,
                    code_fn=resolved_code_fn,
                    comment=validated_comment,
                )
        return created


class _TableSchemaAttrs:
    """Shared `__pg_*__` hook stubs for `Table` and `TypeTable`."""

    __slots__ = ()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return ()

    @classmethod
    def __policies__(cls) -> tuple[Policy, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return ()

    @classmethod
    def __preserved_constraints__(cls) -> tuple[str, ...]:
        return ()


class _TypeTableBase(_TableSchemaAttrs):
    """Non-Enum mixin carrying TypeTable metadata & descriptors so mypy permits subclassing."""

    __slots__ = ()

    pk = _TypeTablePkDescriptor()
    code = _TypeTableCodeDescriptor()

    __name__: ClassVar[str]
    __qualname__: ClassVar[str]
    __pg_schema__: ClassVar[str | None] = None
    __pg_code_fn__: ClassVar[staticmethod[[IntEnum], str] | None] = None
    __pg_table__: ClassVar[str] = ""
    __pg_temp_mode__: ClassVar[OnCommit | None] = None
    __pg_abstract__: ClassVar[bool] = False
    __pg_read_only__: ClassVar[bool] = False
    __pg_optimistic_lock__: ClassVar[bool] = False
    __pg_frozen__: ClassVar[bool] = False
    __pg_is_type_table__: ClassVar[bool] = True
    __pg_type_enum__: ClassVar[type[Enum] | None] = None
    __pg_type_seeds__: ClassVar[tuple[tuple[Enum, str], ...]] = ()
    __pg_code_map__: ClassVar[frozendict[IntEnum, str]] = frozendict()
    __pg_pk_col__: ClassVar[Col[Any]]  # typing-boundary: polymorphic TypeTable subclass PK
    __pg_code_col__: ClassVar[Col[str]]
    __pg_columns__: ClassVar[dict[str, ColBase]] = {}
    __pg_column_order__: ClassVar[tuple[str, ...]] = ()
    __pg_own_columns__: ClassVar[tuple[str, ...]] = ()
    __pg_pk_order__: ClassVar[tuple[str, ...]] = ()
    __pg_inheritance__: ClassVar[PlainInheritance] = PLAIN_INHERITANCE
    __pg_variants__: ClassVar[dict[Enum, TableRef]] = {}
    __pg_variant_own_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_variant_required_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_preserved_constraints__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_logical_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_excludes__: ClassVar[tuple[ResolvedExclude, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_resolved_policies__: ClassVar[tuple[ResolvedPolicy, ...]] = ()
    __pg_rls_enabled__: ClassVar[bool] = False
    __pg_rls_forced__: ClassVar[bool] = False
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __pg_external_partition__: ClassVar[ExternalPartition | None] = None
    __pg_extensions__: ClassVar[tuple[Extension, ...]] = ()
    __pg_unlogged__: ClassVar[bool] = False
    __pg_comment__: ClassVar[str | None] = None
    __pg_filters__: ClassVar[tuple[Callable[[TableRef], Expr[bool] | None], ...]] = ()

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        return build_table_ir_spec(cls, None, ())

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        """Return a typed table alias handle (`t2 = KindType.alias('t2')`) for aliased joins."""
        return alias_table(cls, name)


class TypeTable(_TypeTableBase, IntEnum, metaclass=TypeTableMeta):
    """Unified `IntEnum` lookup table base (`<table_name>_id` int4 PK + unique TEXT `code`)."""
