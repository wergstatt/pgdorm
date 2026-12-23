"""Pure-metadata semantic schema summary (`Registry.describe()`) for AI agents and tooling."""

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from pgdorm.model._expr import Extension, Role
from pgdorm.model._fields import ColBase
from pgdorm.model._schema._table import AnyTable
from pgdorm.model._schema._type_table import TypeTable

type EnumMemberPair = tuple[str, int | str]
type TableKind = Literal["table", "type_table"]


def _qual_name(schema: str | None, table_name: str) -> str:
    return f"{schema}.{table_name}" if schema else table_name


def _enum_pairs(enum_cls: type[Enum]) -> tuple[EnumMemberPair, ...]:
    return tuple((m.name, m.value if isinstance(m.value, int) else str(m.value)) for m in enum_cls)


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeyDescription:
    """Semantic foreign-key edge extracted from table metadata."""

    column: str
    target_schema: str | None
    target_table: str
    target_column: str
    on_delete: str | None = None
    logical: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "column": self.column,
            "target_schema": self.target_schema,
            "target_table": self.target_table,
            "target_column": self.target_column,
            "on_delete": self.on_delete,
            "logical": self.logical,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDescription:
    """Semantic column metadata projected without touching PostgreSQL."""

    name: str
    pg_type: str
    nullable: bool
    primary_key: bool
    unique: bool
    secret: bool
    immutable: bool
    server_managed: bool
    generated: Literal["virtual", "stored"] | None = None
    fk_target: str | None = None
    enum_values: tuple[EnumMemberPair, ...] = ()
    comment: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "pg_type": self.pg_type,
            "nullable": self.nullable,
            "primary_key": self.primary_key,
            "unique": self.unique,
            "secret": self.secret,
            "immutable": self.immutable,
            "server_managed": self.server_managed,
            "generated": self.generated,
            "fk_target": self.fk_target,
            "enum_values": [{"name": k, "value": v} for k, v in self.enum_values],
            "comment": self.comment,
        }

    def to_markdown_line(self) -> str:
        tags: list[str] = [f"`{self.pg_type}`"]
        for label, enabled in (
            ("pk", self.primary_key),
            ("unique", self.unique and not self.primary_key),
            ("nullable", self.nullable),
            ("secret", self.secret),
            ("immutable", self.immutable and not self.primary_key),
            ("server-managed", self.server_managed),
        ):
            if enabled:
                tags.append(label)
        if self.generated is not None:
            tags.append(f"generated/{self.generated}")
            tags.append("read-only")
        if self.fk_target is not None:
            tags.append(f"fk -> `{self.fk_target}`")
        if self.enum_values:
            vals = ", ".join(f"`{k}={v}`" for k, v in self.enum_values)
            tags.append(f"values: {vals}")
        suffix = f": {self.comment}" if self.comment else ""
        return f"- **{self.name}** ({', '.join(tags)}){suffix}"


@dataclass(frozen=True, kw_only=True, slots=True)
class TableDescription:
    """Semantic description of one `pg.Table` or `pg.TypeTable`."""

    schema: str | None
    table_name: str
    class_name: str
    kind: TableKind
    read_only: bool
    comment: str | None
    columns: tuple[ColumnDescription, ...]
    foreign_keys: tuple[ForeignKeyDescription, ...]
    enum_values: tuple[EnumMemberPair, ...] = ()

    @property
    def qualified_name(self) -> str:
        return _qual_name(self.schema, self.table_name)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "table_name": self.table_name,
            "class_name": self.class_name,
            "kind": self.kind,
            "read_only": self.read_only,
            "comment": self.comment,
            "columns": [c.to_dict() for c in self.columns],
            "foreign_keys": [fk.to_dict() for fk in self.foreign_keys],
            "enum_values": [{"name": k, "value": v} for k, v in self.enum_values],
        }

    def to_markdown(self) -> str:
        badges: list[str] = []
        if self.kind == "type_table":
            badges.append("type-table")
        if self.read_only:
            badges.append("read-only")
        badge_str = f" [{', '.join(badges)}]" if badges else ""
        lines = [f"## {self.qualified_name} (`{self.class_name}`){badge_str}"]
        if self.comment:
            lines.append(self.comment)
        if self.enum_values:
            vals = ", ".join(f"`{k}={v}`" for k, v in self.enum_values)
            lines.append(f"Values: {vals}")
        lines.append("### Columns")
        lines.extend(c.to_markdown_line() for c in self.columns)
        if self.foreign_keys:
            lines.append("### Foreign Keys")
            for fk in self.foreign_keys:
                target = _qual_name(fk.target_schema, fk.target_table)
                rule = f"ON DELETE {fk.on_delete}" if fk.on_delete else "logical"
                lines.append(
                    f"- `{self.qualified_name}.{fk.column}` -> "
                    f"`{target}.{fk.target_column}` ({rule})"
                )
        return "\n".join(lines)


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaDescription:
    """Deterministic, zero-DB-call semantic schema summary of a `pg.Registry`."""

    tables: tuple[TableDescription, ...]
    schemas: tuple[str, ...]
    roles: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "schemas": list(self.schemas),
            "roles": list(self.roles),
            "extensions": list(self.extensions),
            "tables": [t.to_dict() for t in self.tables],
        }

    def to_markdown(self) -> str:
        sections: list[str] = []
        header_bits = [f"Schemas: {', '.join(f'`{s}`' for s in self.schemas)}"]
        if self.roles:
            header_bits.append(f"Roles: {', '.join(f'`{r}`' for r in self.roles)}")
        if self.extensions:
            header_bits.append(f"Extensions: {', '.join(f'`{e}`' for e in self.extensions)}")
        sections.append(" | ".join(header_bits))
        sections.extend(t.to_markdown() for t in self.tables)
        return "\n\n".join(sections)


