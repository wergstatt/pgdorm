from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from enum import Enum
from typing import Protocol

from pgdorm._pgdorm import auto_fk_indexes, quote_ident
from pgdorm.enums import IndexMethod, IndexOrder, OnCommit, OnDelete, UniqueNulls, _require_enum
from pgdorm.model._auto_ident import (
    auto_ck_ident,
    auto_ex_ident,
    auto_fk_ident,
    auto_ix_ident,
    auto_temporal_ident,
    auto_uq_ident,
    expr_slug,
)
from pgdorm.model._columns import Col, ColBase
from pgdorm.model._constraints import (
    Check,
    ColRefArg,
    DiscriminatedRootInfo,
    DiscriminatorSpec,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Generated,
    Index,
    IndexColArg,
    InheritanceInfo,
    PartitionBy,
    Policy,
    SetNull,
    TableConstraint,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
    _IndexOrder,
    canonical_index_order,
)
from pgdorm.model._defaults import (
    ForeignKeySpec,
    GeneratedSpec,
    LogicalForeignKeySpec,
    _FieldSpec,
)
from pgdorm.model._expr import ExprBase
from pgdorm.model._ir_specs import (
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
    TableIrSpec,
)
from pgdorm.model._rbac import validate_identifier
from pgdorm.model._types import (
    RANGE_PG_TYPE_NAMES,
    Extension,
    IndexAccessMethod,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    TypeFormLike,
    resolve_jsonb_type,
    resolve_pg_type,
)


def _enforces_fk_names(cls: SchemaTableCls) -> bool:
    return not cls.__pg_read_only__ and cls.__pg_temp_mode__ is None


def _validate_closed_world_fk(
    cls: SchemaTableCls,
    local_desc: str,
    ref_table: str,
    *,
    ref_read_only: bool,
) -> None:
    if ref_read_only and _enforces_fk_names(cls):
        raise SchemaLintError(
            f"{cls.__name__}.{local_desc}: managed tables cannot declare a physical foreign key "
            f"to read_only=True table {ref_table!r}; declare `pg.logical_fk(...)` instead."
        )


