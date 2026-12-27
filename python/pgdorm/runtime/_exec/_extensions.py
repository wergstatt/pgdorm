"""Registry/Table target unpacking and PostgreSQL extension spec merging."""

from collections.abc import Sequence

from pgdorm.model import (
    AnyTable,
    Extension,
    FrozenRegistry,
    Registry,
    SchemaLintError,
    Table,
    TypeTable,
)


def _extract_item_tables(item: object, method_name: str) -> Sequence[AnyTable]:
    if isinstance(item, list):
        raise TypeError(
            f"{method_name}() does not accept a bare list; unpack with *{method_name}(*tables) "
            "or pass a pg.Registry"
        )
    if isinstance(item, (Registry, FrozenRegistry)):
        return item.tables
    if isinstance(item, type) and issubclass(item, (Table, TypeTable)):
        return (item,)
    raise TypeError(f"{method_name}() expects Table classes or Registry instances, got {item!r}")


def unpack_schema_targets(
    targets: Sequence[object],
    *,
    method_name: str,
) -> tuple[AnyTable, ...]:
    """Flatten Table classes and Registry/FrozenRegistry instances while rejecting bare lists."""
    out: list[AnyTable] = []
    seen: set[AnyTable] = set()
    for item in targets:
        for tbl in _extract_item_tables(item, method_name):
            if tbl not in seen:
                seen.add(tbl)
                out.append(tbl)
    return tuple(out)


def extract_registry_extensions(targets: Sequence[object]) -> tuple[Extension, ...]:
    """Collect and deduplicate explicit pg.Extension declarations across Registry targets."""
    by_name: dict[str, Extension] = {}
    for item in targets:
        if not isinstance(item, (Registry, FrozenRegistry)):
            continue
        for ext in getattr(item, "extensions", ()):
            existing = by_name.get(ext.name)
            if existing is None:
                by_name[ext.name] = ext
            elif existing != ext:
                raise SchemaLintError(
                    f"Conflicting pg.Extension definitions for {ext.name!r}: "
                    f"{existing!r} vs {ext!r}"
                )
    return tuple(by_name.values())


def merge_extension_specs(
    explicit: Sequence[Extension],
    auto: Sequence[Extension],
) -> tuple[Extension, ...]:
    """Merge explicit Registry extensions with auto-detected table extensions."""
    by_name: dict[str, Extension] = {}
    for ext in explicit:
        prev = by_name.get(ext.name)
        if prev is not None and prev != ext:
            raise SchemaLintError(
                f"Conflicting pg.Extension definitions for {ext.name!r}: {prev!r} vs {ext!r}"
            )
        by_name[ext.name] = ext
    for ext in auto:
        prev = by_name.get(ext.name)
        if prev is None:
            by_name[ext.name] = ext
        elif prev == ext:
            continue
        elif prev.schema is None and ext.schema is not None:
            by_name[ext.name] = ext
        elif prev.schema is not None and ext.schema is None:
            continue
        else:
            raise SchemaLintError(
                f"Conflicting pg.Extension definitions for {ext.name!r}: {prev!r} vs {ext!r}"
            )
    return tuple(by_name.values())
