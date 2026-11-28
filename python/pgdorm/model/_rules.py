import re
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import Literal, Protocol
from uuid import UUID

from pgdorm.model._columns import ColBase
from pgdorm.model._constraints import (
    Check,
    ColRefArg,
    DiscriminatorSpec,
    ForeignKey,
    Index,
    InheritanceInfo,
    PartitionBy,
    PrimaryKey,
    ResolvedCheck,
    ResolvedForeignKey,
    ResolvedIndex,
    ResolvedTemporal,
    ResolvedUnique,
    SetNull,
    StiVariantInfo,
    TableConstraint,
    TemporalPrimaryKey,
    TemporalUnique,
    Unique,
)
from pgdorm.model._types import (
    PgValue,
    ResolvedColType,
    SchemaLintError,
    TableRef,
    is_plain_int,
)

_INT_PG_TYPES = frozenset({"int2", "int4", "int8"})
_VALID_TYPE_TABLE_PK_TYPES = frozenset({"int2", "int4", "int8", "uuid"})


class SchemaTableCls(Protocol):
    __name__: str
    __pg_schema__: str | None
    __pg_table__: str
    __pg_temp_mode__: Literal["delete_rows", "drop"] | None
    __pg_abstract__: bool
    __pg_read_only__: bool
    __pg_is_type_table__: bool
    __pg_type_enum__: type[Enum] | None
    __pg_columns__: dict[str, ColBase]
    __pg_column_order__: tuple[str, ...]
    __pg_own_columns__: tuple[str, ...]
    __pg_pk_order__: tuple[str, ...]
    __pg_preserved_constraints__: tuple[str, ...]
    __pg_resolved_fks__: tuple[ResolvedForeignKey, ...]
    __pg_resolved_uniques__: tuple[ResolvedUnique, ...]
    __pg_resolved_indexes__: tuple[ResolvedIndex, ...]
    __pg_resolved_temporal__: tuple[ResolvedTemporal, ...]
    __pg_resolved_checks__: list[ResolvedCheck]
    __pg_partition_by__: PartitionBy | None
    __constraints__: Sequence[TableConstraint]


class InheritanceTableCls[TableClsT: TableRef](SchemaTableCls, Protocol):
    __pg_frozen__: bool
    __pg_inheritance__: InheritanceInfo[TableClsT]
    __pg_variants__: dict[Enum, TableClsT]
    __pg_variant_own_cols__: dict[Enum, tuple[str, ...]]
    __pg_variant_required_cols__: dict[Enum, tuple[str, ...]]
    __pg_cti_variants__: dict[Enum, TableClsT]


def camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def validate_table_naming(
    cls_name: str,
    table_name: str,
    *,
    is_type_table: bool,
    temp_mode: Literal["delete_rows", "drop"] | None,
    read_only: bool,
    strict_naming: bool = True,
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
    if not is_type_table and strict_naming and ends_with_type:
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


def resolve_type_table_seeds[E: Enum](
    cls_name: str,
    enum_cls: type[E],
    *,
    code_fn: Callable[[E], str] | None,
    codes: Mapping[E, str] | None,
) -> tuple[tuple[Enum, str], ...]:
    raw_enum: object = enum_cls
    if not (isinstance(raw_enum, type) and issubclass(raw_enum, Enum)):
        raise SchemaLintError(f"TypeTable {cls_name!r} `enum=` must be an Enum subclass")
    members = list(enum_cls)
    if not members:
        raise SchemaLintError(
            f"TypeTable {cls_name!r} enum {enum_cls.__name__!r} must define at least one member"
        )
    vals = [m.value for m in members]
    is_ints = all(is_plain_int(v) for v in vals)
    is_uuids = all(isinstance(v, UUID) for v in vals)
    if not (is_ints or is_uuids):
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

    seen_codes: set[str] = set()
    seeds: list[tuple[Enum, str]] = []
    for member in members:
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
        if raw_code in seen_codes:
            raise SchemaLintError(
                f"TypeTable {cls_name!r} has duplicate seeded code {raw_code!r} for {member!r}"
            )
        seen_codes.add(raw_code)
        seeds.append((member, raw_code))
    return tuple(seeds)


def validate_type_table_pk(
    cls_name: str,
    table_name: str,
    pk_col: ColBase,
    enum_cls: type[Enum],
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
    if resolved.enum_type is not None and resolved.enum_type is not disc_spec.enum_type:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} is annotated with "
            f"{resolved.enum_type.__name__}, but target TypeTable "
            f"{disc_spec.type_table.__name__} uses {disc_spec.enum_type.__name__}."
        )
    if resolved.explicit_int_width and resolved.pg_type != disc_spec.pg_type:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} type {resolved.pg_type!r} does not "
            f"match {disc_spec.type_table.__name__}.{disc_spec.ref_column} ({disc_spec.pg_type!r})."
        )
    if resolved.enum_type is None and resolved.pg_type != disc_spec.pg_type:
        raise SchemaLintError(
            f"Discriminator column {cls_name}.{field_name} type {resolved.pg_type!r} does not "
            f"match {disc_spec.type_table.__name__}.{disc_spec.ref_column} ({disc_spec.pg_type!r})."
        )
    # Match the exact PG width of the referenced TypeTable PK (e.g. int2 / int4 / int8 / uuid).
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
        required = {expected_pk, *part_cols}
        if set(pk_cols) != required:
            needed = ", ".join((expected_pk, *(c for c in part_cols if c != expected_pk)))
            raise SchemaLintError(
                f"Partitioned table {cls.__name__!r} ({cls.__pg_table__!r}) must declare "
                f"primary key ({needed}) to satisfy both own-PK hygiene and PostgreSQL "
                f"partitioning, got {tuple(pk_cols)!r} (or pass strict_pk=False)."
            )
        return
    if not pk_cols:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) must declare primary key column "
            f"{expected_pk!r} (or pass strict_pk=False)."
        )
    if len(pk_cols) > 1:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) declares composite PK "
            f"{tuple(pk_cols)!r}; give every table its own {expected_pk!r} PK and use "
            f"pg.Unique(...) for composite uniqueness (or pass strict_pk=False)."
        )
    if pk_cols[0] != expected_pk:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) primary key must be named "
            f"{expected_pk!r}, got {pk_cols[0]!r} (or pass strict_pk=False)."
        )


