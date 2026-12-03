from pgdorm.model._auto_ident import auto_ck_ident, auto_fk_ident, auto_ix_ident
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    ForeignKeySpec,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
)
from pgdorm.model._types import SchemaLintError


def register_constraint_name(cls_name: str, table_name: str, cname: str, seen: set[str]) -> None:
    if cname in seen:
        raise SchemaLintError(
            f"Duplicate constraint name {cname!r} on table {cls_name!r} ({table_name!r})."
        )
    seen.add(cname)


def collect_inline_col_constraints(
    cls_name: str,
    table_name: str,
    columns: dict[str, ColBase],
    order: list[str],
    checks_out: list[ResolvedCheck],
    seen_constraint_names: set[str],
    seen_index_names: set[str],
) -> list[ResolvedIndex]:
    indexes: list[ResolvedIndex] = []
    for col_name in order:
        c = columns[col_name]
        if c.indexed:
            ix_name = auto_ix_ident(table_name, (c.name,))
            seen_index_names.add(ix_name)
            indexes.append(ResolvedIndex(name=ix_name, columns=(c.name,)))
        if c.check_sql is not None:
            ck_name = auto_ck_ident(table_name, c.check_sql)
            register_constraint_name(cls_name, table_name, ck_name, seen_constraint_names)
            checks_out.append(ResolvedCheck(name=ck_name, expr_sql=c.check_sql))
    return indexes


def resolve_self_fks(
    cls_name: str,
    table_name: str,
    schema_name: str | None,
    columns: dict[str, ColBase],
    order: list[str],
    pk_order: tuple[str, ...],
    seen_constraint_names: set[str],
) -> list[ResolvedForeignKey]:
    out: list[ResolvedForeignKey] = []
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
        c.fk = ForeignKeySpec(
            ref_table=table_name,
            ref_column=ref_col,
            ref_schema=schema_name,
            on_delete=sfk.on_delete,
            auto_index=sfk.auto_index,
            deferrable=sfk.deferrable,
            initially_deferred=sfk.initially_deferred,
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
            )
        )
    return out
