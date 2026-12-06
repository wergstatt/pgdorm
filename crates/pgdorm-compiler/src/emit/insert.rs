//! `INSERT`, `INSERT ... UNNEST` / `VALUES`, and `ON CONFLICT` emitters.

use pgdorm_ir::{PgType, Value};

use crate::ast::{InsertManyStmt, InsertStmt, InsertValue, OnConflict, OnConflictAction};
use crate::ddl::qualify_table;
use crate::writer::{CompiledQuery, SqlWriter};

pub(crate) fn write_insert_value(w: &mut SqlWriter, item: &InsertValue) {
    match item {
        InsertValue::Param(val, ty) => w.push_param(val.clone(), ty.clone()),
        InsertValue::ParamSlot(name, ty) => w.push_param_slot(name.clone(), ty.clone()),
        InsertValue::Currval {
            schema,
            table,
            column,
        } => {
            let rel = qualify_table(schema.as_deref(), table).replace('\'', "''");
            let col = column.replace('\'', "''");
            w.push_str("currval(pg_get_serial_sequence('");
            w.push_str(&rel);
            w.push_str("', '");
            w.push_str(&col);
            w.push_str("'))");
        }
    }
}

pub(crate) fn write_on_conflict(w: &mut SqlWriter, oc: &OnConflict) {
    w.push_str("\nON CONFLICT");
    if !oc.target_columns.is_empty() {
        w.push_str(" (");
        w.write_idents(&oc.target_columns);
        w.push_str(")");
    }
    match &oc.action {
        OnConflictAction::DoNothing => w.push_str(" DO NOTHING"),
        OnConflictAction::DoUpdate { sets, where_clause } => {
            w.write_assignments(" DO UPDATE SET", "  ", sets, true);
            if let Some(cond) = where_clause {
                w.push_str("\nWHERE ");
                w.write_expr(cond, 0, true);
            }
        }
        OnConflictAction::DoSelect { lock } => {
            w.requires_pg19 = true;
            w.push_str(" DO SELECT");
            if let Some(lm) = lock {
                w.push_str(" ");
                w.push_str(lm.as_sql());
            }
        }
    }
}

pub(crate) fn write_insert(w: &mut SqlWriter, stmt: &InsertStmt) {
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.columns.is_empty() {
        w.push_str("\nDEFAULT VALUES");
    } else {
        w.write_ident_parens(&stmt.columns);
        w.push_str("\nVALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")");
    }

    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(w, oc);
    }

    w.write_returning(&stmt.returning);
}

pub fn compile_insert(stmt: &InsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_insert(&mut w, stmt);
    w.finish()
}

fn write_insert_many_values(w: &mut SqlWriter, stmt: &InsertManyStmt) {
    let row_count = stmt.column_arrays.first().map_or(0, Vec::len);
    w.push_str("\nVALUES ");
    for row_idx in 0..row_count {
        if row_idx > 0 {
            w.push_str(", ");
        }
        w.push_str("(");
        for (col_idx, (ty, arr)) in stmt
            .column_types
            .iter()
            .zip(stmt.column_arrays.iter())
            .enumerate()
        {
            if col_idx > 0 {
                w.push_str(", ");
            }
            let is_omitted = stmt
                .column_defaults
                .get(col_idx)
                .and_then(|d| d.as_ref())
                .is_some_and(|(provided, _)| !provided[row_idx]);
            if is_omitted {
                w.push_str("DEFAULT");
            } else {
                w.push_param(arr[row_idx].clone(), ty.clone());
            }
        }
        w.push_str(")");
    }
    w.mark_uncacheable();
}

fn write_insert_many_unnest(w: &mut SqlWriter, stmt: &InsertManyStmt) {
    w.push_str("\nSELECT ");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        if let Some(Some((_, Some(def_sql)))) = stmt.column_defaults.get(i) {
            w.push_str(&format!("CASE WHEN u.p{i} THEN u.c{i} ELSE {def_sql} END"));
        } else {
            w.push_str(&format!("u.c{i}"));
        }
    }
    w.push_str("\nFROM unnest(");
    let mut unnest_arg_count = 0usize;
    for (i, (ty, arr)) in stmt
        .column_types
        .iter()
        .zip(stmt.column_arrays.iter())
        .enumerate()
    {
        if unnest_arg_count > 0 {
            w.push_str(", ");
        }
        w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
        unnest_arg_count += 1;

        if let Some(Some((provided, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(", ");
            let mask_vals: Vec<Value> = provided.iter().copied().map(Value::Bool).collect();
            w.push_param(
                Value::Array(PgType::Bool, mask_vals),
                PgType::Array(Box::new(PgType::Bool)),
            );
            unnest_arg_count += 1;
        }
    }
    w.push_str(") WITH ORDINALITY AS u(");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("c{i}"));
        if let Some(Some((_, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(&format!(", p{i}"));
        }
    }
    w.push_str(", ord)\nORDER BY u.ord");
}

pub fn compile_insert_many(stmt: &InsertManyStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    w.write_ident_parens(&stmt.columns);

    // PostgreSQL `unnest()` flattens multidimensional arrays and forbids jagged lengths, and
    // server-managed defaults without a SQL expression require literal `DEFAULT` in `VALUES`.
    let needs_values = stmt
        .column_types
        .iter()
        .any(|t| matches!(t, PgType::Array(_)))
        || stmt
            .column_defaults
            .iter()
            .any(|d| matches!(d, Some((_, None))));
    if needs_values {
        write_insert_many_values(&mut w, stmt);
    } else {
        write_insert_many_unnest(&mut w, stmt);
    }
    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(&mut w, oc);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}