def resolve_constraints(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    order: list[str],
    spec_id_to_name: dict[int, str],
) -> None:
    def _resolve_ref(ref: ColRefArg) -> str:
        match ref:
            case str():
                name = ref
            case ColBase():
                name = ref.name
            case _ if id(ref) in spec_id_to_name:
                name = spec_id_to_name[id(ref)]
            case _:
                raise TypeError(f"Unrecognized column reference in constraint: {ref!r}")
        if name not in columns:
            raise SchemaLintError(
                f"Constraint on {cls.__name__!r} references unknown column {name!r}"
            )
        return name

    resolved_fks: list[ResolvedForeignKey] = []
    for col_name in order:
        c = columns[col_name]
        if c.fk is not None:
            resolved_fks.append(
                ResolvedForeignKey(
                    columns=(c.name,),
                    ref_schema=c.fk.ref_schema,
                    ref_table=c.fk.ref_table,
                    ref_columns=(c.fk.ref_column,),
                    on_delete=c.fk.on_delete,
                    auto_index=c.fk.auto_index,
                )
            )

    resolved_uniques: list[ResolvedUnique] = []
    resolved_indexes: list[ResolvedIndex] = []
    resolved_temporal: list[ResolvedTemporal] = []
    seen_constraint_names: set[str] = set()
    seen_index_names: set[str] = set()

    def _register_constraint_name(cname: str | None) -> None:
        if cname is None:
            return
        if cname in seen_constraint_names:
            raise SchemaLintError(
                f"Duplicate constraint name {cname!r} on table {cls.__name__!r} "
                f"({cls.__pg_table__!r})."
            )
        seen_constraint_names.add(cname)

    for chk in cls.__pg_resolved_checks__:
        _register_constraint_name(chk.name)

    explicit_pk_order: list[str] = []
    raw_constraints: Sequence[TableConstraint] = cls.__dict__.get("__constraints__", ())
    for constraint in raw_constraints:
        match constraint:
            case PrimaryKey(col_refs=refs):
                for ref in refs:
                    cname = _resolve_ref(ref)
                    columns[cname].primary_key = True
                    if cname not in explicit_pk_order:
                        explicit_pk_order.append(cname)
            case Unique(name=uq_name, col_refs=refs):
                _register_constraint_name(uq_name)
                resolved_uniques.append(
                    ResolvedUnique(name=uq_name, columns=tuple(_resolve_ref(r) for r in refs))
                )
            case Index(name=idx_name, col_refs=refs, unique=is_uniq, where_sql=where_sql):
                col_names = tuple(_resolve_ref(r) for r in refs)
                final_idx_name = idx_name or f"idx_{cls.__pg_table__}_{'_'.join(col_names)}"
                if final_idx_name in seen_index_names:
                    raise SchemaLintError(
                        f"Duplicate index name {final_idx_name!r} on table {cls.__name__!r} "
                        f"({cls.__pg_table__!r})."
                    )
                seen_index_names.add(final_idx_name)
                resolved_indexes.append(
                    ResolvedIndex(
                        name=final_idx_name,
                        columns=col_names,
                        unique=is_uniq,
                        where_sql=where_sql,
                    )
                )
            case Check(name=chk_name, expr_sql=expr_sql):
                _register_constraint_name(chk_name)
                cls.__pg_resolved_checks__.append(ResolvedCheck(name=chk_name, expr_sql=expr_sql))
            case ForeignKey(
                name=fk_name,
                local_refs=local_refs,
                ref_cols=fk_ref_cols,
                on_delete=fk_on_delete,
                auto_index=fk_auto_index,
            ):
                _register_constraint_name(fk_name)
                local_cols = tuple(_resolve_ref(r) for r in local_refs)
                if not fk_ref_cols:
                    raise ValueError("ForeignKey requires referenced columns")
                if len(local_cols) != len(fk_ref_cols):
                    raise ValueError("ForeignKey local and referenced column counts must match")
                first_ref = fk_ref_cols[0]
                if isinstance(first_ref, ColBase):
                    ref_owner: TableRef = first_ref.owner
                    ref_cols = tuple(
                        c.name if isinstance(c, ColBase) else _resolve_ref(c) for c in fk_ref_cols
                    )
                else:
                    ref_owner = cls
                    ref_cols = tuple(_resolve_ref(r) for r in fk_ref_cols)
                match fk_on_delete:
                    case SetNull(col_refs=sn_refs):
                        on_del: str | None = "set_null"
                        on_del_cols: tuple[str, ...] = tuple(_resolve_ref(r) for r in sn_refs)
                    case _:
                        on_del = fk_on_delete
                        on_del_cols = ()
                resolved_fks.append(
                    ResolvedForeignKey(
                        name=fk_name,
                        columns=local_cols,
                        ref_schema=ref_owner.__pg_schema__,
                        ref_table=ref_owner.__pg_table__,
                        ref_columns=ref_cols,
                        on_delete=on_del,
                        on_delete_columns=on_del_cols,
                        auto_index=fk_auto_index,
                    )
                )
            case TemporalPrimaryKey(name=t_name, col_refs=refs):
                _register_constraint_name(t_name)
                names = tuple(_resolve_ref(ref) for ref in refs)
                resolved_temporal.append(
                    ResolvedTemporal(
                        name=t_name,
                        columns=names[:-1],
                        range_column=names[-1],
                        is_primary_key=True,
                    )
                )
            case TemporalUnique(name=t_name, col_refs=refs):
                _register_constraint_name(t_name)
                names = tuple(_resolve_ref(ref) for ref in refs)
                resolved_temporal.append(
                    ResolvedTemporal(
                        name=t_name,
                        columns=names[:-1],
                        range_column=names[-1],
                        is_primary_key=False,
                    )
                )
            case _:
                raise TypeError(f"Unsupported constraint: {constraint!r}")
    cls.__pg_pk_order__ = (
        tuple(explicit_pk_order)
        if explicit_pk_order
        else tuple(n for n in order if columns[n].primary_key)
    )
    cls.__pg_resolved_fks__ = tuple(resolved_fks)
    cls.__pg_resolved_uniques__ = tuple(resolved_uniques)
    cls.__pg_resolved_indexes__ = tuple(resolved_indexes)
    cls.__pg_resolved_temporal__ = tuple(resolved_temporal)


