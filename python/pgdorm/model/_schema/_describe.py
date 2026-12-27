"""Human- and AI-readable schema description dataclasses emitted by `Registry.describe()`."""

from dataclasses import dataclass
from typing import Literal

from pgdorm.model._expr import Extension
from pgdorm.model._fields import ColBase
from pgdorm.model._rules import ResolvedForeignKey, Role
from pgdorm.model._schema._meta import AnyTable

type TableKind = Literal["table", "type_table"]
type EnumMemberPair = tuple[str, int]


@dataclass(frozen=True, kw_only=True, slots=True)
class ForeignKeyDescription:
    """Per-foreign-key entry in `TableDescription.foreign_keys`."""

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

    def to_markdown_line(self, source_qual: str) -> str:
        dst_qual = (
            f"{self.target_schema}.{self.target_table}" if self.target_schema else self.target_table
        )
        suffix = (
            " (logical)"
            if self.logical
            else (f" (ON DELETE {self.on_delete})" if self.on_delete else "")
        )
        return f"`{source_qual}.{self.column}` -> `{dst_qual}.{self.target_column}`{suffix}"


@dataclass(frozen=True, kw_only=True, slots=True)
class ColumnDescription:
    """Human- and AI-readable column metadata emitted by `Registry.describe()`."""

    name: str
    pg_type: str
    nullable: bool
    primary_key: bool = False
    unique: bool = False
    secret: bool = False
    immutable: bool = False
    server_managed: bool = False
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
            "enum_values": [[k, v] for k, v in self.enum_values],
            "comment": self.comment,
        }

    def to_markdown_line(self) -> str:
        tags: list[str] = [f"`{self.pg_type}`"]
        if self.primary_key:
            tags.append("pk")
        if self.unique:
            tags.append("unique")
        if self.nullable:
            tags.append("nullable")
        if self.secret:
            tags.append("secret")
        if self.generated is not None:
            tags.append(f"generated/{self.generated}, read-only")
        if self.fk_target is not None:
            tags.append(f"fk -> `{self.fk_target}`")
        if self.enum_values:
            vals = ", ".join(f"`{k}={v}`" for k, v in self.enum_values)
            tags.append(f"values: {vals}")
        line = f"- **{self.name}** ({', '.join(tags)})"
        if self.comment:
            line += f" — {self.comment}"
        return line


@dataclass(frozen=True, kw_only=True, slots=True)
class TableDescription:
    """Human- and AI-readable table metadata emitted by `Registry.describe()`."""

    schema: str | None
    table_name: str
    class_name: str
    kind: TableKind = "table"
    read_only: bool = False
    comment: str | None = None
    columns: tuple[ColumnDescription, ...] = ()
    foreign_keys: tuple[ForeignKeyDescription, ...] = ()
    enum_values: tuple[EnumMemberPair, ...] = ()

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.table_name}" if self.schema else self.table_name

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": self.schema,
            "table_name": self.table_name,
            "qualified_name": self.qualified_name,
            "class_name": self.class_name,
            "kind": self.kind,
            "read_only": self.read_only,
            "comment": self.comment,
            "columns": [c.to_dict() for c in self.columns],
            "foreign_keys": [fk.to_dict() for fk in self.foreign_keys],
            "enum_values": [[k, v] for k, v in self.enum_values],
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class SchemaDescription:
    """Structured & Markdown summary returned by `Registry.describe()`."""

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
        lines: list[str] = [f"Schemas: {', '.join(f'`{s}`' for s in self.schemas)}"]
        if self.roles:
            lines.append(f"Roles: {', '.join(f'`{r}`' for r in self.roles)}")
        if self.extensions:
            lines.append(f"Extensions: {', '.join(f'`{e}`' for e in self.extensions)}")
        for tbl in self.tables:
            badge = (
                " [type-table]"
                if tbl.kind == "type_table"
                else (" [read-only]" if tbl.read_only else "")
            )
            lines.append("")
            lines.append(f"## {tbl.qualified_name} (`{tbl.class_name}`){badge}")
            if tbl.comment:
                lines.append(tbl.comment)
            lines.extend(col.to_markdown_line() for col in tbl.columns)
            lines.extend(
                f"- fk: {fk.to_markdown_line(tbl.qualified_name)}" for fk in tbl.foreign_keys
            )
        return "\n".join(lines)


