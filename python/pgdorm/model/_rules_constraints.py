"""Constraint, foreign key, and RLS policy resolution coordinator."""

from collections.abc import Callable, Sequence

from pgdorm.enums import IndexMethod, OnDelete
from pgdorm.model._auto_ident import (
    auto_ck_ident,
    auto_fk_ident,
    auto_ix_ident,
    auto_uq_ident,
)
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    ColRefArg,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    PartitionBy,
    Policy,
    SetNull,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
)
from pgdorm.model._defaults import ForeignKeySpec, LogicalForeignKeySpec
from pgdorm.model._ir_specs import (
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedPolicy,
    ResolvedTemporal,
    ResolvedUnique,
)
from pgdorm.model._rbac import validate_identifier
from pgdorm.model._rules_columns import (
    InheritanceTableCls,
    SchemaTableCls,
    build_and_attach_col,
    enforces_fk_names,
    invoke_table_hook,
    pg_ident_key,
    register_constraint_name,
    reject_virtual_generated_cols,
    resolve_col_ref,
    resolve_discriminator_pg_type,
    resolve_generated,
    validate_closed_world_fk,
    validate_external_partition,
    validate_fk_column_name,
    validate_fk_pg_type,
    validate_partition_by,
    validate_table_fk_type_table,
    validate_type_table_fk,
    validate_unique_nulls,
    validate_unlogged_table,
)
from pgdorm.model._rules_indexes import (
    all_table_indexes,
    append_logical_fk_auto_indexes,
    format_index_details,
    leftmost_indexed_cols,
    resolve_exclude_constraint,
    resolve_index_constraint,
    resolve_table_index_entries,
    resolve_temporal_unique,
)
from pgdorm.model._types import (
    RANGE_PG_TYPE_NAMES,
    Extension,
    IndexAccessMethod,
    SchemaLintError,
    TableRef,
)

__all__ = [
    "InheritanceTableCls",
    "SchemaTableCls",
    "all_table_indexes",
    "build_and_attach_col",
    "leftmost_indexed_cols",
    "pg_ident_key",
    "resolve_constraints",
    "resolve_discriminator_pg_type",
    "resolve_generated",
    "resolve_policies",
    "resolve_table_index_entries",
    "validate_fk_column_name",
    "validate_identifier",
    "validate_type_table_fk",
    "validate_unique_nulls",
    "validate_unlogged_table",
]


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


def _seed_one_column_inline_constraints(
    cls: SchemaTableCls,
    col: ColBase,
    columns: dict[str, ColBase],
    bucket: _ConstraintBucket,
) -> None:
    table_name, cls_name = cls.__pg_table__, cls.__name__
    if (len(col.pg_type) - len(col.pg_type.rstrip("[]"))) // 2 >= 2:
        register_constraint_name(
            cls_name, table_name, f"ck_{table_name}_{col.name}_ndims", bucket.seen_constraint_names
        )
    if col.unique or col.indexed:
        reject_virtual_generated_cols(cls_name, col.name, (col.name,), columns)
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
        if enforces_fk_names(cls):
            validate_fk_column_name(cls_name, c.name, table_name, ref_col)
        validate_fk_pg_type(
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
    reject_virtual_generated_cols(
        cls.__name__, f"ForeignKey({', '.join(local_cols)})", local_cols, columns
    )
    reject_virtual_generated_cols(
        cls.__name__,
        f"ForeignKey({', '.join(local_cols)}) -> {ref_owner.__name__}",
        ref_cols,
        getattr(ref_owner, "__pg_columns__", {}),
    )
    validate_closed_world_fk(
        cls,
        f"ForeignKey({', '.join(local_cols)})",
        ref_owner.__pg_table__,
        ref_read_only=bool(getattr(ref_owner, "__pg_read_only__", False)),
    )
    validate_table_fk_type_table(cls, local_cols, constraint.local_refs[0], ref_owner, ref_cols)
    for local_ref, ref_col_desc in zip(constraint.local_refs, fk_ref_cols, strict=True):
        validate_fk_pg_type(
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


def _resolve_unique_constraint(
    cls: SchemaTableCls,
    constraint: Unique,
    columns: dict[str, ColBase],
    resolve_ref: Callable[[ColRefArg], str],
) -> ResolvedUnique:
    ucols = tuple(resolve_ref(r) for r in constraint.col_refs)
    reject_virtual_generated_cols(cls.__name__, f"Unique({', '.join(ucols)})", ucols, columns)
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
                resolve_index_constraint(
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
            tc = resolve_temporal_unique(cls, constraint, columns, _resolve_ref)
            assert tc.name is not None
            _reg(tc.name)
            bucket.temporal.append(tc)
        case Exclude():
            _record_exclude_exts(bucket.extensions, constraint)
            ex = resolve_exclude_constraint(cls, constraint, columns, _resolve_ref)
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
    append_logical_fk_auto_indexes(
        cls,
        columns,
        pk_order,
        bucket.uniques,
        bucket.indexes,
        bucket.seen_index_names,
        logical_fks,
    )
    cls.__pg_pk_order__ = pk_order
    cls.__pg_resolved_fks__ = tuple(bucket.fks)
    cls.__pg_logical_fks__ = tuple(logical_fks)
    cls.__pg_resolved_uniques__ = tuple(bucket.uniques)
    cls.__pg_resolved_indexes__ = tuple(bucket.indexes)
    cls.__pg_resolved_temporal__ = tuple(bucket.temporal)
    cls.__pg_resolved_excludes__ = tuple(bucket.excludes)
    cls.__pg_extensions__ = tuple(bucket.extensions)
