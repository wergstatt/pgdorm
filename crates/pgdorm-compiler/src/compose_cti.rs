//! Typed 1-RTT CTI writable-CTE inserts and subtype promotions emitted through `SqlWriter`.

use pgdorm_ir::{PgType, Value};

use crate::ast::InsertValue;
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::write_insert_value;
use crate::writer::{CompiledQuery, SqlWriter};

#[derive(Debug, Clone)]
pub struct CtiInsertStep {
    pub schema: Option<String>,
    pub table: String,
    pub pk_name: String,
    pub disc_name: Option<String>,
    pub extra_cols: Vec<(String, Value, PgType)>,
    pub returning_cols: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct CtiInsertStmt {
    pub root_schema: Option<String>,
    pub root_table: String,
    pub root_cols: Vec<String>,
    pub root_values: Vec<InsertValue>,
    pub root_returning_cols: Vec<String>,
    pub steps: Vec<CtiInsertStep>,
    /// `(cte_alias, column_name)` pairs for the final joined `SELECT`, empty if no `RETURNING`.
    pub returning: Vec<(String, String)>,
    pub tag: Option<String>,
}

fn write_cti_step(
    w: &mut SqlWriter,
    step: &CtiInsertStep,
    prev_alias: &str,
    emit_returning: bool,
    indent: &str,
) {
    w.push_str(indent);
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(step.schema.as_deref(), &step.table));
    w.push_str(" (");
    w.push_str(&quote_ident(&step.pk_name));
    if let Some(disc) = &step.disc_name {
        w.push_str(", ");
        w.push_str(&quote_ident(disc));
    }
    for (col, _, _) in &step.extra_cols {
        w.push_str(", ");
        w.push_str(&quote_ident(col));
    }
    w.push_str(")\n");
    w.push_str(indent);
    w.push_str("SELECT ");
    w.push_str(&quote_ident(&step.pk_name));
    if let Some(disc) = &step.disc_name {
        w.push_str(", ");
        w.push_str(&quote_ident(disc));
    }
    for (_, val, ty) in &step.extra_cols {
        w.push_str(", ");
        w.push_param(val.clone(), ty.clone());
    }
    w.push_str("\n");
    w.push_str(indent);
    w.push_str("FROM ");
    w.push_str(&quote_ident(prev_alias));
    if emit_returning {
        w.push_str("\n");
        w.push_str(indent);
        w.push_str("RETURNING ");
        w.write_idents(&step.returning_cols);
    }
}

fn write_aliased_select(w: &mut SqlWriter, items: &[(String, String)]) {
    w.push_str("SELECT ");
    w.write_sep(items, ", ", |w, (alias, col)| {
        w.push_str(&quote_ident(alias));
        w.push_str(".");
        w.push_str(&quote_ident(col));
    });
}

/// Compile a 1-RTT atomic multi-table CTI INSERT via writable CTEs directly in `SqlWriter` (M1).
pub fn compile_cti_insert(stmt: &CtiInsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("WITH _pgdorm_cti_0 AS (\n  INSERT INTO ");
    w.push_str(&qualify_table(
        stmt.root_schema.as_deref(),
        &stmt.root_table,
    ));
    w.push_str(" (");
    w.write_idents(&stmt.root_cols);
    w.push_str(")\n  VALUES (");
    w.write_sep(&stmt.root_values, ", ", write_insert_value);
    w.push_str(")\n  RETURNING ");
    w.write_idents(&stmt.root_returning_cols);
    w.push_str("\n)");

    let has_ret = !stmt.returning.is_empty();
    let cte_step_count = if has_ret {
        stmt.steps.len()
    } else {
        stmt.steps.len().saturating_sub(1)
    };

    for (idx, step) in stmt.steps.iter().take(cte_step_count).enumerate() {
        let alias = format!("_pgdorm_cti_{}", idx + 1);
        let prev = format!("_pgdorm_cti_{idx}");
        w.push_str(", ");
        w.push_str(&quote_ident(&alias));
        w.push_str(" AS (\n");
        write_cti_step(&mut w, step, &prev, true, "  ");
        w.push_str("\n)");
    }

    if has_ret {
        w.push_str("\n");
        write_aliased_select(&mut w, &stmt.returning);
        w.push_str("\nFROM _pgdorm_cti_0");
        for (idx, step) in stmt.steps.iter().enumerate() {
            let alias = format!("_pgdorm_cti_{}", idx + 1);
            w.push_str("\nJOIN ");
            w.push_str(&quote_ident(&alias));
            w.push_str(" USING (");
            w.push_str(&quote_ident(&step.pk_name));
            w.push_str(")");
        }
    } else if let Some(last) = stmt.steps.last() {
        let prev = format!("_pgdorm_cti_{}", stmt.steps.len() - 1);
        w.push_str("\n");
        write_cti_step(&mut w, last, &prev, false, "");
    }
    w.finish()
}

#[derive(Debug, Clone)]
pub struct InsertSubtypeStmt {
    pub schema: Option<String>,
    pub table: String,
    pub pk_name: String,
    pub columns: Vec<String>,
    pub values: Vec<InsertValue>,
    pub sub_returning_cols: Vec<String>,
    pub ancestors: Vec<(Option<String>, String)>,
    /// When `hydrate_table` is true, `(alias_or_table, col)` for `WITH "_pgdorm_sub" AS (...) SELECT ...`.
    /// Otherwise plain `RETURNING col, ...`.
    pub hydrate_table: bool,
    pub returning: Vec<(String, String)>,
    pub tag: Option<String>,
}

/// Compile a 1-RTT CTI subtype promotion (`pg.insert_subtype`) directly in `SqlWriter` (M1).
pub fn compile_insert_subtype(stmt: &InsertSubtypeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let q_sub = qualify_table(stmt.schema.as_deref(), &stmt.table);
    if !stmt.returning.is_empty() && stmt.hydrate_table {
        w.push_str("WITH _pgdorm_sub AS (\n  INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        w.write_idents(&stmt.columns);
        w.push_str(")\n  VALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")\n  RETURNING ");
        w.write_idents(&stmt.sub_returning_cols);
        w.push_str("\n)\n");
        write_aliased_select(&mut w, &stmt.returning);
        w.push_str("\nFROM _pgdorm_sub");
        for (anc_schema, anc_table) in &stmt.ancestors {
            w.push_str("\nJOIN ");
            w.push_str(&qualify_table(anc_schema.as_deref(), anc_table));
            w.push_str(" USING (");
            w.push_str(&quote_ident(&stmt.pk_name));
            w.push_str(")");
        }
    } else {
        w.push_str("INSERT INTO ");
        w.push_str(&q_sub);
        w.push_str(" (");
        w.write_idents(&stmt.columns);
        w.push_str(")\nVALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")");
        if !stmt.returning.is_empty() {
            w.push_str("\nRETURNING ");
            w.write_sep(&stmt.returning, ", ", |w, (_, col)| {
                w.push_str(&quote_ident(col))
            });
        }
    }
    w.finish()
}
