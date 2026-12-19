import re
from collections.abc import Mapping, Sequence
from enum import Enum
from uuid import UUID

from pgdorm.enums import OnCommit
from pgdorm.model._expr import (
    DiscriminatorSpec,
    PgValue,
    Role,
    SchemaLintError,
    TableRef,
    is_plain_int,
)
from pgdorm.model._fields import (
    ColBase,
    PolicySubqueryCheck,
    ResolvedPolicy,
    StiVariantInfo,
)
from pgdorm.model._rules._rules_constraints import (
    InheritanceTableCls,
    SchemaTableCls,
    build_and_attach_col,
    leftmost_indexed_cols,
    pg_ident_key,
    resolve_constraints,
    resolve_discriminator_pg_type,
    resolve_generated,
    resolve_policies,
    resolve_table_index_entries,
    validate_fk_column_name,
    validate_identifier,
    validate_type_table_fk,
    validate_unique_nulls,
)

__all__ = [
    "InheritanceTableCls",
    "SchemaTableCls",
    "build_and_attach_col",
    "camel_to_snake",
    "format_sql_literal",
    "resolve_constraints",
    "resolve_discriminator_pg_type",
    "resolve_generated",
    "resolve_policies",
    "resolve_table_index_entries",
    "validate_fk_column_name",
    "validate_identifier",
    "validate_primary_key",
    "validate_required_schema",
    "validate_reserved_schema",
    "validate_schema_set",
    "validate_table_naming",
    "validate_type_table_fk",
    "validate_unique_nulls",
    "validate_variant_member",
]

_INT_PG_TYPES = frozenset({"int2", "int4", "int8"})


def camel_to_snake(name: str) -> str:
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def validate_reserved_schema(owner: str, schema: str | None, *, module: object = "") -> None:
    if schema == "_pgdorm" and module != "pgdorm.migrate._exec._schema":
        raise SchemaLintError(f"{owner}: schema '_pgdorm' is reserved for pgdorm.")
    if schema == "_pgdorm_codegraph" and not str(module).startswith("pgdorm.codegraph._schema"):
        raise SchemaLintError(f"{owner}: schema '_pgdorm_codegraph' is reserved for pgdorm.")


def validate_required_schema(cls_name: str, schema: str | None) -> str:
    """Enforce explicit `schema="..."` on every concrete non-temp Table and TypeTable."""
    if schema is None or not schema.strip():
        raise SchemaLintError(
            f'{cls_name}: explicit `schema="..."` is required (either on the class or '
            "inherited from an `abstract=True` base class); putting tables into `public` "
            'implicitly is an antipattern (pass `schema="public"` explicitly if intended).'
        )
    return schema


def validate_table_naming(
    cls_name: str,
    table_name: str,
    *,
    is_type_table: bool,
    temp_mode: OnCommit | None,
    read_only: bool,
) -> None:
    if read_only:
        return
    validate_identifier("Table", cls_name, table_name)
    if temp_mode is not None:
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
        if not is_plain_int(raw):  # pragma: no cover - validated upstream
            raise SchemaLintError(f"Expected integer literal for {pg_type}, got {raw!r}")
        return str(raw)
    raise SchemaLintError(  # pragma: no cover - validated upstream
        f"Unsupported discriminator/TypeTable literal type {pg_type!r}"
    )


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


def _validate_own_bigint_identity_pk(
    cls: SchemaTableCls, expected_pk: str, pk_col: ColBase
) -> None:
    if pk_col.pg_type != "int8" or not pk_col.identity:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) primary key {expected_pk!r} must be "
            f"Col[int] = pg.pk() (BIGINT GENERATED BY DEFAULT AS IDENTITY), got {pk_col.pg_type!r}."
        )


def _validate_partitioned_pk(
    cls: SchemaTableCls,
    columns: dict[str, ColBase],
    pk_cols: list[str],
    expected_pk: str,
    part_cols: tuple[str, ...],
) -> None:
    expected_set = {expected_pk, *part_cols}
    if set(pk_cols) != expected_set:
        needed = ", ".join((expected_pk, *(c for c in part_cols if c != expected_pk)))
        raise SchemaLintError(
            f"Partitioned table {cls.__name__!r} ({cls.__pg_table__!r}) must declare "
            f"primary key ({needed}) via pg.pk() + pg.partition_key(...), got {tuple(pk_cols)!r}."
        )
    _validate_own_bigint_identity_pk(cls, expected_pk, columns[expected_pk])
    for col_name in part_cols:
        if col_name != expected_pk and not columns[col_name].partition_key:
            raise SchemaLintError(
                f"Partitioned table {cls.__name__!r} ({cls.__pg_table__!r}): partition key column "
                f"{col_name!r} must use pg.partition_key(...) rather than pg.pk()."
            )


