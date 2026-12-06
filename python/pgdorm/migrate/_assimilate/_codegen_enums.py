from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pgdorm.migrate._assimilate._adoption_models import assimilate_table_name
from pgdorm.migrate._assimilate._codegen_project import snake_to_pascal
from pgdorm.migrate._assimilate._codegen_types import render_type_table_block
from pgdorm.migrate._catalog import SchemaSnapshot, normalize_pg_type


@dataclass(frozen=True, kw_only=True, slots=True)
class AssimilatedEnumInfo:
    """Resolved `pg.TypeTable` + `IntEnum` metadata for an assimilated PostgreSQL `ENUM`."""

    enum_name: str
    table_name: str
    cls_name: str
    enum_cls_name: str
    pk_col_name: str


def _matches_used_type(name: str, schema: str, used_types: set[str]) -> bool:
    norm = normalize_pg_type(name)
    if norm in used_types:
        return True
    if "." not in norm and f"{schema}.{norm}" in used_types:
        return True
    return "." in norm and norm.rsplit(".", 1)[-1] in used_types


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
            if _matches_used_type(name, snapshot.schema, used_types)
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
    used = set(existing_targets) | {normalize_pg_type(n).rsplit(".", 1)[-1] for n in enum_types}
    for enum_name, labels in sorted(enum_types.items()):
        short_name = enum_name.rsplit(".", 1)[-1]
        base_target = assimilate_table_name(short_name, as_type_table=True)
        target = base_target
        suffix = 2
        while target in used:
            target = f"{base_target.removesuffix('_type')}_{suffix}_type"
            suffix += 1
        used.add(target)
        cls_name = snake_to_pascal(target)
        pk_col = f"{target}_id"
        rows = tuple((str(i), lbl) for i, lbl in enumerate(labels, start=1))
        blocks.append(render_type_table_block(cls_name, rows, warnings, enum_name))
        info = AssimilatedEnumInfo(
            enum_name=enum_name,
            table_name=target,
            cls_name=cls_name,
            enum_cls_name=cls_name,
            pk_col_name=pk_col,
        )
        norm_name = normalize_pg_type(enum_name)
        info_by_enum[norm_name] = info
        if "." in norm_name:
            info_by_enum.setdefault(norm_name.rsplit(".", 1)[-1], info)
        emitted_cls_names.append(cls_name)
    return info_by_enum, tuple(emitted_cls_names)
