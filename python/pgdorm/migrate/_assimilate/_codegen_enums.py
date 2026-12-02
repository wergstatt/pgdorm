from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption_models import (
    assimilate_table_name,
    is_builtin_class_name,
)
from pgdorm.migrate._assimilate._audit_models import SNAKE_RE
from pgdorm.migrate._assimilate._codegen_project import snake_to_pascal
from pgdorm.migrate._assimilate._codegen_types import render_type_table_enum
from pgdorm.migrate._catalog import SchemaSnapshot, normalize_pg_type
from pgdorm.model import SchemaLintError


@dataclass(frozen=True, kw_only=True, slots=True)
class AssimilatedEnumInfo:
    """Resolved `pg.TypeTable` + `IntEnum` metadata for an assimilated PostgreSQL `ENUM`."""

    enum_name: str
    table_name: str
    cls_name: str
    enum_cls_name: str
    pk_col_name: str


def validate_bind_table_names(snapshot: SchemaSnapshot, ignore_tables: frozenset[str]) -> None:
    """Reject mixed-case or builtin-colliding table names in `mode='bind'`."""
    for src in sorted(snapshot.tables):
        if src in ignore_tables:
            continue
        if not SNAKE_RE.match(src):
            raise SchemaLintError(
                f"Table {src!r} cannot be scaffolded in mode='bind' because it is not "
                "lowercase snake_case. Use mode='assimilate' (AdoptionMap renames it) "
                f"or exclude it via ignore_tables={{'{src}'}}."
            )
        if is_builtin_class_name(src):
            cls_name = snake_to_pascal(src)
            raise SchemaLintError(
                f"Table {src!r} cannot be scaffolded in mode='bind' because its model class "
                f"{cls_name!r} shadows a Python builtin. Use mode='assimilate' (maps to "
                f"{src + '_record'!r}) or exclude it via ignore_tables={{'{src}'}}."
            )


def collect_referenced_enums(
    snapshot: SchemaSnapshot,
    ignore_tables: frozenset[str],
    enum_types: Mapping[str, Sequence[str]],
) -> frozendict[str, tuple[str, ...]]:
    """Filter `enum_types` to PG enums actually referenced by non-ignored table columns."""
    if not enum_types:
        return frozendict()
    used_types = {
        normalize_pg_type(col.pg_type).removesuffix("[]")
        for tname, tbl in snapshot.tables.items()
        if tname not in ignore_tables
        for col in tbl.columns
    }
    return frozendict(
        {
            name: tuple(labels)
            for name, labels in sorted(enum_types.items())
            if normalize_pg_type(name) in used_types
        }
    )


def render_assimilated_enums(
    enum_types: Mapping[str, Sequence[str]],
    existing_targets: set[str],
    imports: set[str],
    warnings: list[str],
    blocks: list[str],
) -> tuple[dict[str, AssimilatedEnumInfo], tuple[str, ...]]:
    """Emit `IntEnum` + `pg.TypeTable` blocks for assimilated PG enums."""
    info_by_enum: dict[str, AssimilatedEnumInfo] = {}
    emitted_cls_names: list[str] = []
    used = set(existing_targets)
    for enum_name, labels in sorted(enum_types.items()):
        base_target = assimilate_table_name(enum_name, as_type_table=True)
        target = base_target
        suffix = 2
        while target in used:
            target = f"{base_target.removesuffix('_type')}_{suffix}_type"
            suffix += 1
        used.add(target)
        cls_name = snake_to_pascal(target)
        pk_col = f"{target}_id"
        rows = tuple((str(i), lbl) for i, lbl in enumerate(labels, start=1))
        enum_cls, enum_block, codes_arg, pk_py = render_type_table_enum(
            cls_name, "integer", rows, imports, warnings, enum_name
        )
        blocks.append(enum_block)
        header_kwargs = [f"enum={enum_cls}"]
        if codes_arg is not None:
            header_kwargs.append(codes_arg)
        blocks.append(
            "\n".join(
                [
                    f"class {cls_name}(pg.TypeTable, {', '.join(header_kwargs)}):",
                    f"    {pk_col}: pg.Col[{pk_py}] = pg.pk()",
                    "    code: pg.Col[str] = pg.col(unique=True)",
                ]
            )
        )
        info_by_enum[normalize_pg_type(enum_name)] = AssimilatedEnumInfo(
            enum_name=enum_name,
            table_name=target,
            cls_name=cls_name,
            enum_cls_name=enum_cls,
            pk_col_name=pk_col,
        )
        emitted_cls_names.append(cls_name)
    return info_by_enum, tuple(emitted_cls_names)