def _validate_fk_pg_type(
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
) -> bool:
    """Enforce explicit `UniqueNulls` on nullable UNIQUE constraints/indexes."""
    if nulls is not None:
        _require_enum(nulls, UniqueNulls, param="nulls")
    if not unique:
        if nulls is not None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: `nulls=` is only valid when `unique=True`."
            )
        return False
    if not guarded:
        if nullable and nulls is None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: UNIQUE on nullable column(s) must specify "
                "`nulls=pg.enums.UniqueNulls.DISTINCT` or `pg.enums.UniqueNulls.NOT_DISTINCT`."
            )
        if not nullable and nulls is not None:
            raise SchemaLintError(
                f"{owner}.{target_desc}: `nulls=` is redundant when all UNIQUE columns "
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


def _require_type_table_enum(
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
    if _enforces_fk_names(cls):
        for local_name, ref_name in zip(local_cols, ref_cols, strict=True):
            validate_fk_column_name(cls.__name__, local_name, ref_owner.__pg_table__, ref_name)
    if getattr(ref_owner, "__pg_is_type_table__", False) and len(local_cols) == 1:
        _require_type_table_enum(cls.__name__, local_cols[0], local_ref.enum_type, ref_owner)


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


def _fk_from_spec(table_name: str, col_name: str, fk: ForeignKeySpec) -> ResolvedForeignKey:
    return ResolvedForeignKey(
        name=auto_fk_ident(table_name, (col_name,), fk.ref_table, (fk.ref_column,)),
        columns=(col_name,),
        ref_schema=fk.ref_schema,
        ref_table=fk.ref_table,
        ref_columns=(fk.ref_column,),
        on_delete=fk.on_delete,
        auto_index=fk.auto_index,
        deferrable=fk.deferrable,
        initially_deferred=fk.initially_deferred,
        enforced=fk.enforced,
    )


def _reject_virtual_generated_cols(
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


def _seed_one_column_inline_constraints(
    cls: SchemaTableCls,
    col: ColBase,
    columns: Mapping[str, ColBase],
    bucket: _ConstraintBucket,
) -> None:
    table_name, cls_name = cls.__pg_table__, cls.__name__
    if (len(col.pg_type) - len(col.pg_type.rstrip("[]"))) // 2 >= 2:
        register_constraint_name(
            cls_name, table_name, f"ck_{table_name}_{col.name}_ndims", bucket.seen_constraint_names
        )
    if col.unique or col.indexed:
        _reject_virtual_generated_cols(cls_name, col.name, (col.name,), columns)
    if col.fk is not None:
        rfk = _fk_from_spec(table_name, col.name, col.fk)
        if col.fk.ref_type_table is None:
            assert rfk.name is not None
            register_constraint_name(cls_name, table_name, rfk.name, bucket.seen_constraint_names)
        bucket.fks.append(rfk)
    if col.indexed:
        ix_using = IndexMethod.GIN if col.pg_type == "jsonb" else IndexMethod.BTREE
        ix_name = auto_ix_ident(table_name, (col.name,), using=str(ix_using))
        bucket.seen_index_names[ix_name] = format_index_details((col.name,), using=str(ix_using))
        bucket.indexes.append(ResolvedIndex(name=ix_name, columns=(col.name,), using=ix_using))


def _seed_column_and_inline_constraints(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    order: list[str],
    seen_constraint_names: set[bytes],
    seen_index_names: dict[str, str],
) -> _ConstraintBucket:
    bucket = _ConstraintBucket([], [], seen_constraint_names, seen_index_names)
    seen_cols: set[bytes] = set()
    for col_name in order:
        col_key = pg_ident_key(col_name)
        if col_key in seen_cols:
            raise SchemaLintError(
                f"Duplicate 63-byte PostgreSQL column name {col_name!r} on {cls.__name__!r}."
            )
        seen_cols.add(col_key)
        _seed_one_column_inline_constraints(cls, columns[col_name], columns, bucket)
    return bucket


def format_index_details(
    columns: Sequence[str],
    *,
    using: str = "btree",
    opclasses: Sequence[str | None] = (),
    include: Sequence[str] = (),
    where_sql: str | None = None,
) -> str:
    parts = [f"columns=({', '.join(columns)})", f"using={using}"]
    if any(oc is not None for oc in opclasses):
        parts.append(f"opclasses={tuple(opclasses)!r}")
    if include:
        parts.append(f"include=({', '.join(include)})")
    if where_sql is not None:
        parts.append(f"where={where_sql!r}")
    return ", ".join(parts)


def validate_unlogged_table(
    cls_name: str, *, unlogged: bool, temp: bool, partitioned: bool
) -> None:
    if unlogged and temp:
        raise SchemaLintError(f"{cls_name}: `unlogged=True` cannot be combined with `temp=True`.")
    if unlogged and partitioned:
        raise SchemaLintError(
            f"{cls_name}: `unlogged=True` cannot be combined with `pg.PartitionBy(...)` "
            "(PostgreSQL does not support UNLOGGED partitioned tables)."
        )


def resolve_self_fks(
    cls: SchemaTableCls,
    table_name: str,
    schema_name: str | None,
    columns: dict[str, ColBase],
    order: list[str],
    pk_order: tuple[str, ...],
    seen_constraint_names: set[bytes],
) -> list[ResolvedForeignKey]:
    out: list[ResolvedForeignKey] = []
    cls_name = cls.__name__
    for col_name in order:
        c = columns[col_name]
        if (sfk := c.self_fk) is None:
            continue
        if sfk.ref_column is not None:
            if sfk.ref_column not in columns:
                raise SchemaLintError(
                    f"pg.self_fk() on {cls_name}.{c.name} references unknown column "
                    f"{sfk.ref_column!r}"
                )
            ref_col = sfk.ref_column
        else:
            if len(pk_order) != 1:
                raise SchemaLintError(
                    f"pg.self_fk() on {cls_name}.{c.name} requires a single-column primary key "
                    "(or pass target_col=...)."
                )
            ref_col = pk_order[0]
        if _enforces_fk_names(cls):
            validate_fk_column_name(cls_name, c.name, table_name, ref_col)
        _validate_fk_pg_type(
            cls_name, c.name, c.pg_type, table_name, ref_col, columns[ref_col].pg_type
        )
        c.fk = ForeignKeySpec(
            ref_table=table_name,
            ref_column=ref_col,
            ref_schema=schema_name,
            on_delete=sfk.on_delete,
            auto_index=sfk.auto_index,
            deferrable=sfk.deferrable,
            initially_deferred=sfk.initially_deferred,
            enforced=sfk.enforced,
        )
        rfk = _fk_from_spec(table_name, c.name, c.fk)
        assert rfk.name is not None
        register_constraint_name(cls_name, table_name, rfk.name, seen_constraint_names)
        out.append(rfk)
    return out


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
    def _to_ir_spec(cls) -> TableIrSpec: ...


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]


def _validate_period_fk_ranges(
    cls_name: str,
    local_cols: tuple[str, ...],
    columns: dict[str, ColBase],
    fk_ref_cols: tuple[ColRefArg, ...],
) -> None:
    local_range = columns[local_cols[-1]].pg_type
    if local_range not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalForeignKey on {cls_name!r} requires a PostgreSQL range type on its "
            f"trailing local column {local_cols[-1]!r}, got {local_range!r}."
        )
    ref_range = fk_ref_cols[-1].pg_type
    if ref_range not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalForeignKey on {cls_name!r} requires a PostgreSQL range type on its "
            f"trailing referenced column {fk_ref_cols[-1].name!r}, got {ref_range!r}."
        )


