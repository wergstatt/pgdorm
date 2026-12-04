import re
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from uuid import UUID

from pgdorm.enums import OnCommit
from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import DiscriminatorSpec, StiVariantInfo
from pgdorm.model._rules_constraints import (
    InheritanceTableCls,
    SchemaTableCls,
    resolve_constraints,
    resolve_generated,
    resolve_table_index_names,
)
from pgdorm.model._types import (
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    is_plain_int,
)

__all__ = [
    "InheritanceTableCls",
    "SchemaTableCls",
    "camel_to_snake",
    "format_sql_literal",
    "resolve_constraints",
    "resolve_discriminator_pg_type",
    "resolve_generated",
    "resolve_table_index_names",
    "resolve_type_table_seeds",
    "validate_primary_key",
    "validate_schema_set",
    "validate_table_naming",
    "validate_type_table_pk",
    "validate_variant_member",
]

_INT_PG_TYPES = frozenset({"int2", "int4", "int8"})
_VALID_TYPE_TABLE_PK_TYPES = frozenset({"int2", "int4", "int8", "uuid"})


def camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def validate_table_naming(
    cls_name: str,
    table_name: str,
    *,
    is_type_table: bool,
    temp_mode: OnCommit | None,
    read_only: bool,
) -> None:
    if read_only or temp_mode is not None:
        return
    ends_with_type = (
        cls_name.endswith("Type") or table_name.endswith("_type") or table_name == "type"
    )
    if is_type_table and not ends_with_type:
        raise SchemaLintError(
            f"TypeTable {cls_name!r} ({table_name!r}) must end with `Type` "
            f"(e.g. `{cls_name}Type` -> `{table_name}_type`) to stay disjoint from entity tables."
        )
    if not is_type_table and ends_with_type:
        raise SchemaLintError(
            f"Non-TypeTable {cls_name!r} ({table_name!r}) cannot end with `Type`/`_type`; "
            "subclass `pg.TypeTable` for enum-backed lookup tables or rename the entity table."
        )


def format_sql_literal(value: Enum | int | UUID, pg_type: str) -> str:
    raw: PgValue = value.value if isinstance(value, Enum) else value
    if pg_type in _INT_PG_TYPES:
        if not is_plain_int(
            raw
        ):  # pragma: no cover - validated upstream by resolve_type_table_seeds
            raise SchemaLintError(f"Expected integer literal for {pg_type}, got {raw!r}")
        return str(raw)
    if pg_type == "uuid":
        if not isinstance(raw, UUID):  # pragma: no cover - validated upstream
            raise SchemaLintError(f"Expected UUID literal for uuid, got {raw!r}")
        return f"'{raw}'::uuid"
    raise SchemaLintError(  # pragma: no cover - validated upstream by validate_type_table_pk
        f"Unsupported discriminator/TypeTable literal type {pg_type!r}"
    )


def _validate_seed_enum[E: Enum](
    cls_name: str, enum_cls: type[E], codes: Mapping[E, str] | None
) -> list[E]:
    raw_enum: object = enum_cls
    if not (isinstance(raw_enum, type) and issubclass(raw_enum, Enum)):
        raise SchemaLintError(f"TypeTable {cls_name!r} `enum=` must be an Enum subclass")
    members = list(enum_cls)
    if not members:
        raise SchemaLintError(
            f"TypeTable {cls_name!r} enum {enum_cls.__name__!r} must define at least one member"
        )
    vals = [m.value for m in members]
    if not (all(is_plain_int(v) for v in vals) or all(isinstance(v, UUID) for v in vals)):
        raise SchemaLintError(
            f"TypeTable {cls_name!r} enum {enum_cls.__name__!r} must use integer or UUID values "
            "(string-keyed type tables/discriminators are forbidden)."
        )
    if codes is not None:
        unknown = [k for k in codes if not isinstance(k, enum_cls)]
        if unknown:
            raise SchemaLintError(
                f"TypeTable {cls_name!r} `codes=` contains keys not in "
                f"{enum_cls.__name__}: {unknown!r}"
            )
    return members


