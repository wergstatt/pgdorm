"""Table constraint resolution coordinator."""

from pgdorm.enums import IndexMethod
from pgdorm.model._expr import (
    Extension,
    IndexAccessMethod,
    SchemaLintError,
    auto_ck_ident,
    auto_ix_ident,
    validate_identifier,
)
from pgdorm.model._fields import (
    Check,
    ColBase,
    ColRefArg,
    Exclude,
    ExternalPartition,
    ForeignKey,
    Index,
    PartitionBy,
    Policy,
    ResolvedCheck,
    ResolvedExclude,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    TemporalForeignKey,
    TemporalUnique,
    Unique,
)
from pgdorm.model._rules._rules_col_attach import (
    build_and_attach_col,
    resolve_discriminator_pg_type,
    validate_type_table_fk,
)
from pgdorm.model._rules._rules_columns import (
    InheritanceTableCls,
    SchemaTableCls,
    invoke_table_hook,
    pg_ident_key,
    register_constraint_name,
    reject_virtual_generated_cols,
    resolve_col_ref,
    resolve_generated,
    resolve_preserved_constraints,
    validate_external_partition,
    validate_fk_column_name,
    validate_partition_by,
    validate_unique_nulls,
    validate_unlogged_table,
)
from pgdorm.model._rules._rules_fks import (
    _fk_from_spec,
    _logical_fk_from_spec,
    _resolve_foreign_key_constraint,
    _resolve_unique_constraint,
    resolve_policies,
    resolve_self_fks,
)
from pgdorm.model._rules._rules_indexes import (
    all_table_indexes,
    append_logical_fk_auto_indexes,
    format_index_details,
    leftmost_indexed_cols,
    resolve_exclude_constraint,
    resolve_index_constraint,
    resolve_table_index_entries,
    resolve_temporal_unique,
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


def _record_ext(exts: list[Extension], ext: Extension | None) -> None:
    if ext is not None and ext not in exts:
        exts.append(ext)


def _record_exclude_exts(exts: list[Extension], constraint: Exclude) -> None:
    if isinstance(constraint.using, IndexAccessMethod):
        _record_ext(exts, constraint.using.extension)
    for op_ext in constraint.op_extensions:
        _record_ext(exts, op_ext)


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
        if col.pg_type == "jsonb":
            ix_using = IndexMethod.GIN
        elif col.pg_type in ("custom:point", "custom:box"):
            ix_using = IndexMethod.GIST
        else:
            ix_using = IndexMethod.BTREE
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
    bucket.fks.extend(resolve_self_fks(cls, columns, order, pk_order, seen_constraint_names))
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
    cls.__pg_preserved_constraints__ = resolve_preserved_constraints(cls)
    cls.__pg_resolved_fks__ = tuple(bucket.fks)
    cls.__pg_logical_fks__ = tuple(logical_fks)
    cls.__pg_resolved_uniques__ = tuple(bucket.uniques)
    cls.__pg_resolved_indexes__ = tuple(bucket.indexes)
    cls.__pg_resolved_temporal__ = tuple(bucket.temporal)
    cls.__pg_resolved_excludes__ = tuple(bucket.excludes)
    cls.__pg_extensions__ = tuple(bucket.extensions)
