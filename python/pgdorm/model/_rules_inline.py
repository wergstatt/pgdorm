from collections.abc import Callable, Sequence
from typing import Protocol

from pgdorm._pgdorm import is_pg_keyword, is_valid_pgdorm_ident
from pgdorm.enums import OnCommit, UniqueNulls, _require_enum
from pgdorm.model._auto_ident import auto_fk_ident, auto_ix_ident
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    ForeignKeySpec,
    Generated,
    GeneratedSpec,
    PartitionBy,
    ResolvedForeignKey,
    ResolvedIndex,
)
from pgdorm.model._types import SchemaLintError, TableRef


class _HookOwner(Protocol):
    __name__: str


class FkNamingOwner(Protocol):
    __name__: str
    __pg_read_only__: bool
    __pg_temp_mode__: OnCommit | None


def enforces_fk_names(cls: FkNamingOwner) -> bool:
    """Read-only and temp tables mirror external or staging shapes whose names pgdorm can't own."""
    return not cls.__pg_read_only__ and cls.__pg_temp_mode__ is None


def validate_identifier(kind: str, owner: str, name: str) -> None:
    """Enforce lowercase snake_case and forbid PostgreSQL 18 R/T/C keywords."""
    if is_pg_keyword(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) cannot use PostgreSQL keyword {name!r}."
        )
    if not is_valid_pgdorm_ident(name):
        raise SchemaLintError(
            f"{kind} {owner!r} ({name!r}) must be lowercase snake_case (`^[a-z][a-z0-9_]*$`)."
        )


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
    if guarded:
        return nulls is UniqueNulls.NOT_DISTINCT
    if nullable and nulls is None:
        raise SchemaLintError(
            f"{owner}.{target_desc}: UNIQUE on nullable column(s) must specify "
            "`nulls=pg.enums.UniqueNulls.DISTINCT` or `pg.enums.UniqueNulls.NOT_DISTINCT`."
        )
    if not nullable and nulls is not None:
        raise SchemaLintError(
            f"{owner}.{target_desc}: `nulls=` is redundant when all UNIQUE columns are NOT NULL."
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


def validate_table_fk_type_table(
    cls: FkNamingOwner,
    local_cols: tuple[str, ...],
    local_ref: ColBase,
    ref_owner: TableRef,
    ref_cols: tuple[str, ...],
) -> None:
    cls_name = cls.__name__
    for local_name, ref_name in zip(local_cols, ref_cols, strict=True):
        if enforces_fk_names(cls):
            validate_fk_column_name(cls_name, local_name, ref_owner.__pg_table__, ref_name)
    if not getattr(ref_owner, "__pg_is_type_table__", False) or len(local_cols) != 1:
        return
    local_name = local_cols[0]
    expected_enum = getattr(ref_owner, "__pg_type_enum__", None)
    if local_ref.enum_type is not expected_enum:
        enum_name = expected_enum.__name__ if expected_enum is not None else "Enum"
        raise SchemaLintError(
            f"{cls_name}.{local_name}: foreign key to TypeTable {ref_owner.__name__!r} "
            f"must be annotated with Col[{enum_name}] (or Col[{enum_name} | None])."
        )


def invoke_table_hook[R](
    cls: _HookOwner, hook_name: str, call: Callable[[], Sequence[R]]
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


def resolve_generated_columns(
    cls_name: str,
    raw_items: Sequence[Generated],
    columns: dict[str, ColBase],
) -> None:
    seen_gen: set[str] = set()
    for item in raw_items:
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
        col_desc.generated = GeneratedSpec(expr_sql=item.expr_sql, stored=col_desc.generated.stored)
    for col_desc in columns.values():
        if col_desc.generated is not None and not col_desc.generated.expr_sql:
            raise SchemaLintError(
                f"{cls_name}.{col_desc.name} is declared with `pg.generated(...)` but has no "
                "entry in `@classmethod def __generated__(cls)`."
            )


def validate_partition_by(
    cls_name: str,
    existing: PartitionBy | None,
    constraint: PartitionBy,
    columns: dict[str, ColBase],
) -> PartitionBy:
    if existing is not None:
        raise SchemaLintError(f"{cls_name}: duplicate PartitionBy in __constraints__.")
    for pcol in constraint.columns:
        if pcol not in columns:
            raise SchemaLintError(f"PartitionBy on {cls_name!r} references unknown column {pcol!r}")
    return constraint


def register_constraint_name(cls_name: str, table_name: str, cname: str, seen: set[str]) -> None:
    if cname in seen:
        raise SchemaLintError(
            f"Duplicate constraint name {cname!r} on table {cls_name!r} ({table_name!r})."
        )
    seen.add(cname)


def collect_inline_fks(
    table_name: str, columns: dict[str, ColBase], order: list[str]
) -> list[ResolvedForeignKey]:
    return [
        ResolvedForeignKey(
            name=auto_fk_ident(table_name, (c.name,), c.fk.ref_table, (c.fk.ref_column,)),
            columns=(c.name,),
            ref_schema=c.fk.ref_schema,
            ref_table=c.fk.ref_table,
            ref_columns=(c.fk.ref_column,),
            on_delete=c.fk.on_delete,
            auto_index=c.fk.auto_index,
            deferrable=c.fk.deferrable,
            initially_deferred=c.fk.initially_deferred,
            enforced=c.fk.enforced,
        )
        for col_name in order
        if (c := columns[col_name]).fk is not None
    ]


def collect_inline_col_constraints(
    table_name: str,
    columns: dict[str, ColBase],
    order: list[str],
    seen_index_names: set[str],
) -> list[ResolvedIndex]:
    indexes: list[ResolvedIndex] = []
    for col_name in order:
        c = columns[col_name]
        if c.indexed:
            ix_name = auto_ix_ident(table_name, (c.name,))
            seen_index_names.add(ix_name)
            indexes.append(ResolvedIndex(name=ix_name, columns=(c.name,)))
    return indexes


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
    cls: FkNamingOwner,
    table_name: str,
    schema_name: str | None,
    columns: dict[str, ColBase],
    order: list[str],
    pk_order: tuple[str, ...],
    seen_constraint_names: set[str],
) -> list[ResolvedForeignKey]:
    out: list[ResolvedForeignKey] = []
    cls_name = cls.__name__
    for col_name in order:
        c = columns[col_name]
        sfk = c.self_fk
        if sfk is None:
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
        fk_name = auto_fk_ident(table_name, (c.name,), table_name, (ref_col,))
        register_constraint_name(cls_name, table_name, fk_name, seen_constraint_names)
        out.append(
            ResolvedForeignKey(
                name=fk_name,
                columns=(c.name,),
                ref_schema=schema_name,
                ref_table=table_name,
                ref_columns=(ref_col,),
                on_delete=sfk.on_delete,
                auto_index=sfk.auto_index,
                deferrable=sfk.deferrable,
                initially_deferred=sfk.initially_deferred,
                enforced=sfk.enforced,
            )
        )
    return out