def validate_primary_key(
    cls: SchemaTableCls, columns: dict[str, ColBase], order: list[str]
) -> None:
    pk_cols = [n for n in order if columns[n].primary_key]
    if any(columns[n].nullable for n in pk_cols):
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}) primary key column(s) "
            "cannot be nullable."
        )
    expected_pk = f"{cls.__pg_table__}_id"
    part_spec = cls.__pg_partition_by__ or cls.__pg_external_partition__
    if part_spec is not None:
        _validate_partitioned_pk(cls, columns, pk_cols, expected_pk, part_spec.columns)
        return
    if bad_part := [n for n in order if columns[n].partition_key]:
        raise SchemaLintError(
            f"Table {cls.__name__!r} ({cls.__pg_table__!r}): pg.partition_key() on "
            f"{tuple(bad_part)!r} requires pg.PartitionBy(...) or pg.ExternalPartition(...) "
            "in __constraints__."
        )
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
    _validate_own_bigint_identity_pk(cls, expected_pk, columns[expected_pk])


def _register_table_in_schema_set(
    tbl: SchemaTableCls,
    by_table_key: dict[tuple[str | None, bytes], SchemaTableCls],
    by_index_key: dict[tuple[str | None, str], tuple[SchemaTableCls, str]],
) -> None:
    schema_key = "pg_temp" if tbl.__pg_temp_mode__ is not None else tbl.__pg_schema__
    tkey = (schema_key, pg_ident_key(tbl.__pg_table__))
    if tkey in by_table_key:
        other = by_table_key[tkey]
        raise SchemaLintError(
            f"Duplicate physical table {tbl.__pg_table__!r} (schema={tbl.__pg_schema__!r}): "
            f"{other.__name__} and {tbl.__name__}"
        )
    by_table_key[tkey] = tbl

    if not tbl.__pg_read_only__ and tbl.__pg_temp_mode__ is None:
        for idx_name, details in resolve_table_index_entries(tbl):
            ikey = (tbl.__pg_schema__, idx_name)
            if ikey in by_index_key:
                other, other_details = by_index_key[ikey]
                raise SchemaLintError(
                    f"Duplicate index name {idx_name!r} (schema={tbl.__pg_schema__!r}): "
                    f"collides between {other.__name__} ({other_details}) "
                    f"and {tbl.__name__} ({details})"
                )
            by_index_key[ikey] = (tbl, details)


def _collect_table_id_columns(
    tbl: SchemaTableCls,
    pk_owners: dict[str, SchemaTableCls],
    unreferenced: list[tuple[SchemaTableCls, str]],
) -> None:
    fk_cols = {col for rfk in tbl.__pg_resolved_fks__ for col in rfk.columns}
    for col in tbl.__pg_columns__.values():
        if not col.name.endswith("_id"):
            continue
        if col.primary_key:
            pk_owners[col.name] = tbl
        elif (
            col.fk is None
            and col.self_fk is None
            and col.logical_fk is None
            and col.name not in fk_cols
            and not col.is_public_id
        ):
            unreferenced.append((tbl, col.name))


def _validate_unreferenced_id_columns(permanent_tables: Sequence[SchemaTableCls]) -> None:
    pk_owners: dict[str, SchemaTableCls] = {}
    unreferenced: list[tuple[SchemaTableCls, str]] = []
    for tbl in permanent_tables:
        _collect_table_id_columns(tbl, pk_owners, unreferenced)

    seen_unreferenced: dict[str, SchemaTableCls] = {}
    for tbl, col_name in unreferenced:
        if (pk_owner := pk_owners.get(col_name)) is not None:
            raise SchemaLintError(
                f"{tbl.__name__}.{col_name}: unreferenced `*_id` column matches primary key "
                f"{pk_owner.__name__}.{col_name}; declare an explicit "
                f"`pg.fk({pk_owner.__name__}, on_delete=...)` instead."
            )
        if (prev := seen_unreferenced.get(col_name)) is not None:
            raise SchemaLintError(
                f"Unreferenced `*_id` column {col_name!r} repeats across permanent tables "
                f"{prev.__name__} and {tbl.__name__}; normalize it into a parent table and "
                "reference it with `pg.fk(...)`."
            )
        seen_unreferenced[col_name] = tbl


def _leftmost_indexed_columns(tbl: SchemaTableCls) -> frozenset[str]:
    return frozenset(
        leftmost_indexed_cols(
            tbl.__pg_columns__,
            tbl.__pg_pk_order__,
            tbl.__pg_resolved_uniques__,
            tbl.__pg_resolved_indexes__,
            temporal=tbl.__pg_resolved_temporal__,
            fks=tbl.__pg_resolved_fks__,
        )
    )