def _resolve_foreign_key_constraint(
    cls: SchemaTableCls,
    constraint: ForeignKey | TemporalForeignKey,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedForeignKey:
    local_cols = tuple(resolve_ref(r) for r in constraint.local_refs)
    fk_ref_cols = constraint.ref_cols
    if not fk_ref_cols or len(local_cols) != len(fk_ref_cols):
        raise ValueError("ForeignKey requires matching non-empty local and referenced columns")
    for rc in fk_ref_cols:
        if not isinstance(rc, ColBase):
            raise TypeError(
                f"ForeignKey referenced columns must be Col descriptors, got {type(rc).__name__}"
            )
    ref_owner: TableRef = fk_ref_cols[0].owner
    if any(c.owner is not ref_owner for c in fk_ref_cols[1:]):
        raise SchemaLintError(
            f"Composite ForeignKey on {cls.__name__!r} must reference columns from a single table."
        )
    is_period = isinstance(constraint, TemporalForeignKey)
    if is_period:
        _validate_period_fk_ranges(cls.__name__, local_cols, columns, fk_ref_cols)
    ref_cols = tuple(c.name for c in fk_ref_cols)
    _reject_virtual_generated_cols(
        cls.__name__, f"ForeignKey({', '.join(local_cols)})", local_cols, columns
    )
    _reject_virtual_generated_cols(
        cls.__name__,
        f"ForeignKey({', '.join(local_cols)}) -> {ref_owner.__name__}",
        ref_cols,
        getattr(ref_owner, "__pg_columns__", {}),
    )
    _validate_closed_world_fk(
        cls,
        f"ForeignKey({', '.join(local_cols)})",
        ref_owner.__pg_table__,
        ref_read_only=bool(getattr(ref_owner, "__pg_read_only__", False)),
    )
    validate_table_fk_type_table(cls, local_cols, constraint.local_refs[0], ref_owner, ref_cols)
    for local_ref, ref_col_desc in zip(constraint.local_refs, fk_ref_cols, strict=True):
        _validate_fk_pg_type(
            cls.__name__,
            local_ref.name,
            local_ref.pg_type,
            ref_owner.__pg_table__,
            ref_col_desc.name,
            ref_col_desc.pg_type,
        )
    match constraint.on_delete:
        case SetNull(col_refs=sn_refs):
            on_del: OnDelete | None = OnDelete.SET_NULL
            on_del_cols: tuple[str, ...] = tuple(resolve_ref(r) for r in sn_refs)
        case _:
            on_del = constraint.on_delete
            on_del_cols = ()
    return ResolvedForeignKey(
        name=auto_fk_ident(cls.__pg_table__, local_cols, ref_owner.__pg_table__, ref_cols),
        columns=local_cols,
        ref_schema=ref_owner.__pg_schema__,
        ref_table=ref_owner.__pg_table__,
        ref_columns=ref_cols,
        on_delete=on_del,
        on_delete_columns=on_del_cols,
        auto_index=constraint.auto_index,
        deferrable=constraint.deferrable,
        initially_deferred=constraint.initially_deferred,
        enforced=constraint.enforced,
        period=is_period,
    )


def _resolve_index_col(
    cls: SchemaTableCls,
    item: IndexColArg,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, IndexOrder, str | None, str | None]:
    match item:
        case _IndexOrder(col_ref=ref, desc=d, nulls_first=nf, nulls_last=nl, opclass=oc):
            order = canonical_index_order(desc=d, nulls_first=nf, nulls_last=nl)
            if isinstance(ref, ExprBase):
                _reject_virtual_generated_cols(
                    cls.__name__, "Index(expr)", ref._rust.referenced_columns(), columns
                )
                sql = ref._rust.to_ddl_sql()
                return (expr_slug(sql), order, sql, oc)
            return (resolve_ref(ref), order, None, oc)
        case ExprBase():
            _reject_virtual_generated_cols(
                cls.__name__, "Index(expr)", item._rust.referenced_columns(), columns
            )
            sql = item._rust.to_ddl_sql()
            return (expr_slug(sql), IndexOrder.ASC, sql, None)
        case ColBase():
            return (resolve_ref(item), IndexOrder.ASC, None, None)
        case _:
            raise SchemaLintError(
                f"Index on table {cls.__name__!r} does not accept {type(item).__name__}; "
                "use Col, Expr, or pg.Index.asc/desc/col(...)."
            )


def _resolve_index_include(
    cls: SchemaTableCls,
    include_refs: Sequence[ColRefArg],
    key_cols: tuple[str, ...],
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> tuple[str, ...]:
    if not include_refs:
        return ()
    key_set = set(key_cols)
    seen: set[str] = set()
    out: list[str] = []
    for ref in include_refs:
        name = resolve_ref(ref)
        if name in key_set:
            raise SchemaLintError(
                f"{cls.__name__}.Index({', '.join(key_cols)}): include column {name!r} "
                "overlaps with index key columns."
            )
        if name in seen:
            raise SchemaLintError(
                f"{cls.__name__}.Index({', '.join(key_cols)}): duplicate include column {name!r}."
            )
        seen.add(name)
        out.append(name)
    _reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(key_cols)}, include=...)", out, columns
    )
    return tuple(out)