def _describe_column(c: ColBase) -> ColumnDescription:
    fk_target: str | None = None
    if c.fk is not None:
        fk_target = f"{c.fk.ref_schema}.{c.fk.ref_table}" if c.fk.ref_schema else c.fk.ref_table
    enum_vals: tuple[EnumMemberPair, ...] = ()
    if c.enum_type is not None and getattr(c.enum_type, "__pg_is_type_table__", False):
        enum_vals = tuple((m.name, int(m.value)) for m in c.enum_type)
    gen_mode: Literal["virtual", "stored"] | None = None
    if c.generated is not None:
        gen_mode = "stored" if c.generated.mode.value == "stored" else "virtual"
    return ColumnDescription(
        name=c.name,
        pg_type=c.pg_type,
        nullable=c.nullable,
        primary_key=c.primary_key,
        unique=c.unique,
        secret=c.secret,
        immutable=c.immutable,
        server_managed=c.server_managed,
        generated=gen_mode,
        fk_target=fk_target,
        enum_values=enum_vals,
        comment=c.comment,
    )


def _describe_table_fks(tbl: AnyTable) -> tuple[ForeignKeyDescription, ...]:
    out: list[ForeignKeyDescription] = []
    resolved_fks: tuple[ResolvedForeignKey, ...] = getattr(tbl, "__pg_resolved_fks__", ())
    for fk in resolved_fks:
        on_del = fk.on_delete.value.upper().replace("_", " ")
        out.append(
            ForeignKeyDescription(
                column=",".join(fk.columns),
                target_schema=fk.ref_schema,
                target_table=fk.ref_table,
                target_column=",".join(fk.ref_columns),
                on_delete=on_del,
                logical=False,
            )
        )
    logical_fks: tuple[ResolvedForeignKey, ...] = getattr(tbl, "__pg_logical_fks__", ())
    for lfk in logical_fks:
        out.append(
            ForeignKeyDescription(
                column=",".join(lfk.columns),
                target_schema=lfk.ref_schema,
                target_table=lfk.ref_table,
                target_column=",".join(lfk.ref_columns),
                on_delete=None,
                logical=True,
            )
        )
    return tuple(out)


def _describe_table(tbl: AnyTable, *, exclude_secret: bool) -> TableDescription:
    is_tt = bool(getattr(tbl, "__pg_is_type_table__", False))
    cols: dict[str, ColBase] = getattr(tbl, "__pg_columns__", {})
    col_descs = tuple(
        _describe_column(cols[cname])
        for cname in getattr(tbl, "__pg_column_order__", ())
        if not (exclude_secret and cols[cname].secret)
    )
    enum_vals: tuple[EnumMemberPair, ...] = (
        tuple((m.name, int(m.value)) for m in tbl) if is_tt else ()  # ty: ignore[not-iterable]
    )
    return TableDescription(
        schema=getattr(tbl, "__pg_schema__", None),
        table_name=str(tbl.__pg_table__),
        class_name=tbl.__name__,
        kind="type_table" if is_tt else "table",
        read_only=bool(getattr(tbl, "__pg_read_only__", False)),
        comment=getattr(tbl, "__pg_comment__", None),
        columns=col_descs,
        foreign_keys=_describe_table_fks(tbl),
        enum_values=enum_vals,
    )


def describe_tables(
    tables: tuple[AnyTable, ...],
    roles: tuple[Role, ...],
    extensions: tuple[Extension, ...],
    *,
    exclude_secret: bool,
) -> SchemaDescription:
    schemas: list[str] = []
    for tbl in tables:
        schema = getattr(tbl, "__pg_schema__", None)
        if schema and schema not in schemas:
            schemas.append(schema)
    return SchemaDescription(
        tables=tuple(_describe_table(t, exclude_secret=exclude_secret) for t in tables),
        schemas=tuple(schemas),
        roles=tuple(r.name for r in roles),
        extensions=tuple(e.name for e in extensions),
    )


__all__ = [
    "ColumnDescription",
    "EnumMemberPair",
    "ForeignKeyDescription",
    "SchemaDescription",
    "TableDescription",
    "TableKind",
    "describe_tables",
]
