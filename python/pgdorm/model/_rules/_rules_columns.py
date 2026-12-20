"""Table schema protocols and pure column, FK, partition, and naming validators."""

from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import Protocol

from pgdorm.enums import OnCommit, UniqueNulls, _require_enum
from pgdorm.model._expr import (
    Extension,
    GeneratedSpec,
    SchemaLintError,
    TableRef,
)
from pgdorm.model._fields import (
    ColBase,
    ExternalPartition,
    Generated,
    InheritanceInfo,
    PartitionBy,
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
)


class SchemaTableCls(Protocol):
    __name__: str
    __pg_schema__: str | None
    __pg_table__: str
    __pg_temp_mode__: OnCommit | None
    __pg_abstract__: bool
    __pg_read_only__: bool
    __pg_is_type_table__: bool
    __pg_type_enum__: type[Enum] | None
    __pg_type_seeds__: tuple[tuple[Enum, str], ...]
    __pg_columns__: dict[str, ColBase]
    __pg_column_order__: tuple[str, ...]
    __pg_own_columns__: tuple[str, ...]
    __pg_pk_order__: tuple[str, ...]
    __pg_preserved_constraints__: tuple[str, ...]
    __pg_resolved_fks__: tuple[ResolvedForeignKey, ...]
    __pg_logical_fks__: tuple[ResolvedForeignKey, ...]
    __pg_resolved_uniques__: tuple[ResolvedUnique, ...]
    __pg_resolved_indexes__: tuple[ResolvedIndex, ...]
    __pg_resolved_temporal__: tuple[ResolvedTemporal, ...]
    __pg_resolved_excludes__: tuple[ResolvedExclude, ...]
    __pg_resolved_checks__: list[ResolvedCheck]
    __pg_resolved_policies__: tuple[ResolvedPolicy, ...]
    __pg_rls_enabled__: bool
    __pg_rls_forced__: bool
    __pg_partition_by__: PartitionBy | None
    __pg_external_partition__: ExternalPartition | None
    __pg_extensions__: tuple[Extension, ...]

    @classmethod
    def __constraints__(cls) -> Sequence[TableConstraint]: ...

    @classmethod
    def __policies__(cls) -> Sequence[Policy]: ...

    @classmethod
    def __generated__(cls) -> Sequence[Generated]: ...

    @classmethod
    def __preserved_constraints__(cls) -> Sequence[str]: ...

    @classmethod
    def _to_ir_spec(cls) -> TableIrSpec: ...


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]


def enforces_fk_names(cls: SchemaTableCls) -> bool:
    return not cls.__pg_read_only__ and cls.__pg_temp_mode__ is None


def validate_closed_world_fk(
    cls: SchemaTableCls,
    local_desc: str,
    ref_table: str,
    *,
    ref_read_only: bool,
) -> None:
    if ref_read_only and enforces_fk_names(cls):
        raise SchemaLintError(
            f"{cls.__name__}.{local_desc}: managed tables cannot declare a physical foreign key "
            f"to read_only=True table {ref_table!r}; declare `pg.logical_fk(...)` instead."
        )


def validate_fk_pg_type(
    cls_name: str,
    local_col: str,
    local_pg_type: str,
    ref_table: str,
    ref_col: str,
    ref_pg_type: str | None,
) -> None:
    if ref_pg_type is not None and local_pg_type != ref_pg_type:
        raise SchemaLintError(
            f"{cls_name}.{local_col}: foreign key column type {local_pg_type!r} does not "
            f"match referenced column {ref_table}.{ref_col} type {ref_pg_type!r}."
        )


def pg_ident_key(name: str) -> bytes:
    """PostgreSQL 63-byte NAMEDATALEN prefix used for catalog identifier collision checks."""
    return name.encode("utf-8")[:63]


def validate_unique_nulls(
    owner: str,
    target_desc: str,
    *,
    unique: bool,
    nullable: bool,
    nulls: UniqueNulls | None,
    guarded: bool = False,
    param_label: str = "unique",
) -> bool:
    """Enforce explicit `UniqueNulls` on nullable UNIQUE constraints/indexes."""
    if not unique:
        return False
    if nulls is not None:
        _require_enum(nulls, UniqueNulls, param=param_label)
    if not guarded:
        if nullable and nulls is None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: UNIQUE on nullable column(s) must specify "
                f"`{param_label}=pg.enums.UniqueNulls.DISTINCT` or "
                f"`{param_label}=pg.enums.UniqueNulls.NOT_DISTINCT`."
            )
        if not nullable and nulls is not None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: `UniqueNulls` is redundant when all UNIQUE columns "
                "are NOT NULL."
            )
    return nulls is UniqueNulls.NOT_DISTINCT