def _resolve_member_code[E: Enum](
    cls_name: str,
    member: E,
    *,
    code_fn: Callable[[E], str] | None,
    codes: Mapping[E, str] | None,
) -> str:
    if codes is not None and member in codes:
        raw_code: object = codes[member]
    elif code_fn is not None:
        raw_code = code_fn(member)
    else:
        raw_code = member.name.lower()
    if not isinstance(raw_code, str) or not raw_code.strip():
        raise SchemaLintError(
            f"TypeTable {cls_name!r} produced empty/invalid code for {member!r}: {raw_code!r}"
        )
    return raw_code


def resolve_type_table_seeds[E: Enum](
    cls_name: str,
    enum_cls: type[E],
    *,
    code_fn: Callable[[E], str] | None,
    codes: Mapping[E, str] | None,
) -> tuple[tuple[Enum, str], ...]:
    members = _validate_seed_enum(cls_name, enum_cls, codes)
    seen_codes: set[str] = set()
    seeds: list[tuple[Enum, str]] = []
    for member in members:
        code_val = _resolve_member_code(cls_name, member, code_fn=code_fn, codes=codes)
        if code_val in seen_codes:
            raise SchemaLintError(
                f"TypeTable {cls_name!r} has duplicate seeded code {code_val!r} for {member!r}"
            )
        seen_codes.add(code_val)
        seeds.append((member, code_val))
    return tuple(seeds)


def validate_type_table_pk(
    cls_name: str, table_name: str, pk_col: ColBase, enum_cls: type[Enum]
) -> None:
    if pk_col.pg_type not in _VALID_TYPE_TABLE_PK_TYPES:
        raise SchemaLintError(
            f"TypeTable {cls_name!r} ({table_name!r}) PK {pk_col.name!r} has forbidden type "
            f"{pk_col.pg_type!r}; use int2, int4 (default), int8, or uuid."
        )
    sample = next(iter(enum_cls)).value
    if isinstance(sample, UUID) and pk_col.pg_type != "uuid":
        raise SchemaLintError(
            f"TypeTable {cls_name!r} enum {enum_cls.__name__!r} has UUID values, "
            f"so PK {pk_col.name!r} must be uuid (got {pk_col.pg_type!r})."
        )
    if is_plain_int(sample) and pk_col.pg_type not in _INT_PG_TYPES:
        raise SchemaLintError(
            f"TypeTable {cls_name!r} enum {enum_cls.__name__!r} has integer values, "
            f"so PK {pk_col.name!r} must be int2/int4/int8 (got {pk_col.pg_type!r})."
        )


def validate_type_table_fk(
    cls_name: str,
    field_name: str,
    resolved: ResolvedColType,
    ref_table_cls: TableRef,
    ref_column: str,
) -> tuple[str, type[Enum]]:
    """Enforce exact `<type_table_name>_id` naming and `Col[<Enum>]` typing on TypeTable FKs."""
    if field_name != ref_column:
        raise SchemaLintError(
            f"{cls_name}.{field_name}: foreign key to TypeTable {ref_table_cls.__name__!r} "
            f"must be named {ref_column!r}."
        )
    expected_enum: type[Enum] | None = getattr(ref_table_cls, "__pg_type_enum__", None)
    assert expected_enum is not None
    if resolved.enum_type is not expected_enum:
        raise SchemaLintError(
            f"{cls_name}.{field_name}: foreign key to TypeTable {ref_table_cls.__name__!r} "
            f"must be annotated with Col[{expected_enum.__name__}] "
            f"(or Col[{expected_enum.__name__} | None])."
        )
    pk_cols: Mapping[str, ColBase] = getattr(ref_table_cls, "__pg_columns__", {})
    return pk_cols[ref_column].pg_type, expected_enum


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


def validate_variant_member(
    cls_name: str,
    variant: Enum | PgValue,
    disc_spec: DiscriminatorSpec,
    existing_variants: Mapping[Enum, TableRef],
) -> Enum:
    expected_enum = disc_spec.enum_type
    if not isinstance(variant, expected_enum):
        raise SchemaLintError(
            f"{cls_name}(variant={variant!r}) must be a member of {expected_enum.__name__} "
            f"(from {disc_spec.type_table.__name__}); raw strings/ints are forbidden."
        )
    if variant in existing_variants:
        other = existing_variants[variant]
        raise SchemaLintError(
            f"Duplicate variant {variant!r} on {cls_name!r}; already registered by "
            f"{other.__name__!r}."
        )
    return variant