def _resolve_index_constraint(
    cls: SchemaTableCls,
    constraint: Index,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
    seen_index_names: dict[str, str],
) -> ResolvedIndex:
    resolved = [_resolve_index_col(cls, r, columns, resolve_ref) for r in constraint.col_refs]
    col_names = tuple(c for c, _, _, _ in resolved)
    _reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(col_names)})", col_names, columns
    )
    _reject_virtual_generated_cols(
        cls.__name__, f"Index({', '.join(col_names)}, where=...)", constraint.where_cols, columns
    )
    include_cols = _resolve_index_include(
        cls, constraint.include_refs, col_names, columns, resolve_ref
    )
    orders = tuple(o for _, o, _, _ in resolved)
    exprs_raw = tuple(e for _, _, e, _ in resolved)
    exprs = exprs_raw if any(e is not None for e in exprs_raw) else ()
    opclasses_raw = tuple(oc for _, _, _, oc in resolved)
    opclasses = opclasses_raw if any(oc is not None for oc in opclasses_raw) else ()
    column_orders = orders if any(orders) else ()
    using_val: IndexMethod | str = (
        constraint.using.name
        if isinstance(constraint.using, IndexAccessMethod)
        else constraint.using
    )
    final_idx_name = auto_ix_ident(
        cls.__pg_table__,
        col_names,
        column_orders,
        unique=constraint.unique,
        where_sql=constraint.where_sql,
        using=str(using_val),
        opclasses=opclasses,
    )
    details = format_index_details(
        col_names,
        using=str(using_val),
        opclasses=opclasses,
        include=include_cols,
        where_sql=constraint.where_sql,
    )
    if final_idx_name in seen_index_names:
        raise SchemaLintError(
            f"Duplicate index name {final_idx_name!r} on table {cls.__name__!r} "
            f"({cls.__pg_table__!r}): {details} collides with {seen_index_names[final_idx_name]}."
        )
    seen_index_names[final_idx_name] = details
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Index({', '.join(col_names)})",
        unique=constraint.unique,
        nullable=any(columns[c].nullable for c in col_names if c in columns),
        nulls=constraint.nulls,
        guarded=constraint.where_sql is not None,
    )
    return ResolvedIndex(
        name=final_idx_name,
        columns=col_names,
        column_orders=column_orders,
        unique=constraint.unique,
        nulls_not_distinct=nnd,
        where_sql=constraint.where_sql,
        using=using_val,
        opclasses=opclasses,
        include=include_cols,
        exprs=exprs,
        storage_params=constraint.storage_params,
    )


