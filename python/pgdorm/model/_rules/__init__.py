"""Third model sub-layer: schema, column, FK, index, constraint, policy, and inheritance rules."""

from pgdorm.model._rules._inheritance import build_inheritance_checks
from pgdorm.model._rules._rules import (
    InheritanceTableCls,
    SchemaTableCls,
    build_and_attach_col,
    camel_to_snake,
    format_sql_literal,
    resolve_constraints,
    resolve_discriminator_pg_type,
    resolve_generated,
    resolve_policies,
    resolve_table_index_entries,
    validate_fk_column_name,
    validate_identifier,
    validate_primary_key,
    validate_required_schema,
    validate_reserved_schema,
    validate_schema_set,
    validate_stamp_ignores,
    validate_table_naming,
    validate_type_table_fk,
    validate_unique_nulls,
    validate_variant_member,
)
from pgdorm.model._rules._rules_columns import (
    resolve_preserved_constraints,
    validate_unlogged_table,
)
from pgdorm.model._rules._rules_indexes import all_table_indexes

__all__ = [
    "InheritanceTableCls",
    "SchemaTableCls",
    "all_table_indexes",
    "build_and_attach_col",
    "build_inheritance_checks",
    "camel_to_snake",
    "format_sql_literal",
    "resolve_constraints",
    "resolve_discriminator_pg_type",
    "resolve_generated",
    "resolve_policies",
    "resolve_preserved_constraints",
    "resolve_table_index_entries",
    "validate_fk_column_name",
    "validate_identifier",
    "validate_primary_key",
    "validate_required_schema",
    "validate_reserved_schema",
    "validate_schema_set",
    "validate_stamp_ignores",
    "validate_table_naming",
    "validate_type_table_fk",
    "validate_unique_nulls",
    "validate_unlogged_table",
    "validate_variant_member",
]