def validate_primary_key(
    cls: SchemaTableCls, columns: dict[str, ColBase], order: list[str]
) -> None:
    if any(tc.is_primary_key for tc in cls.__pg_resolved_temporal__):
        return
    expected_pk = f"{cls.__pg_table__}_id"
    pk_cols = [n for n in order if columns[n].primary_key]
    if cls.__pg_partition_by__ is not None:
        part_cols = cls.__pg_partition_by__.columns
        if set(pk_cols) != {expected_pk, *part_cols}:
            needed = ", ".join((expected_pk, *(c for c in part_cols if c != expected_pk)))
            raise SchemaLintError(
                f"Partitioned table {cls.__name__!r} ({cls.__pg_table__!r}) must declare "
                f"primary key ({needed}) to satisfy both own-PK hygiene and PostgreSQL "
                f"partitioning, got {tuple(pk_cols)!r}."
            )
        return
    if not pk_cols:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) must declare primary key column "
            f"{expected_pk!r}."
        )
    if len(pk_cols) > 1:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) declares composite PK "
            f"{tuple(pk_cols)!r}; give every table its own {expected_pk!r} PK and use "
            f"pg.Unique(...) for composite uniqueness."
        )
    if pk_cols[0] != expected_pk:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) primary key must be named "
            f"{expected_pk!r}, got {pk_cols[0]!r}."
        )


def _register_table_in_schema_set(
    tbl: SchemaTableCls,
    by_table_key: dict[tuple[str | None, str], SchemaTableCls],
    by_index_key: dict[tuple[str | None, str], SchemaTableCls],
    by_enum_key: dict[tuple[str | None, type[Enum]], SchemaTableCls],
) -> None:
    tkey = (tbl.__pg_schema__, tbl.__pg_table__)
    if tkey in by_table_key:
        other = by_table_key[tkey]
        raise SchemaLintError(
            f"Duplicate physical table {tbl.__pg_table__!r} (schema={tbl.__pg_schema__!r}): "
            f"{other.__name__} and {tbl.__name__}"
        )
    by_table_key[tkey] = tbl

    if tbl.__pg_is_type_table__ and tbl.__pg_type_enum__ is not None:
        ekey = (tbl.__pg_schema__, tbl.__pg_type_enum__)
        if ekey in by_enum_key:
            other = by_enum_key[ekey]
            raise SchemaLintError(
                f"Duplicate TypeTable for enum {tbl.__pg_type_enum__.__name__!r} "
                f"(schema={tbl.__pg_schema__!r}): {other.__name__} and {tbl.__name__}"
            )
        by_enum_key[ekey] = tbl

    if not tbl.__pg_read_only__ and tbl.__pg_temp_mode__ is None:
        for idx_name in resolve_table_index_names(tbl):
            ikey = (tbl.__pg_schema__, idx_name)
            if ikey in by_index_key:
                other = by_index_key[ikey]
                raise SchemaLintError(
                    f"Duplicate index name {idx_name!r} (schema={tbl.__pg_schema__!r}): "
                    f"collides between {other.__name__} and {tbl.__name__}"
                )
            by_index_key[ikey] = tbl


def validate_schema_set[TableClsT: SchemaTableCls](
    tables: Sequence[InheritanceTableCls[TableClsT]],
) -> None:
    """Validate a set of tables for duplicate physical tables, enums, or schema-wide indexes."""
    seen_classes: set[int] = set()
    by_table_key: dict[tuple[str | None, str], SchemaTableCls] = {}
    by_index_key: dict[tuple[str | None, str], SchemaTableCls] = {}
    by_enum_key: dict[tuple[str | None, type[Enum]], SchemaTableCls] = {}

    for raw_tbl in tables:
        if raw_tbl.__pg_abstract__:
            continue
        tbl: SchemaTableCls = (
            raw_tbl.__pg_inheritance__.root
            if isinstance(raw_tbl.__pg_inheritance__, StiVariantInfo)
            else raw_tbl
        )
        if id(tbl) in seen_classes:
            continue
        seen_classes.add(id(tbl))
        _register_table_in_schema_set(tbl, by_table_key, by_index_key, by_enum_key)
