from collections.abc import Callable, Mapping
from enum import Enum, EnumType, IntEnum
from typing import Any, ClassVar, Self, overload

from pgdorm.enums import OnCommit
from pgdorm.model._columns import Col, ColBase, alias_table
from pgdorm.model._constraints import (
    PLAIN_INHERITANCE,
    Generated,
    PartitionBy,
    PlainInheritance,
    TableConstraint,
)
from pgdorm.model._defaults import _FieldSpec
from pgdorm.model._expr import Expr
from pgdorm.model._ir_specs import (
    ColumnIrSpec,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from pgdorm.model._meta import extract_class_annotations
from pgdorm.model._rules import camel_to_snake, validate_required_schema, validate_table_naming
from pgdorm.model._types import ResolvedColType, SchemaLintError, TableRef


def _resolve_one_code[E: IntEnum](
    cls_name: str,
    member: E,
    *,
    codes: Mapping[int | str, str] | None,
    code_fn: Callable[[E], str] | None,
) -> str:
    if codes is not None and member.name in codes:
        raw_code: object = codes[member.name]
    elif codes is not None and member.value in codes:
        raw_code = codes[member.value]
    elif code_fn is not None:
        raw_code = code_fn(member)
    else:
        raw_code = member.name.lower()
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


def _validate_type_table_args(
    cls_name: str,
    module_name: object,
    classdict: Mapping[str, object],
    schema: str | None,
    kwargs: Mapping[str, object],
) -> None:
    if "name" in kwargs:
        raise SchemaLintError(
            f"{cls_name}: explicit `name=` table overrides are forbidden; "
            "table names are derived strictly from the class name in snake_case."
        )
    if "enum" in kwargs:
        raise SchemaLintError(
            f"TypeTable {cls_name!r}: `enum=` is no longer accepted; "
            "TypeTable subclasses IntEnum directly — declare members on the class body."
        )
    validate_required_schema(cls_name, schema)
    if schema == "_pgdorm" and module_name != "pgdorm.migrate._exec._schema":
        raise SchemaLintError(f"{cls_name}: schema '_pgdorm' is reserved for pgdorm.")
    own_anns = extract_class_annotations(classdict)
    if own_anns:
        bad = ", ".join(sorted(own_anns))
        raise SchemaLintError(
            f"TypeTable {cls_name!r} cannot declare additional columns ({bad}); "
            "every TypeTable has strictly (<table_name>_id, code)."
        )


def _init_type_table_class(
    cls: type[TypeTable],
    *,
    schema: str | None,
    codes: Mapping[int | str, str] | None,
    code_fn: Callable[[IntEnum], str] | None,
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
    cls.__pg_schema__ = schema
    cls.__pg_table__ = table_name
    cls.__pg_temp_mode__ = None
    cls.__pg_abstract__ = False
    cls.__pg_read_only__ = False
    cls.__pg_optimistic_lock__ = False
    cls.__pg_frozen__ = False
    cls.__pg_is_type_table__ = True
    cls.__pg_type_enum__ = cls
    cls.__pg_type_seeds__ = seeds
    cls.__pg_code_map__ = frozendict(seeds)
    cls.__pg_pk_col__ = pk_col
    cls.__pg_code_col__ = code_col
    cls.__pg_columns__ = {pk_name: pk_col, "code": code_col}
    cls.__pg_column_order__ = (pk_name, "code")
    cls.__pg_own_columns__ = (pk_name, "code")
    cls.__pg_pk_order__ = (pk_name,)
    cls.__pg_inheritance__ = PLAIN_INHERITANCE
    cls.__pg_variants__ = {}
    cls.__pg_cti_variants__ = {}
    cls.__pg_variant_own_cols__ = {}
    cls.__pg_variant_required_cols__ = {}
    cls.__pg_preserved_constraints__ = ()
    cls.__pg_resolved_fks__ = ()
    cls.__pg_resolved_uniques__ = ()
    cls.__pg_resolved_indexes__ = ()
    cls.__pg_resolved_temporal__ = ()
    cls.__pg_resolved_checks__ = []
    cls.__pg_partition_by__ = None
    cls.__pg_filters__ = ()


class _TypeTablePkDescriptor:
    @overload
    def __get__[T: TypeTable](self, obj: None, owner: type[T]) -> Col[T]: ...

    @overload
    def __get__[T: TypeTable](self, obj: T, owner: type[T] | None = None) -> T: ...

    def __get__[T: TypeTable](self, obj: T | None, owner: type[T] | None = None) -> Col[T] | T:
        if obj is None:
            assert owner is not None
            return owner.__pg_pk_col__
        return obj


class _TypeTableCodeDescriptor:
    @overload
    def __get__(self, obj: None, owner: type[TypeTable]) -> Col[str]: ...

    @overload
    def __get__(self, obj: TypeTable, owner: type[TypeTable] | None = None) -> str: ...

    def __get__(
        self, obj: TypeTable | None, owner: type[TypeTable] | None = None
    ) -> Col[str] | str:
        if obj is None:
            assert owner is not None
            return owner.__pg_code_col__
        return type(obj).__pg_code_map__[obj]


class TypeTableMeta(EnumType):
    # typing-boundary: EnumType __new__ accepts _EnumDict namespace and arbitrary class kwargs
    def __new__(
        mcs,
        cls_name: str,
        bases: tuple[type, ...],
        classdict: Any,  # typing-boundary: EnumType _EnumDict namespace
        *,
        schema: str | None = None,
        codes: Mapping[int | str, str] | None = None,
        code_fn: Callable[[IntEnum], str] | None = None,
        **kwargs: Any,  # typing-boundary: cooperative EnumType keyword arguments
    ) -> TypeTableMeta:
        is_concrete = any(
            getattr(b, "__name__", "") == "TypeTable" and b.__module__ == __name__ for b in bases
        )
        if is_concrete:
            _validate_type_table_args(
                cls_name, classdict.get("__module__"), dict(classdict), schema, kwargs
            )
        cls = super().__new__(mcs, cls_name, bases, classdict, **kwargs)
        if is_concrete:
            assert issubclass(cls, TypeTable)
            _init_type_table_class(cls, schema=schema, codes=codes, code_fn=code_fn)
        return cls


class _TypeTableBase:
    """Non-Enum mixin carrying TypeTable metadata & descriptors so mypy permits subclassing."""

    pk = _TypeTablePkDescriptor()
    code = _TypeTableCodeDescriptor()

    __name__: ClassVar[str]
    __qualname__: ClassVar[str]
    __pg_schema__: ClassVar[str | None] = None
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
    __pg_cti_variants__: ClassVar[dict[Enum, TableRef]] = {}
    __pg_variant_own_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_variant_required_cols__: ClassVar[dict[Enum, tuple[str, ...]]] = {}
    __pg_preserved_constraints__: ClassVar[tuple[str, ...]] = ()
    __pg_resolved_fks__: ClassVar[tuple[ResolvedForeignKey, ...]] = ()
    __pg_resolved_uniques__: ClassVar[tuple[ResolvedUnique, ...]] = ()
    __pg_resolved_indexes__: ClassVar[tuple[ResolvedIndex, ...]] = ()
    __pg_resolved_temporal__: ClassVar[tuple[ResolvedTemporal, ...]] = ()
    __pg_resolved_checks__: ClassVar[list[ResolvedCheck]] = []
    __pg_partition_by__: ClassVar[PartitionBy | None] = None
    __pg_filters__: ClassVar[tuple[Callable[[TableRef], Expr[bool] | None], ...]] = ()

    @classmethod
    def __constraints__(cls) -> tuple[TableConstraint, ...]:
        return ()

    @classmethod
    def __generated__(cls) -> tuple[Generated, ...]:
        return ()

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec:
        cols_spec = tuple(
            ColumnIrSpec(
                name=c.name,
                pg_type=c.pg_type,
                nullable=c.nullable,
                primary_key=c.primary_key,
                unique=c.unique,
                identity=False,
                is_discriminator=False,
                default_sql=None,
                generated=None,
            )
            for name in cls.__pg_own_columns__
            for c in (cls.__pg_columns__[name],)
        )
        return TableIrSpec(
            schema=cls.__pg_schema__,
            name=cls.__pg_table__,
            columns=cols_spec,
            pk_order=cls.__pg_pk_order__,
            foreign_keys=(),
            unique_constraints=(),
            indexes=(),
            temporal_constraints=(),
            checks=(),
            preserved_constraints=(),
            partition_by=None,
            temp_mode=None,
        )

    @classmethod
    def alias(cls, name: str) -> type[Self]:
        """Return a typed table alias handle (`t2 = KindType.alias('t2')`) for aliased joins."""
        return alias_table(cls, name)


class TypeTable(_TypeTableBase, IntEnum, metaclass=TypeTableMeta):
    """Unified `IntEnum` lookup table base (`<table_name>_id` int4 PK + unique TEXT `code`)."""