def _resolve_unique_constraint(
    cls: SchemaTableCls,
    constraint: Unique,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedUnique:
    ucols = tuple(resolve_ref(r) for r in constraint.col_refs)
    _reject_virtual_generated_cols(cls.__name__, f"Unique({', '.join(ucols)})", ucols, columns)
    nnd = validate_unique_nulls(
        cls.__name__,
        f"Unique({', '.join(ucols)})",
        unique=True,
        nullable=any(columns[c].nullable for c in ucols),
        nulls=constraint.nulls,
    )
    return ResolvedUnique(
        name=auto_uq_ident(cls.__pg_table__, ucols), columns=ucols, nulls_not_distinct=nnd
    )


def _resolve_temporal_unique(
    cls: SchemaTableCls,
    constraint: TemporalUnique,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedTemporal:
    names = tuple(resolve_ref(ref) for ref in constraint.col_refs)
    _reject_virtual_generated_cols(
        cls.__name__, f"TemporalUnique({', '.join(names)})", names, columns
    )
    range_pg_type = columns[names[-1]].pg_type
    if range_pg_type not in RANGE_PG_TYPE_NAMES:
        raise SchemaLintError(
            f"TemporalUnique on {cls.__name__!r} requires a PostgreSQL range type on "
            f"its trailing column {names[-1]!r}, got {range_pg_type!r}."
        )
    return ResolvedTemporal(
        name=auto_temporal_ident(cls.__pg_table__, names[:-1], names[-1], is_pk=False),
        columns=names[:-1],
        range_column=names[-1],
        is_primary_key=False,
    )


def _resolve_exclude_constraint(
    cls: SchemaTableCls,
    constraint: Exclude,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedExclude:
    resolved_els = tuple((resolve_ref(col_ref), op) for col_ref, op in constraint.elements)
    _reject_virtual_generated_cols(
        cls.__name__,
        f"Exclude({', '.join(c for c, _ in resolved_els)})",
        tuple(c for c, _ in resolved_els),
        columns,
    )
    _reject_virtual_generated_cols(
        cls.__name__,
        f"Exclude({', '.join(c for c, _ in resolved_els)}, where=...)",
        constraint.where_cols,
        columns,
    )
    using_val: IndexMethod | str = (
        constraint.using.name
        if isinstance(constraint.using, IndexAccessMethod)
        else constraint.using
    )
    ex_name = auto_ex_ident(cls.__pg_table__, str(using_val), resolved_els, constraint.where_sql)
    return ResolvedExclude(
        name=ex_name,
        using=using_val,
        elements=resolved_els,
        where_sql=constraint.where_sql,
        where_expr=constraint.where_expr,
    )


def _record_ext(exts: list[Extension], ext: Extension | None) -> None:
    if ext is not None and ext not in exts:
        exts.append(ext)


def _resolve_policy_constraint(
    cls: SchemaTableCls,
    constraint: Policy,
    seen_policy_names: set[bytes],
) -> ResolvedPolicy:
    key = pg_ident_key(constraint.name)
    if key in seen_policy_names:
        raise SchemaLintError(
            f"Duplicate policy name {constraint.name!r} on table "
            f"{cls.__name__!r} ({cls.__pg_table__!r})."
        )
    seen_policy_names.add(key)
    return ResolvedPolicy(
        name=constraint.name,
        cmd=constraint.cmd,
        permissive=constraint.permissive,
        roles=constraint.roles,
        using_sql=constraint.using_sql,
        with_check_sql=constraint.with_check_sql,
        using_expr=constraint.using_expr,
        with_check_expr=constraint.with_check_expr,
        subquery_checks=constraint.subquery_checks,
    )


def _collect_abstract_policies(
    cls: SchemaTableCls,
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    rls: bool | None,
) -> list[Sequence[Policy]]:
    sources: list[Sequence[Policy]] = []
    for base in reversed(mro[1:]):
        if (
            not issubclass(base, table_base)
            or base is table_base
            or not getattr(base, "__pg_abstract__", False)
        ):
            continue
        raw = base.__dict__.get("__policies__")
        if raw is None:
            continue
        if not isinstance(raw, classmethod):
            raise SchemaLintError(
                f"{cls.__name__}: `__policies__` must be declared as a `@classmethod`."
            )
        if rls is not False:
            sources.append(raw.__func__(cls))
    return sources


def resolve_policies(
    cls: SchemaTableCls,
    mro: tuple[type[object], ...],
    table_base: type[object],
    *,
    rls: bool | None,
) -> None:
    """Resolve declarative `pg.Policy` entries exclusively from `@classmethod def __policies__`."""
    seen_policy_names: set[bytes] = set()
    resolved: list[ResolvedPolicy] = []
    sources = _collect_abstract_policies(cls, mro, table_base, rls=rls)
    sources.append(invoke_table_hook(cls, "__policies__", cls.__policies__))
    for batch in sources:
        for item in batch:
            if not isinstance(item, Policy):
                raise TypeError(
                    f"{cls.__name__}.__policies__() items must be pg.Policy(...), "
                    f"got {type(item).__name__}"
                )
            resolved.append(_resolve_policy_constraint(cls, item, seen_policy_names))
    cls.__pg_resolved_policies__ = tuple(resolved)


class _ConstraintBucket:
    __slots__ = (
        "excludes",
        "extensions",
        "fks",
        "indexes",
        "seen_constraint_names",
        "seen_index_names",
        "temporal",
        "uniques",
    )

    def __init__(
        self,
        fks: list[ResolvedForeignKey],
        indexes: list[ResolvedIndex],
        seen_constraint_names: set[bytes],
        seen_index_names: dict[str, str],
    ) -> None:
        self.fks = fks
        self.indexes = indexes
        self.seen_constraint_names = seen_constraint_names
        self.seen_index_names = seen_index_names
        self.uniques: list[ResolvedUnique] = []
        self.temporal: list[ResolvedTemporal] = []
        self.excludes: list[ResolvedExclude] = []
        self.extensions: list[Extension] = []


def _record_exclude_exts(exts: list[Extension], constraint: Exclude) -> None:
    if isinstance(constraint.using, IndexAccessMethod):
        _record_ext(exts, constraint.using.extension)
    for op_ext in constraint.op_extensions:
        _record_ext(exts, op_ext)


def _apply_one_constraint(
    cls: SchemaTableCls,
    constraint: object,
    columns: dict[str, ColBase],
    bucket: _ConstraintBucket,
) -> None:
    def _resolve_ref(ref: ColRefArg) -> str:
        return resolve_col_ref(cls.__name__, ref, columns)

    def _reg(cname: str) -> None:
        register_constraint_name(
            cls.__name__, cls.__pg_table__, cname, bucket.seen_constraint_names
        )

    match constraint:
        case Unique():
            uq = _resolve_unique_constraint(cls, constraint, columns, _resolve_ref)
            assert uq.name is not None
            _reg(uq.name)
            bucket.uniques.append(uq)
        case Index():
            if isinstance(constraint.using, IndexAccessMethod):
                _record_ext(bucket.extensions, constraint.using.extension)
            bucket.indexes.append(
                _resolve_index_constraint(
                    cls, constraint, columns, _resolve_ref, bucket.seen_index_names
                )
            )
        case Check(expr_sql=expr_sql, enforced=enforced, expr=expr):
            chk_name = auto_ck_ident(cls.__pg_table__, expr_sql)
            _reg(chk_name)
            cls.__pg_resolved_checks__.append(
                ResolvedCheck(name=chk_name, expr_sql=expr_sql, enforced=enforced, expr=expr)
            )
        case ForeignKey() | TemporalForeignKey():
            rfk = _resolve_foreign_key_constraint(cls, constraint, columns, _resolve_ref)
            assert rfk.name is not None
            _reg(rfk.name)
            bucket.fks.append(rfk)
        case TemporalUnique():
            tc = _resolve_temporal_unique(cls, constraint, columns, _resolve_ref)
            assert tc.name is not None
            _reg(tc.name)
            bucket.temporal.append(tc)
        case Exclude():
            _record_exclude_exts(bucket.extensions, constraint)
            ex = _resolve_exclude_constraint(cls, constraint, columns, _resolve_ref)
            _reg(ex.name)
            bucket.excludes.append(ex)
        case PartitionBy():
            cls.__pg_partition_by__ = validate_partition_by(
                cls.__name__,
                cls.__pg_partition_by__,
                cls.__pg_external_partition__,
                constraint,
                columns,
            )
        case ExternalPartition():
            cls.__pg_external_partition__ = validate_external_partition(
                cls.__name__,
                cls.__pg_partition_by__,
                cls.__pg_external_partition__,
                constraint,
                columns,
            )
            _record_ext(bucket.extensions, constraint.extension)
        case Policy():
            raise SchemaLintError(
                f"{cls.__name__}: pg.Policy(...) cannot be returned from `__constraints__`; "
                "declare RLS policies inside `@classmethod def __policies__(cls) -> "
                "tuple[pg.Policy, ...]`."
            )
        case _:
            raise TypeError(f"Unsupported constraint: {constraint!r}")


def _logical_fk_from_spec(col_name: str, lfk: LogicalForeignKeySpec) -> ResolvedForeignKey:
    return ResolvedForeignKey(
        name=None,
        columns=(col_name,),
        ref_schema=lfk.ref_schema,
        ref_table=lfk.ref_table,
        ref_columns=(lfk.ref_column,),
        on_delete=OnDelete.NO_ACTION,
        auto_index=lfk.auto_index,
    )


def leftmost_indexed_cols(
    columns: Mapping[str, ColBase],
    pk_order: Sequence[str],
    uniques: Sequence[ResolvedUnique],
    indexes: Sequence[ResolvedIndex],
    *,
    temporal: Sequence[ResolvedTemporal] = (),
    fks: Sequence[ResolvedForeignKey] = (),
    btree_only_non_partial: bool = False,
) -> set[str]:
    leading: set[str] = set(pk_order[:1])
    leading.update(c.name for c in columns.values() if c.unique)
    leading.update(uq.columns[0] for uq in uniques if uq.columns)
    leading.update(tc.columns[0] if tc.columns else tc.range_column for tc in temporal)
    if btree_only_non_partial:
        leading.update(
            idx.columns[0]
            for idx in indexes
            if idx.columns and idx.where_sql is None and str(idx.using) == "btree"
        )
    else:
        leading.update(
            idx.columns[0]
            for idx in indexes
            if idx.columns and not (idx.exprs and idx.exprs[0] is not None)
        )
    leading.update(rfk.columns[0] for rfk in fks if rfk.auto_index and rfk.columns)
    return leading


def _append_logical_fk_auto_indexes(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    pk_order: tuple[str, ...],
    bucket: _ConstraintBucket,
    logical_fks: list[ResolvedForeignKey],
) -> None:
    if not logical_fks:
        return
    covered = leftmost_indexed_cols(
        columns,
        pk_order,
        bucket.uniques,
        bucket.indexes,
        btree_only_non_partial=True,
    )
    for lfk in logical_fks:
        col_name = lfk.columns[0]
        if not lfk.auto_index or col_name in covered:
            continue
        where_sql = f"{quote_ident(col_name)} IS NOT NULL" if columns[col_name].nullable else None
        idx_name = auto_ix_ident(cls.__pg_table__, (col_name,), where_sql=where_sql)
        if idx_name in bucket.seen_index_names:
            covered.add(col_name)
            continue
        bucket.seen_index_names[idx_name] = format_index_details((col_name,), where_sql=where_sql)
        bucket.indexes.append(
            ResolvedIndex(name=idx_name, columns=(col_name,), where_sql=where_sql)
        )
        covered.add(col_name)


def resolve_constraints(cls: SchemaTableCls, columns: dict[str, ColBase], order: list[str]) -> None:
    seen_constraint_names: set[bytes] = set()
    seen_index_names: dict[str, str] = {}
    bucket = _seed_column_and_inline_constraints(
        cls, columns, order, seen_constraint_names, seen_index_names
    )
    for col_name in order:
        _record_ext(bucket.extensions, columns[col_name].extension)
    for constraint in invoke_table_hook(cls, "__constraints__", cls.__constraints__):
        _apply_one_constraint(cls, constraint, columns, bucket)

    pk_order = tuple(n for n in order if columns[n].primary_key)
    bucket.fks.extend(
        resolve_self_fks(
            cls,
            cls.__pg_table__,
            cls.__pg_schema__,
            columns,
            order,
            pk_order,
            seen_constraint_names,
        )
    )
    logical_fks = [
        _logical_fk_from_spec(col_name, lfk)
        for col_name in order
        if (lfk := columns[col_name].logical_fk) is not None
    ]
    _append_logical_fk_auto_indexes(cls, columns, pk_order, bucket, logical_fks)
    cls.__pg_pk_order__ = pk_order
    cls.__pg_resolved_fks__ = tuple(bucket.fks)
    cls.__pg_logical_fks__ = tuple(logical_fks)
    cls.__pg_resolved_uniques__ = tuple(bucket.uniques)
    cls.__pg_resolved_indexes__ = tuple(bucket.indexes)
    cls.__pg_resolved_temporal__ = tuple(bucket.temporal)
    cls.__pg_resolved_excludes__ = tuple(bucket.excludes)
    cls.__pg_extensions__ = tuple(bucket.extensions)


def validate_type_table_fk(
    cls_name: str,
    field_name: str,
    resolved: ResolvedColType,
    ref_table_cls: TableRef,
    ref_column: str,
) -> tuple[str, type[Enum]]:
    """Enforce `<type_table>_id` or `<role>_<type_table>_id` naming and `Col[<Enum>]` typing."""
    validate_fk_column_name(cls_name, field_name, ref_table_cls.__pg_table__, ref_column)
    expected_enum = _require_type_table_enum(
        cls_name, field_name, resolved.enum_type, ref_table_cls
    )
    pk_cols: Mapping[str, ColBase] = getattr(ref_table_cls, "__pg_columns__", {})
    ref_pg_ty = pk_cols[ref_column].pg_type
    if resolved.explicit_int_width:
        _validate_fk_pg_type(
            cls_name,
            field_name,
            resolved.pg_type,
            ref_table_cls.__pg_table__,
            ref_column,
            ref_pg_ty,
        )
    return ref_pg_ty, expected_enum


def resolve_discriminator_pg_type(
    cls_name: str,
    field_name: str,
    resolved: ResolvedColType,
    disc_spec: DiscriminatorSpec,
) -> tuple[str, type[Enum]]:
    if resolved.nullable:
        raise SchemaLintError(f"Discriminator column {cls_name}.{field_name} cannot be nullable.")
    if resolved.pg_type == "text" or resolved.pg_type.startswith("varchar"):
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} cannot be a string type; "
            f"annotate with Col[{disc_spec.enum_type.__name__}]."
        )
    if field_name != disc_spec.ref_column:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} targeting TypeTable "
            f"{disc_spec.type_table.__name__!r} must be named {disc_spec.ref_column!r}."
        )
    if resolved.enum_type is not disc_spec.enum_type:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} must be annotated with "
            f"Col[{disc_spec.enum_type.__name__}] (from {disc_spec.type_table.__name__})."
        )
    return disc_spec.pg_type, disc_spec.enum_type