def validate_fk_column_name(
    cls_name: str,
    local_col: str,
    ref_table: str,
    ref_col: str,
) -> None:
    """Enforce `<ref_col>` or `<role>_<ref_col>` naming on every foreign key column."""
    suffix = f"_{ref_col}"
    if local_col == ref_col or (local_col.endswith(suffix) and len(local_col) > len(suffix)):
        return
    raise SchemaLintError(
        f"{cls_name}.{local_col}: foreign key to {ref_table}.{ref_col} must be named "
        f"{ref_col!r} or '<role>_{ref_col}'."
    )


def validate_logical_fk_column_name(
    cls_name: str,
    local_col: str,
    ref_table: str,
    ref_col: str,
) -> None:
    """Enforce target-table `<expected>` or `<role>_<expected>` naming on logical FK columns."""
    expected = ref_col if ref_col.startswith(f"{ref_table}_") else f"{ref_table}_{ref_col}"
    suffix = f"_{expected}"
    if local_col == expected or (local_col.endswith(suffix) and len(local_col) > len(suffix)):
        return
    raise SchemaLintError(
        f"{cls_name}.{local_col}: logical foreign key to {ref_table}.{ref_col} must be named "
        f"{expected!r} or '<role>_{expected}'."
    )


def require_type_table_enum(
    cls_name: str, local_name: str, enum_type: type[Enum] | None, ref_owner: TableRef
) -> type[Enum]:
    expected_enum: type[Enum] | None = getattr(ref_owner, "__pg_type_enum__", None)
    assert expected_enum is not None
    if enum_type is not expected_enum:
        raise SchemaLintError(
            f"{cls_name}.{local_name}: foreign key to TypeTable {ref_owner.__name__!r} "
            f"must be annotated with Col[{expected_enum.__name__}] "
            f"(or Col[{expected_enum.__name__} | None])."
        )
    return expected_enum


def validate_table_fk_type_table(
    cls: SchemaTableCls,
    local_cols: tuple[str, ...],
    local_ref: ColBase,
    ref_owner: TableRef,
    ref_cols: tuple[str, ...],
) -> None:
    if enforces_fk_names(cls):
        for local_name, ref_name in zip(local_cols, ref_cols, strict=True):
            validate_fk_column_name(cls.__name__, local_name, ref_owner.__pg_table__, ref_name)
    if getattr(ref_owner, "__pg_is_type_table__", False) and len(local_cols) == 1:
        require_type_table_enum(cls.__name__, local_cols[0], local_ref.enum_type, ref_owner)


def invoke_table_hook[R](
    cls: SchemaTableCls, hook_name: str, call: Callable[[], Sequence[R]]
) -> Sequence[R]:
    if hook_name not in cls.__dict__:
        return ()
    if not isinstance(cls.__dict__[hook_name], classmethod):
        raise SchemaLintError(
            f"{cls.__name__}: `{hook_name}` must be declared as a `@classmethod`."
        )
    return call()


def resolve_col_ref(cls_name: str, ref: ColBase, columns: dict[str, ColBase]) -> str:
    if not isinstance(ref, ColBase):
        raise TypeError(
            f"Constraint on {cls_name!r} expects Col descriptors (e.g. cls.col), "
            f"got {type(ref).__name__}: {ref!r}"
        )
    if ref.name not in columns or columns[ref.name] is not ref:
        raise SchemaLintError(
            f"Constraint on {cls_name!r} references column {ref.owner.__name__}.{ref.name} "
            f"which does not belong to {cls_name!r}"
        )
    return ref.name


