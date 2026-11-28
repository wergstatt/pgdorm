//! Schema IR: tables, columns, foreign keys, and smart `auto_index_fk` resolution.

use crate::ident::clamp_pg_ident;
use crate::types::PgType;

/// Referential action for `ON DELETE` / `ON UPDATE` (including PG 15 `SET NULL (col, ...)`).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum ReferentialAction {
    NoAction,
    Restrict,
    Cascade,
    SetDefault,
    /// Empty `Vec` => `SET NULL`; non-empty => PostgreSQL 15+ `SET NULL ("col1", ...)`.
    SetNull(Vec<String>),
}

impl ReferentialAction {
    pub fn to_sql(&self) -> String {
        match self {
            ReferentialAction::NoAction => "NO ACTION".to_string(),
            ReferentialAction::Restrict => "RESTRICT".to_string(),
            ReferentialAction::Cascade => "CASCADE".to_string(),
            ReferentialAction::SetDefault => "SET DEFAULT".to_string(),
            ReferentialAction::SetNull(cols) if cols.is_empty() => "SET NULL".to_string(),
            ReferentialAction::SetNull(cols) => {
                let quoted: Vec<String> = cols
                    .iter()
                    .map(|c| format!("\"{}\"", c.replace('"', "\"\"")))
                    .collect();
                format!("SET NULL ({})", quoted.join(", "))
            }
        }
    }

    pub fn short_label(&self) -> String {
        match self {
            ReferentialAction::NoAction => "no action".to_string(),
            ReferentialAction::Restrict => "restrict".to_string(),
            ReferentialAction::Cascade => "cascade".to_string(),
            ReferentialAction::SetDefault => "set default".to_string(),
            ReferentialAction::SetNull(cols) if cols.is_empty() => "set null".to_string(),
            ReferentialAction::SetNull(cols) => format!("set null({})", cols.join(",")),
        }
    }
}

/// PostgreSQL generated column specification (PG 18 defaults to `VIRTUAL`!).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GeneratedCol {
    pub expr_sql: String,
    pub stored: bool,
}

/// PG 18 temporal constraint (`PRIMARY KEY / UNIQUE (..., range_col WITHOUT OVERLAPS)`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TemporalConstraint {
    pub name: Option<String>,
    pub columns: Vec<String>,
    pub range_column: String,
    pub is_primary_key: bool,
}

/// Column definition inside a PostgreSQL table.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ColumnDef {
    pub name: String,
    pub pg_type: PgType,
    pub nullable: bool,
    pub primary_key: bool,
    pub unique: bool,
    pub identity: bool,
    pub is_discriminator: bool,
    pub default_sql: Option<String>,
    pub generated: Option<GeneratedCol>,
}

/// Foreign key constraint definition (single or composite).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ForeignKeyDef {
    pub name: Option<String>,
    pub columns: Vec<String>,
    pub ref_schema: Option<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    pub on_delete: Option<ReferentialAction>,
    /// Defaults to `true`: automatically creates a B-tree index unless already covered
    /// by a leftmost prefix of the table's PK, UNIQUE constraint, or an explicit index.
    pub auto_index: bool,
}

/// Index definition (explicit or auto-generated for an FK).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct IndexDef {
    pub name: String,
    pub columns: Vec<String>,
    pub unique: bool,
    pub where_sql: Option<String>,
}

/// PostgreSQL `pg_temp` table lifecycle (`ON COMMIT DELETE ROWS` vs `ON COMMIT DROP`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TempMode {
    /// Zero catalog churn across transactions: table & indexes persist per connection, rows cleared on commit.
    DeleteRows,
    /// Table dropped automatically at transaction commit.
    Drop,
}

/// Table-level `CHECK (...)` constraint (explicit or auto-generated for STI variants).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CheckConstraint {
    pub name: Option<String>,
    pub expr_sql: String,
}

/// Table-level `UNIQUE (col1, col2, ...)` constraint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UniqueConstraint {
    pub name: Option<String>,
    pub columns: Vec<String>,
}