def _index_roles(roles: Sequence[Role]) -> dict[str, Role]:
    by_name: dict[str, Role] = {}
    for role in roles:
        if not isinstance(role, Role):
            raise SchemaLintError(f"Registry roles must be pg.Role instances, got {role!r}")
        prev = by_name.get(role.name)
        if prev is not None and prev != role:
            raise SchemaLintError(f"Conflicting pg.Role definitions for {role.name!r} in Registry.")
        by_name[role.name] = role
    return by_name


def _validate_role_grants(
    role_map: Mapping[str, Role],
    managed_by_key: Mapping[tuple[str, str], SchemaTableCls],
    managed_schemas: frozenset[str],
) -> None:
    for role in role_map.values():
        for grant in role.grants:
            if grant.kind == "table":
                assert grant.table_name is not None
                if (grant.schema_name, grant.table_name) not in managed_by_key:
                    raise SchemaLintError(
                        f"Role {role.name!r} grants privileges on table "
                        f"'{grant.schema_name}.{grant.table_name}', which is not registered in "
                        "this pg.Registry."
                    )
            elif grant.schema_name not in managed_schemas:
                raise SchemaLintError(
                    f"Role {role.name!r} grants privileges on schema {grant.schema_name!r}, "
                    "which has no managed tables in this pg.Registry."
                )


def _validate_policy_subquery(
    tbl: SchemaTableCls,
    pol: ResolvedPolicy,
    sub: PolicySubqueryCheck,
    managed_by_key: Mapping[tuple[str, str], SchemaTableCls],
) -> None:
    target_schema = sub.schema or tbl.__pg_schema__ or "public"
    target_tbl = managed_by_key.get((target_schema, sub.table))
    if target_tbl is None:
        raise SchemaLintError(
            f"{tbl.__name__}: policy {pol.name!r} subquery references unmanaged table "
            f"'{target_schema}.{sub.table}'; register the target table in the same pg.Registry."
        )
    if sub.is_correlated and sub.allow_seq_scan_reason is None:
        indexed = _leftmost_indexed_columns(target_tbl)
        if not any(col in indexed for col in sub.filtered_cols):
            cols_desc = ", ".join(sub.filtered_cols) if sub.filtered_cols else "<none>"
            raise SchemaLintError(
                f"{tbl.__name__}: correlated subquery in policy {pol.name!r} filters "
                f"{target_tbl.__name__}({cols_desc}), none of which is the leftmost column of a "
                f"PK, Unique, Temporal, or Index on {target_tbl.__name__}; add `pg.Index(...)` "
                f"on {target_tbl.__name__} or opt out with `.allow_seq_scan(reason=...)`."
            )


def _validate_rbac_schema_set(
    permanent_tables: Sequence[SchemaTableCls], roles: Sequence[Role]
) -> None:
    managed_by_key: dict[tuple[str, str], SchemaTableCls] = {
        (tbl.__pg_schema__ or "public", tbl.__pg_table__): tbl for tbl in permanent_tables
    }
    managed_schemas = frozenset(sch for sch, _ in managed_by_key)
    role_map = _index_roles(roles)
    _validate_role_grants(role_map, managed_by_key, managed_schemas)
    for tbl in permanent_tables:
        for pol in tbl.__pg_resolved_policies__:
            for rname in pol.roles:
                if rname != "PUBLIC" and rname not in role_map:
                    raise SchemaLintError(
                        f"{tbl.__name__}: policy {pol.name!r} targets undeclared role {rname!r}; "
                        f"register pg.Role({rname!r}) in pg.Registry(..., roles=...)."
                    )
            for sub in pol.subquery_checks:
                _validate_policy_subquery(tbl, pol, sub, managed_by_key)


def validate_schema_set(tables: Sequence[SchemaTableCls], *, roles: Sequence[Role] = ()) -> None:
    """Validate tables and roles for duplicate names, unreferenced `*_id`, and RBAC/RLS rules."""
    seen_classes: set[int] = set()
    by_table_key: dict[tuple[str | None, bytes], SchemaTableCls] = {}
    by_index_key: dict[tuple[str | None, str], tuple[SchemaTableCls, str]] = {}
    permanent_tables: list[SchemaTableCls] = []

    for raw_tbl in tables:
        if raw_tbl.__pg_abstract__:
            continue
        inh: object = getattr(raw_tbl, "__pg_inheritance__", None)
        tbl: SchemaTableCls = inh.root if isinstance(inh, StiVariantInfo) else raw_tbl
        if id(tbl) in seen_classes:
            continue
        seen_classes.add(id(tbl))
        _register_table_in_schema_set(tbl, by_table_key, by_index_key)
        if not tbl.__pg_read_only__ and tbl.__pg_temp_mode__ is None:
            permanent_tables.append(tbl)
    _validate_unreferenced_id_columns(permanent_tables)
    _validate_rbac_schema_set(permanent_tables, roles)