def _maybe_auto_type_table_fk[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    resolved: ResolvedColType,
    spec: _FieldSpec,
) -> _FieldSpec:
    if (
        cls.__pg_temp_mode__ is not None
        or cls.__pg_read_only__
        or spec.fk is not None
        or spec.self_fk is not None
        or spec.logical_fk is not None
        or spec.discriminator is not None
        or spec.generated is not None
        or spec.primary_key
        or not getattr(resolved.enum_type, "__pg_is_type_table__", False)
    ):
        return spec
    # typing-boundary: TypeTable subclasses satisfy TableRef at runtime
    auto_tt: TableRef = resolved.enum_type  # ty: ignore[invalid-assignment]
    return replace(
        spec,
        fk=ForeignKeySpec(
            ref_table=auto_tt.__pg_table__,
            ref_column=f"{auto_tt.__pg_table__}_id",
            ref_schema=auto_tt.__pg_schema__,
            on_delete=OnDelete.RESTRICT,
            ref_type_table=auto_tt,
        ),
    )


def _maybe_default_pk_identity[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    pg_ty: str,
    spec: _FieldSpec,
) -> _FieldSpec:
    if (
        spec.primary_key
        and not spec.partition_key
        and not spec.identity
        and cls.__pg_temp_mode__ is None
        and not cls.__pg_read_only__
        and not cls.__pg_is_type_table__
        and pg_ty == "int8"
        and field_name == f"{cls.__pg_table__}_id"
    ):
        return replace(spec, identity=True)
    return spec