/// PostgreSQL declarative partitioning strategy (`PARTITION BY RANGE | LIST | HASH`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum PartitionStrategy {
    Range,
    List,
    Hash,
}

impl PartitionStrategy {
    pub const fn as_sql(self) -> &'static str {
        match self {
            PartitionStrategy::Range => "RANGE",
            PartitionStrategy::List => "LIST",
            PartitionStrategy::Hash => "HASH",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PartitionSpec {
    pub strategy: PartitionStrategy,
    pub columns: Vec<String>,
}

/// Complete PostgreSQL table definition in `pgdorm-ir`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TableDef {
    pub schema: Option<String>,
    pub name: String,
    pub columns: Vec<ColumnDef>,
    pub pk_order: Vec<String>,
    pub foreign_keys: Vec<ForeignKeyDef>,
    pub unique_constraints: Vec<UniqueConstraint>,
    pub indexes: Vec<IndexDef>,
    pub temporal_constraints: Vec<TemporalConstraint>,
    pub checks: Vec<CheckConstraint>,
    pub partition_by: Option<PartitionSpec>,
    pub temp_mode: Option<TempMode>,
}

impl TableDef {
    /// Ordered list of primary key column names (preserving explicit composite PK key order).
    pub fn primary_key_columns(&self) -> Vec<&str> {
        if !self.pk_order.is_empty() {
            return self.pk_order.iter().map(String::as_str).collect();
        }
        self.columns
            .iter()
            .filter(|c| c.primary_key)
            .map(|c| c.name.as_str())
            .collect()
    }

