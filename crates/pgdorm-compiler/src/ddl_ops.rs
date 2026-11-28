//! Pure algebraic PostgreSQL 18+ DDL statement AST and deterministic SQL emitter.

use crate::ddl::{qualify_table, quote_ident};

/// Column definition for `CREATE TABLE` / `ALTER TABLE ADD COLUMN`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlColumn {
    pub name: String,
    pub pg_type: String,
    pub nullable: bool,
    pub identity: bool,
    pub default_sql: Option<String>,
    pub generated_expr: Option<String>,
    pub generated_stored: bool,
}

/// Foreign key specification for `CREATE TABLE` / `ALTER TABLE ADD CONSTRAINT`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DdlFk {
    pub name: String,
    pub columns: Vec<String>,
    pub ref_schema: Option<String>,
    pub ref_table: String,
    pub ref_columns: Vec<String>,
    pub on_delete: Option<String>,
}

/// Privilege scope for `GRANT ... ON ... IN SCHEMA ... TO <role>`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GrantScope {
    SchemaUsage,
    AllTables,
    AllSequences,
}

/// Closed algebraic enum of every PostgreSQL DDL statement `pgdorm` can emit.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DdlStmt {
    CreateSchema {
        schema: String,
        if_not_exists: bool,
    },
    DropSchema {
        schema: String,
        if_exists: bool,
        cascade: bool,
    },
    CreateTable {
        schema: String,
        name: String,
        columns: Vec<DdlColumn>,
        pk_columns: Vec<String>,
        uniques: Vec<(String, Vec<String>)>,
        temporals: Vec<(String, Vec<String>, String, bool)>,
        fks: Vec<DdlFk>,
        checks: Vec<(String, String)>,
        partition_by: Option<(String, Vec<String>)>,
    },
    CreateTempScratch {
        name: String,
        columns: Vec<DdlColumn>,
        checks: Vec<(String, String)>,
    },
    CreatePartition {
        schema: Option<String>,
        parent: String,
        name: String,
        for_values: Option<String>,
        is_default: bool,
    },
    DropTable {
        schema: String,
        table: String,
        cascade: bool,
    },
    RenameTable {
        schema: String,
        old_name: String,
        new_name: String,
    },
    AddColumn {
        schema: String,
        table: String,
        column: DdlColumn,
    },
    DropColumn {
        schema: String,
        table: String,
        column: String,
    },
    RenameColumn {
        schema: String,
        table: String,
        old_name: String,
        new_name: String,
    },
    AlterColumnType {
        schema: String,
        table: String,
        column: String,
        new_type: String,
        using_sql: Option<String>,
    },
    AlterColumnExpression {
        schema: String,
        table: String,
        column: String,
        expr_sql: String,
    },
    AddColumnIdentity {
        schema: String,
        table: String,
        column: String,
    },
    DropColumnIdentity {
        schema: String,
        table: String,
        column: String,
    },
    AddTemporalConstraint {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        range_column: String,
        is_primary_key: bool,
    },
    SetColumnDefault {
        schema: String,
        table: String,
        column: String,
        default_sql: String,
    },
    DropColumnDefault {
        schema: String,
        table: String,
        column: String,
    },
    AddNotNullNotValid {
        schema: String,
        table: String,
        column: String,
        constraint_name: String,
    },
    SetNotNull {
        schema: String,
        table: String,
        column: String,
    },
    DropNotNull {
        schema: String,
        table: String,
        column: String,
    },
    AddForeignKey {
        schema: String,
        table: String,
        fk: DdlFk,
        not_valid: bool,
    },
    AddCheck {
        schema: String,
        table: String,
        name: String,
        expr_sql: String,
        not_valid: bool,
    },
    AddUnique {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
    },
    AddUniqueUsingIndex {
        schema: String,
        table: String,
        name: String,
        index_name: String,
    },
    AddPrimaryKey {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
    },
    RestartIdentity {
        schema: String,
        table: String,
        column: String,
        start_with: i64,
    },
    DropConstraint {
        schema: String,
        table: String,
        name: String,
    },
    ValidateConstraint {
        schema: String,
        table: String,
        name: String,
    },
    CreateIndex {
        schema: String,
        table: String,
        name: String,
        columns: Vec<String>,
        unique: bool,
        concurrently: bool,
        where_sql: Option<String>,
    },
    DropIndex {
        schema: String,
        name: String,
        concurrently: bool,
    },
    AnalyzeTable {
        schema: String,
        table: String,
    },
    EnableRls {
        schema: String,
        table: String,
        force: bool,
    },
    CreatePolicy {
        schema: String,
        table: String,
        name: String,
        using_sql: String,
        with_check_sql: Option<String>,
    },
    GrantSchema {
        schema: String,
        role: String,
        scope: GrantScope,
    },
    DeallocateAll,
}