def _describe_fk(col: ColBase) -> ForeignKeyDescription | None:
    if col.fk is not None:
        on_del = (
            col.fk.on_delete.value.replace("_", " ").upper()
            if col.fk.on_delete is not None
            else None
        )
        return ForeignKeyDescription(
            column=col.name,
            target_schema=col.fk.ref_schema,
            target_table=col.fk.ref_table,
            target_column=col.fk.ref_column,
            on_delete=on_del,
            logical=False,
        )
    if col.logical_fk is not None:
        return ForeignKeyDescription(
            column=col.name,
            target_schema=col.logical_fk.ref_schema,
            target_table=col.logical_fk.ref_table,
            target_column=col.logical_fk.ref_column,
            on_delete=None,
            logical=True,
        )
    return None


def _describe_column(col: ColBase) -> tuple[ColumnDescription, ForeignKeyDescription | None]:
    fk_desc = _describe_fk(col)
    fk_target = _qual_name(fk_desc.target_schema, fk_desc.target_table) if fk_desc else None
    gen: Literal["virtual", "stored"] | None = (
        ("stored" if col.generated.stored else "virtual") if col.generated is not None else None
    )
    enums = _enum_pairs(col.enum_type) if col.enum_type is not None else ()
    desc = ColumnDescription(
        name=col.name,
        pg_type=col.pg_type.removeprefix("custom:"),
        nullable=col.nullable,
        primary_key=col.primary_key,
        unique=col.unique,
        secret=col.secret,
        immutable=col.immutable,
        server_managed=col.server_managed,
        generated=gen,
        fk_target=fk_target,
        enum_values=enums,
        comment=col.comment,
    )
    return desc, fk_desc


def _describe_table(tbl: AnyTable, *, exclude_secret: bool) -> TableDescription:
    is_type_table = issubclass(tbl, TypeTable)
    cols: list[ColumnDescription] = []
    fks: list[ForeignKeyDescription] = []
    for col_name in tbl.__pg_column_order__:
        col = tbl.__pg_columns__[col_name]
        if exclude_secret and col.secret:
            continue
        c_desc, fk_desc = _describe_column(col)
        cols.append(c_desc)
        if fk_desc is not None:
            fks.append(fk_desc)
    return TableDescription(
        schema=tbl.__pg_schema__,
        table_name=tbl.__pg_table__,
        class_name=tbl.__name__,
        kind="type_table" if is_type_table else "table",
        read_only=tbl.__pg_read_only__,
        comment=tbl.__pg_comment__,
        columns=tuple(cols),
        foreign_keys=tuple(fks),
        enum_values=_enum_pairs(tbl) if is_type_table else (),
    )


def describe_registry_tables(
    tables: Sequence[AnyTable],
    *,
    schemas: tuple[str, ...],
    roles: Sequence[Role] = (),
    extensions: Sequence[Extension] = (),
    exclude_secret: bool = False,
) -> SchemaDescription:
    """Build a deterministic `SchemaDescription` from registry metadata (zero DB calls)."""
    return SchemaDescription(
        tables=tuple(_describe_table(t, exclude_secret=exclude_secret) for t in tables),
        schemas=schemas,
        roles=tuple(r.name for r in roles),
        extensions=tuple(e.name for e in extensions),
    )