def resolve_generated(cls: SchemaTableCls, columns: dict[str, ColBase]) -> None:
    cls_name = cls.__name__
    seen_gen: set[str] = set()
    for item in invoke_table_hook(cls, "__generated__", cls.__generated__):
        if not isinstance(item, Generated):
            raise TypeError(
                f"{cls_name}.__generated__() items must be pg.Generated(...), got {item!r}"
            )
        cname = resolve_col_ref(cls_name, item.col, columns)
        col_desc = columns[cname]
        if col_desc.generated is None:
            raise SchemaLintError(
                f"{cls_name}.__generated__() targets {cname!r}, which is not declared with "
                "`= pg.generated(...)`."
            )
        if cname in seen_gen:
            raise SchemaLintError(
                f"{cls_name}.__generated__() defines duplicate expression for column {cname!r}."
            )
        seen_gen.add(cname)
        col_desc.generated = GeneratedSpec(
            expr_sql=item.expr_sql, stored=col_desc.generated.stored, expr=item.expr
        )
    for col_desc in columns.values():
        if col_desc.generated is not None and not col_desc.generated.expr_sql:
            raise SchemaLintError(
                f"{cls_name}.{col_desc.name} is declared with `pg.generated(...)` but has no "
                "entry in `@classmethod def __generated__(cls)`."
            )


def validate_partition_by(
    cls_name: str,
    existing: PartitionBy | None,
    existing_ext: ExternalPartition | None,
    constraint: PartitionBy,
    columns: dict[str, ColBase],
) -> PartitionBy:
    if existing is not None:
        raise SchemaLintError(f"{cls_name}: duplicate PartitionBy in __constraints__.")
    if existing_ext is not None:
        raise SchemaLintError(
            f"{cls_name}: cannot combine PartitionBy and ExternalPartition in __constraints__."
        )
    if not constraint.columns:
        raise SchemaLintError(f"PartitionBy on {cls_name!r} requires at least one column.")
    for pcol in constraint.columns:
        if pcol not in columns:
            raise SchemaLintError(f"PartitionBy on {cls_name!r} references unknown column {pcol!r}")
    return constraint


def validate_external_partition(
    cls_name: str,
    existing: PartitionBy | None,
    existing_ext: ExternalPartition | None,
    constraint: ExternalPartition,
    columns: dict[str, ColBase],
) -> ExternalPartition:
    if existing is not None or existing_ext is not None:
        raise SchemaLintError(
            f"{cls_name}: cannot declare multiple PartitionBy/ExternalPartition constraints."
        )
    for pcol in constraint.columns:
        if pcol not in columns:
            raise SchemaLintError(
                f"ExternalPartition on {cls_name!r} references unknown column {pcol!r}"
            )
    return constraint


def register_constraint_name(cls_name: str, table_name: str, cname: str, seen: set[bytes]) -> None:
    key = pg_ident_key(cname)
    if key in seen:
        raise SchemaLintError(
            f"Duplicate constraint name {cname!r} on table {cls_name!r} ({table_name!r})."
        )
    seen.add(key)


def reject_virtual_generated_cols(
    cls_name: str,
    target_desc: str,
    col_names: Sequence[str],
    columns: Mapping[str, ColBase],
) -> None:
    for col_name in col_names:
        col = columns.get(col_name)
        if col is not None and col.generated is not None and not col.generated.stored:
            raise SchemaLintError(
                f"{cls_name}.{target_desc}: PostgreSQL 18 does not allow constraints or indexes "
                f"on VIRTUAL generated column {col_name!r}; declare it with "
                "`mode=pg.enums.GeneratedMode.STORED`."
            )


def resolve_preserved_constraints(cls: SchemaTableCls) -> tuple[str, ...]:
    items = invoke_table_hook(cls, "__preserved_constraints__", cls.__preserved_constraints__)
    out: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise SchemaLintError(
                f"{cls.__name__}.__preserved_constraints__() entries must be non-empty str, "
                f"got {item!r}."
            )
        out.append(item)
    return tuple(out)


def validate_unlogged_table(
    cls_name: str,
    *,
    unlogged: bool,
    temp: bool,
    partitioned: bool,
    external_partition: bool = False,
) -> None:
    if unlogged and temp:
        raise SchemaLintError(
            f"{cls_name}: `unlogged=True` cannot be combined with temporary tables "
            "(`temp=OnCommit.*`)."
        )
    if unlogged and external_partition:
        raise SchemaLintError(
            f"{cls_name}: `unlogged=True` cannot be combined with `pg.ExternalPartition(...)` "
            "(externally partitioned tables do not support UNLOGGED storage)."
        )
    if unlogged and partitioned:
        raise SchemaLintError(
            f"{cls_name}: `unlogged=True` cannot be combined with `pg.PartitionBy(...)` "
            "(PostgreSQL does not support UNLOGGED partitioned tables)."
        )