/// Uppercase SQL type keywords while preserving case inside double-quoted identifiers (e.g. `"Role"`).
fn format_pg_type_sql(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut in_quotes = false;
    for ch in raw.chars() {
        if ch == '"' {
            in_quotes = !in_quotes;
            out.push(ch);
        } else if in_quotes {
            out.push(ch);
        } else {
            for up in ch.to_uppercase() {
                out.push(up);
            }
        }
    }
    out
}

fn format_column_ddl(col: &DdlColumn) -> String {
    let mut parts = vec![format!(
        "{} {}",
        quote_ident(&col.name),
        format_pg_type_sql(&col.pg_type)
    )];
    if let Some(gen_expr) = &col.generated_expr {
        let mode = if col.generated_stored {
            "STORED"
        } else {
            "VIRTUAL"
        };
        parts.push(format!("GENERATED ALWAYS AS ({gen_expr}) {mode}"));
    } else if col.identity {
        parts.push("GENERATED BY DEFAULT AS IDENTITY".to_string());
    }
    if !col.nullable {
        parts.push("NOT NULL".to_string());
    }
    if let Some(def_sql) = &col.default_sql {
        if col.generated_expr.is_none() && !col.identity {
            parts.push(format!("DEFAULT {def_sql}"));
        }
    }
    parts.join(" ")
}

fn format_ident_list(cols: &[String]) -> String {
    cols.iter()
        .map(|c| quote_ident(c))
        .collect::<Vec<_>>()
        .join(", ")
}