    /// Returns explicit indexes PLUS auto-generated FK indexes, eliminating any
    /// redundant index already covered by a leftmost prefix of a PK, UNIQUE, or explicit index.
    pub fn resolved_indexes(&self) -> Vec<IndexDef> {
        let mut out = self.indexes.clone();

        // Collect all existing index column sequences (PK, column/table UNIQUE, explicit indexes)
        let mut covered_prefixes: Vec<Vec<&str>> = Vec::new();
        let pk_cols = self.primary_key_columns();
        if !pk_cols.is_empty() {
            covered_prefixes.push(pk_cols);
        }
        for col in &self.columns {
            if col.unique {
                covered_prefixes.push(vec![col.name.as_str()]);
            }
        }
        for uq in &self.unique_constraints {
            if !uq.columns.is_empty() {
                covered_prefixes.push(uq.columns.iter().map(String::as_str).collect());
            }
        }
        for idx in &self.indexes {
            if idx.where_sql.is_none() {
                covered_prefixes.push(idx.columns.iter().map(String::as_str).collect());
            }
        }

        let mut added_fk_prefixes: Vec<Vec<String>> = Vec::new();
        for fk in &self.foreign_keys {
            if !fk.auto_index || fk.columns.is_empty() {
                continue;
            }
            let fk_slice: Vec<&str> = fk.columns.iter().map(String::as_str).collect();
            let already_covered = covered_prefixes
                .iter()
                .any(|existing| is_leftmost_prefix(&fk_slice, existing))
                || added_fk_prefixes.iter().any(|added| {
                    let added_ref: Vec<&str> = added.iter().map(String::as_str).collect();
                    is_leftmost_prefix(&fk_slice, &added_ref)
                });
            if already_covered {
                continue;
            }

            // Use a partial index `WHERE col IS NOT NULL` for single-column nullable FKs
            let where_sql = if fk.columns.len() == 1 {
                self.columns
                    .iter()
                    .find(|c| c.name == fk.columns[0] && c.nullable)
                    .map(|c| format!("\"{}\" IS NOT NULL", c.name))
            } else {
                None
            };

            let idx_name = clamp_pg_ident(&format!("idx_{}_{}", self.name, fk.columns.join("_")));
            out.push(IndexDef {
                name: idx_name,
                columns: fk.columns.clone(),
                unique: false,
                where_sql,
            });
            added_fk_prefixes.push(fk.columns.clone());
        }

        out
    }
}

fn is_leftmost_prefix(needle: &[&str], haystack: &[&str]) -> bool {
    needle.len() <= haystack.len() && haystack[..needle.len()] == *needle
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn auto_index_fk_skips_pk_leftmost_prefix_and_indexes_others() {
        // Ternary link table: PK (tenant_id, user_id, project_id, role_id)
        let table = TableDef {
            schema: None,
            name: "project_membership".to_string(),
            columns: vec![
                ColumnDef {
                    name: "tenant_id".into(),
                    pg_type: PgType::Uuid,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "user_id".into(),
                    pg_type: PgType::Uuid,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "project_id".into(),
                    pg_type: PgType::Uuid,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "role_id".into(),
                    pg_type: PgType::Uuid,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
            ],
            pk_order: vec![],
            foreign_keys: vec![
                ForeignKeyDef {
                    name: None,
                    columns: vec!["tenant_id".into(), "user_id".into()],
                    ref_schema: None,
                    ref_table: "users".into(),
                    ref_columns: vec!["tenant_id".into(), "id".into()],
                    on_delete: Some(ReferentialAction::Cascade),
                    auto_index: true,
                },
                ForeignKeyDef {
                    name: None,
                    columns: vec!["tenant_id".into(), "project_id".into()],
                    ref_schema: None,
                    ref_table: "projects".into(),
                    ref_columns: vec!["tenant_id".into(), "id".into()],
                    on_delete: Some(ReferentialAction::Cascade),
                    auto_index: true,
                },
                ForeignKeyDef {
                    name: None,
                    columns: vec!["tenant_id".into(), "role_id".into()],
                    ref_schema: None,
                    ref_table: "roles".into(),
                    ref_columns: vec!["tenant_id".into(), "id".into()],
                    on_delete: Some(ReferentialAction::Restrict),
                    auto_index: true,
                },
            ],
            unique_constraints: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
        };

        let indexes = table.resolved_indexes();
        assert_eq!(indexes.len(), 2);
        assert_eq!(
            indexes[0].name,
            "idx_project_membership_tenant_id_project_id"
        );
        assert_eq!(indexes[1].name, "idx_project_membership_tenant_id_role_id");
    }

    #[test]
    fn auto_index_fk_skips_table_unique_leftmost_prefix() {
        // Own surrogate PK `project_membership_id` + composite UNIQUE covers `(tenant_id, member_id)`
        let table = TableDef {
            schema: None,
            name: "project_membership".to_string(),
            columns: vec![
                ColumnDef {
                    name: "project_membership_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: true,
                    unique: false,
                    identity: true,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "tenant_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "member_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
                ColumnDef {
                    name: "project_id".into(),
                    pg_type: PgType::Int8,
                    nullable: false,
                    primary_key: false,
                    unique: false,
                    identity: false,
                    is_discriminator: false,
                    default_sql: None,
                    generated: None,
                },
            ],
            foreign_keys: vec![
                ForeignKeyDef {
                    name: None,
                    columns: vec!["tenant_id".into(), "member_id".into()],
                    ref_schema: None,
                    ref_table: "member".into(),
                    ref_columns: vec!["tenant_id".into(), "member_id".into()],
                    on_delete: Some(ReferentialAction::Cascade),
                    auto_index: true,
                },
                ForeignKeyDef {
                    name: None,
                    columns: vec!["tenant_id".into(), "project_id".into()],
                    ref_schema: None,
                    ref_table: "project".into(),
                    ref_columns: vec!["tenant_id".into(), "project_id".into()],
                    on_delete: Some(ReferentialAction::Cascade),
                    auto_index: true,
                },
            ],
            unique_constraints: vec![UniqueConstraint {
                name: None,
                columns: vec!["tenant_id".into(), "member_id".into(), "project_id".into()],
            }],
            pk_order: vec![],
            indexes: vec![],
            temporal_constraints: vec![],
            checks: vec![],
            partition_by: None,
            temp_mode: None,
        };

        let indexes = table.resolved_indexes();
        assert_eq!(indexes.len(), 1);
        assert_eq!(
            indexes[0].name,
            "idx_project_membership_tenant_id_project_id"
        );
    }
}