def _is_leftmost_prefix(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    return len(needle) <= len(haystack) and haystack[: len(needle)] == needle


def resolve_table_index_names(cls: SchemaTableCls) -> tuple[str, ...]:
    """Return explicit + uncovered auto-FK index names for schema-wide collision detection."""
    names: list[str] = [idx.name for idx in cls.__pg_resolved_indexes__]
    covered: list[tuple[str, ...]] = []
    pk_cols = tuple(n for n in cls.__pg_own_columns__ if cls.__pg_columns__[n].primary_key)
    if pk_cols:
        covered.append(pk_cols)
    for n in cls.__pg_own_columns__:
        if cls.__pg_columns__[n].unique:
            covered.append((n,))
    for uq in cls.__pg_resolved_uniques__:
        covered.append(uq.columns)
    for idx in cls.__pg_resolved_indexes__:
        if idx.where_sql is None:
            covered.append(idx.columns)
    added_fk_prefixes: list[tuple[str, ...]] = []
    for fk in cls.__pg_resolved_fks__:
        if not fk.auto_index or not fk.columns:
            continue
        if any(_is_leftmost_prefix(fk.columns, c) for c in covered) or any(
            _is_leftmost_prefix(fk.columns, a) for a in added_fk_prefixes
        ):
            continue
        names.append(f"idx_{cls.__pg_table__}_{'_'.join(fk.columns)}")
        added_fk_prefixes.append(fk.columns)
    return tuple(names)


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