/// Emit canonical PostgreSQL 18+ DDL SQL from a typed `DdlStmt`.
pub fn compile_ddl(stmt: &DdlStmt) -> String {
    match stmt {
        DdlStmt::CreateSchema {
            schema,
            if_not_exists,
        } => {
            let clause = if *if_not_exists { "IF NOT EXISTS " } else { "" };
            format!("CREATE SCHEMA {clause}{}", quote_ident(schema))
        }
        DdlStmt::DropSchema {
            schema,
            if_exists,
            cascade,
        } => {
            let ex = if *if_exists { "IF EXISTS " } else { "" };
            let cas = if *cascade { " CASCADE" } else { "" };
            format!("DROP SCHEMA {ex}{}{cas}", quote_ident(schema))
        }
        DdlStmt::CreateTable {
            schema,
            name,
            columns,
            pk_columns,
            uniques,
            temporals,
            fks,
            checks,
            partition_by,
        } => {
            let qtable = qualify_table(Some(schema), name);
            let mut defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
            let has_temporal_pk = temporals.iter().any(|(_, _, _, is_pk)| *is_pk);
            if !pk_columns.is_empty() && !has_temporal_pk {
                defs.push(format!("PRIMARY KEY ({})", format_ident_list(pk_columns)));
            }
            for (uq_name, cols) in uniques {
                defs.push(format!(
                    "CONSTRAINT {} UNIQUE ({})",
                    quote_ident(uq_name),
                    format_ident_list(cols)
                ));
            }
            for (tc_name, cols, range_col, is_pk) in temporals {
                let mut parts: Vec<String> = cols.iter().map(|c| quote_ident(c)).collect();
                parts.push(format!("{} WITHOUT OVERLAPS", quote_ident(range_col)));
                let kind = if *is_pk { "PRIMARY KEY" } else { "UNIQUE" };
                defs.push(format!(
                    "CONSTRAINT {} {kind} ({})",
                    quote_ident(tc_name),
                    parts.join(", ")
                ));
            }
            for fk in fks {
                let ref_q = qualify_table(
                    Some(fk.ref_schema.as_deref().unwrap_or(schema)),
                    &fk.ref_table,
                );
                let mut clause = format!(
                    "CONSTRAINT {} FOREIGN KEY ({}) REFERENCES {ref_q} ({})",
                    quote_ident(&fk.name),
                    format_ident_list(&fk.columns),
                    format_ident_list(&fk.ref_columns)
                );
                if let Some(on_del) = &fk.on_delete {
                    clause.push_str(" ON DELETE ");
                    clause.push_str(on_del);
                }
                defs.push(clause);
            }
            for (chk_name, expr_sql) in checks {
                defs.push(format!(
                    "CONSTRAINT {} CHECK ({expr_sql})",
                    quote_ident(chk_name)
                ));
            }
            let part_sql = match partition_by {
                Some((strat, pcols)) => {
                    format!(" PARTITION BY {strat} ({})", format_ident_list(pcols))
                }
                None => String::new(),
            };
            format!(
                "CREATE TABLE IF NOT EXISTS {qtable} ({}){part_sql}",
                defs.join(", ")
            )
        }
        DdlStmt::CreateTempScratch {
            name,
            columns,
            checks,
        } => {
            let mut defs: Vec<String> = columns.iter().map(format_column_ddl).collect();
            for (chk_name, expr_sql) in checks {
                defs.push(format!(
                    "CONSTRAINT {} CHECK ({expr_sql})",
                    quote_ident(chk_name)
                ));
            }
            format!(
                "CREATE TEMP TABLE {} ({}) ON COMMIT DROP",
                quote_ident(name),
                defs.join(", ")
            )
        }
        DdlStmt::CreatePartition {
            schema,
            parent,
            name,
            for_values,
            is_default,
        } => {
            let parent_ref = qualify_table(schema.as_deref(), parent);
            let part_ref = qualify_table(schema.as_deref(), name);
            let clause = if *is_default {
                "DEFAULT".to_string()
            } else {
                format!("FOR VALUES {}", for_values.as_deref().unwrap_or_default())
            };
            format!("CREATE TABLE IF NOT EXISTS {part_ref} PARTITION OF {parent_ref} {clause}")
        }
        DdlStmt::DropTable {
            schema,
            table,
            cascade,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let cas = if *cascade { " CASCADE" } else { "" };
            format!("DROP TABLE IF EXISTS {qtable}{cas}")
        }
        DdlStmt::RenameTable {
            schema,
            old_name,
            new_name,
        } => {
            let qold = qualify_table(Some(schema), old_name);
            format!("ALTER TABLE {qold} RENAME TO {}", quote_ident(new_name))
        }
        DdlStmt::AddColumn {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ADD COLUMN {}",
                format_column_ddl(column)
            )
        }
        DdlStmt::DropColumn {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} DROP COLUMN IF EXISTS {}",
                quote_ident(column)
            )
        }
        DdlStmt::RenameColumn {
            schema,
            table,
            old_name,
            new_name,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} RENAME COLUMN {} TO {}",
                quote_ident(old_name),
                quote_ident(new_name)
            )
        }
        DdlStmt::AlterColumnType {
            schema,
            table,
            column,
            new_type,
            using_sql,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let using = match using_sql {
                Some(u) => format!(" USING {u}"),
                None => String::new(),
            };
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} TYPE {}{using}",
                quote_ident(column),
                format_pg_type_sql(new_type)
            )
        }
        DdlStmt::AlterColumnExpression {
            schema,
            table,
            column,
            expr_sql,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} SET EXPRESSION AS ({expr_sql})",
                quote_ident(column)
            )
        }
        DdlStmt::AddColumnIdentity {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} ADD GENERATED BY DEFAULT AS IDENTITY",
                quote_ident(column)
            )
        }
        DdlStmt::DropColumnIdentity {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} DROP IDENTITY IF EXISTS",
                quote_ident(column)
            )
        }
        DdlStmt::AddTemporalConstraint {
            schema,
            table,
            name,
            columns,
            range_column,
            is_primary_key,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let mut parts: Vec<String> = columns.iter().map(|c| quote_ident(c)).collect();
            parts.push(format!("{} WITHOUT OVERLAPS", quote_ident(range_column)));
            let kind = if *is_primary_key {
                "PRIMARY KEY"
            } else {
                "UNIQUE"
            };
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} {kind} ({})",
                quote_ident(name),
                parts.join(", ")
            )
        }
        DdlStmt::SetColumnDefault {
            schema,
            table,
            column,
            default_sql,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} SET DEFAULT {default_sql}",
                quote_ident(column)
            )
        }
        DdlStmt::DropColumnDefault {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} DROP DEFAULT",
                quote_ident(column)
            )
        }
        DdlStmt::AddNotNullNotValid {
            schema,
            table,
            column,
            constraint_name,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} NOT NULL {} NOT VALID",
                quote_ident(constraint_name),
                quote_ident(column)
            )
        }
        DdlStmt::SetNotNull {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} SET NOT NULL",
                quote_ident(column)
            )
        }
        DdlStmt::DropNotNull {
            schema,
            table,
            column,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} DROP NOT NULL",
                quote_ident(column)
            )
        }
        DdlStmt::AddForeignKey {
            schema,
            table,
            fk,
            not_valid,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let ref_q = qualify_table(
                Some(fk.ref_schema.as_deref().unwrap_or(schema)),
                &fk.ref_table,
            );
            let on_del = match &fk.on_delete {
                Some(a) => format!(" ON DELETE {a}"),
                None => String::new(),
            };
            let nv = if *not_valid { " NOT VALID" } else { "" };
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} FOREIGN KEY ({}) REFERENCES {ref_q} ({}){on_del}{nv}",
                quote_ident(&fk.name),
                format_ident_list(&fk.columns),
                format_ident_list(&fk.ref_columns)
            )
        }
        DdlStmt::AddCheck {
            schema,
            table,
            name,
            expr_sql,
            not_valid,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let nv = if *not_valid { " NOT VALID" } else { "" };
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} CHECK ({expr_sql}){nv}",
                quote_ident(name)
            )
        }
        DdlStmt::AddUnique {
            schema,
            table,
            name,
            columns,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} UNIQUE ({})",
                quote_ident(name),
                format_ident_list(columns)
            )
        }
        DdlStmt::AddUniqueUsingIndex {
            schema,
            table,
            name,
            index_name,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} UNIQUE USING INDEX {}",
                quote_ident(name),
                quote_ident(index_name)
            )
        }
        DdlStmt::AddPrimaryKey {
            schema,
            table,
            name,
            columns,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ADD CONSTRAINT {} PRIMARY KEY ({})",
                quote_ident(name),
                format_ident_list(columns)
            )
        }
        DdlStmt::RestartIdentity {
            schema,
            table,
            column,
            start_with,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} ALTER COLUMN {} RESTART WITH {start_with}",
                quote_ident(column)
            )
        }
        DdlStmt::DropConstraint {
            schema,
            table,
            name,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} DROP CONSTRAINT IF EXISTS {}",
                quote_ident(name)
            )
        }
        DdlStmt::ValidateConstraint {
            schema,
            table,
            name,
        } => {
            let qtable = qualify_table(Some(schema), table);
            format!(
                "ALTER TABLE {qtable} VALIDATE CONSTRAINT {}",
                quote_ident(name)
            )
        }
        DdlStmt::CreateIndex {
            schema,
            table,
            name,
            columns,
            unique,
            concurrently,
            where_sql,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let uniq = if *unique { "UNIQUE " } else { "" };
            let conc = if *concurrently { "CONCURRENTLY " } else { "" };
            let where_clause = match where_sql {
                Some(w) => format!(" WHERE {w}"),
                None => String::new(),
            };
            format!(
                "CREATE {uniq}INDEX {conc}IF NOT EXISTS {} ON {qtable} ({}){where_clause}",
                quote_ident(name),
                format_ident_list(columns)
            )
        }
        DdlStmt::DropIndex {
            schema,
            name,
            concurrently,
        } => {
            let qidx = qualify_table(Some(schema), name);
            let conc = if *concurrently { "CONCURRENTLY " } else { "" };
            format!("DROP INDEX {conc}IF EXISTS {qidx}")
        }
        DdlStmt::AnalyzeTable { schema, table } => {
            format!("ANALYZE {}", qualify_table(Some(schema), table))
        }
        DdlStmt::EnableRls {
            schema,
            table,
            force,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let verb = if *force { "FORCE" } else { "ENABLE" };
            format!("ALTER TABLE {qtable} {verb} ROW LEVEL SECURITY")
        }
        DdlStmt::CreatePolicy {
            schema,
            table,
            name,
            using_sql,
            with_check_sql,
        } => {
            let qtable = qualify_table(Some(schema), table);
            let wc = match with_check_sql {
                Some(c) => format!(" WITH CHECK ({c})"),
                None => String::new(),
            };
            format!(
                "CREATE POLICY {} ON {qtable} USING ({using_sql}){wc}",
                quote_ident(name)
            )
        }
        DdlStmt::GrantSchema {
            schema,
            role,
            scope,
        } => {
            let qschema = quote_ident(schema);
            let qrole = quote_ident(role);
            match scope {
                GrantScope::SchemaUsage => format!("GRANT USAGE ON SCHEMA {qschema} TO {qrole}"),
                GrantScope::AllTables => {
                    format!("GRANT ALL ON ALL TABLES IN SCHEMA {qschema} TO {qrole}")
                }
                GrantScope::AllSequences => {
                    format!("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {qschema} TO {qrole}")
                }
            }
        }
        DdlStmt::DeallocateAll => "DEALLOCATE ALL".to_string(),
    }
}