def _validate_col_special_roles(
    cls_name: str, field_name: str, pg_ty: str, *, nullable: bool, spec: _FieldSpec
) -> None:
    if spec.stamp is not None and (pg_ty != "timestamptz" or nullable):
        raise SchemaLintError(
            f"{cls_name}.{field_name}: pg.{spec.stamp}_at() requires `Col[datetime]` "
            f"(timestamptz NOT NULL), got {pg_ty!r}{' NULL' if nullable else ''}."
        )
    if spec.is_public_id and (pg_ty != "uuid" or nullable):
        raise SchemaLintError(
            f"{cls_name}.{field_name}: pg.public_id() requires `Col[UUID]` "
            f"(uuid NOT NULL), got {pg_ty!r}{' NULL' if nullable else ''}."
        )


def _validate_col_fk_naming[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    resolved: ResolvedColType,
    spec: _FieldSpec,
) -> tuple[str, type[Enum] | None]:
    pg_ty, enum_ty = resolved.pg_type, resolved.enum_type
    if spec.fk is not None:
        _validate_closed_world_fk(
            cls, field_name, spec.fk.ref_table, ref_read_only=spec.fk.ref_read_only
        )
        if spec.fk.ref_type_table is not None:
            pg_ty, enum_ty = validate_type_table_fk(
                cls.__name__, field_name, resolved, spec.fk.ref_type_table, spec.fk.ref_column
            )
        elif _enforces_fk_names(cls):
            validate_fk_column_name(cls.__name__, field_name, spec.fk.ref_table, spec.fk.ref_column)
    elif spec.logical_fk is not None and _enforces_fk_names(cls):
        validate_logical_fk_column_name(
            cls.__name__, field_name, spec.logical_fk.ref_table, spec.logical_fk.ref_column
        )
    return pg_ty, enum_ty


def _validate_attached_fk_pg_type(
    cls_name: str, field_name: str, descriptor: ColBase, spec: _FieldSpec
) -> None:
    if spec.fk is not None:
        _validate_fk_pg_type(
            cls_name,
            field_name,
            descriptor.pg_type,
            spec.fk.ref_table,
            spec.fk.ref_column,
            spec.fk.ref_pg_type,
        )
    elif spec.logical_fk is not None:
        _validate_fk_pg_type(
            cls_name,
            field_name,
            descriptor.pg_type,
            spec.logical_fk.ref_table,
            spec.logical_fk.ref_column,
            spec.logical_fk.ref_pg_type,
        )


def build_and_attach_col[TableClsT: TableRef](
    cls: InheritanceTableCls[TableClsT],
    field_name: str,
    ann: TypeFormLike,
    raw_spec: _FieldSpec,
) -> tuple[ColBase, _FieldSpec]:
    """Single-source column resolution, linting, auto TypeTable FK, and descriptor attachment."""
    resolved = (
        resolve_jsonb_type(ann, col_origin=Col)
        if raw_spec.is_jsonb
        else resolve_pg_type(ann, col_origin=Col)
    )
    spec = _maybe_auto_type_table_fk(cls, resolved, raw_spec)
    pg_ty, enum_ty, py_ty = resolved.pg_type, resolved.enum_type, resolved.py_type
    spec = _maybe_default_pk_identity(cls, field_name, pg_ty, spec)
    if spec.discriminator is not None:
        if isinstance(cls.__pg_inheritance__, DiscriminatedRootInfo):
            raise SchemaLintError(
                f"{cls.__name__}: table cannot declare more than one pg.discriminator() column."
            )
        pg_ty, enum_ty = resolve_discriminator_pg_type(
            cls.__name__, field_name, resolved, spec.discriminator
        )
        py_ty = enum_ty
        cls.__pg_inheritance__ = DiscriminatedRootInfo(
            discriminator_col=field_name, discriminator_spec=spec.discriminator
        )
    else:
        pg_ty, enum_ty = _validate_col_fk_naming(cls, field_name, resolved, spec)
    _validate_col_special_roles(
        cls.__name__, field_name, pg_ty, nullable=resolved.nullable, spec=spec
    )
    if not cls.__pg_read_only__:
        validate_identifier("Column", f"{cls.__name__}.{field_name}", field_name)
        validate_unique_nulls(
            cls.__name__,
            field_name,
            unique=spec.unique,
            nullable=resolved.nullable,
            nulls=spec.nulls,
        )
    descriptor: ColBase = Col.from_resolved(
        name=field_name,
        resolved=resolved,
        owner=cls,
        spec=spec,
        pg_type=pg_ty,
        py_type=py_ty,
        enum_type=enum_ty,
    )
    _validate_attached_fk_pg_type(cls.__name__, field_name, descriptor, spec)
    setattr(cls, field_name, descriptor)
    return descriptor, spec


def all_table_indexes(cls: SchemaTableCls) -> list[ResolvedIndex]:
    """Return explicit + auto-FK indexes (from Rust `auto_fk_indexes`) for a concrete table."""
    out = list(cls.__pg_resolved_indexes__)
    if not cls.__pg_read_only__ and not cls.__pg_abstract__:
        out.extend(
            ResolvedIndex(name=name, columns=tuple(cols), where_sql=where_sql)
            for name, cols, where_sql in auto_fk_indexes(cls._to_ir_spec())
        )
    return out


def resolve_table_index_entries(cls: SchemaTableCls) -> tuple[tuple[str, str], ...]:
    """Return `(name, details)` pairs for explicit + auto-FK indexes for collision detection."""
    return tuple(
        (
            idx.name,
            format_index_details(
                idx.columns,
                using=str(idx.using),
                opclasses=idx.opclasses,
                include=idx.include,
                where_sql=idx.where_sql,
            ),
        )
        for idx in all_table_indexes(cls)
    )
