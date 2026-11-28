//! UPDATE, DELETE, and MERGE SQL emitters.

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    DeleteStmt, MergeAction, MergeReturningItem, MergeSource, MergeStmt, UpdateStmt, UpdateValue,
};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::write_select;
use crate::writer::{CompiledQuery, SqlWriter};

pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.sets.len() == 1 {
        let (col, val) = &stmt.sets[0];
        w.push_str("\nSET ");
        w.push_str(&quote_ident(col));
        w.push_str(" = ");
        match val {
            UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
            UpdateValue::Expr(expr) => w.write_expr(expr, 0, false),
        }
    } else {
        w.push_str("\nSET\n");
        for (i, (col, val)) in stmt.sets.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            w.push_str(&quote_ident(col));
            w.push_str(" = ");
            match val {
                UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
                UpdateValue::Expr(expr) => w.write_expr(expr, 0, false),
            }
        }
    }
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_merge(stmt: &MergeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.target_schema.clone();
    w.push_str("MERGE INTO ");
    w.push_str(&qualify_table(
        stmt.target_schema.as_deref(),
        &stmt.target_table,
    ));
    w.push_str(" AS t\nUSING ");
    let mut source_is_temp = false;
    match &stmt.source {
        MergeSource::Table {
            schema,
            table,
            is_temp,
        } => {
            source_is_temp = *is_temp;
            let src_schema = if *is_temp {
                Some("pg_temp")
            } else {
                schema.as_deref()
            };
            w.push_str(&qualify_table(src_schema, table));
        }
        MergeSource::Unnest {
            columns,
            column_types,
            column_arrays,
        } => {
            w.push_str("(\n  SELECT ");
            for (i, col) in columns.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str("u.");
                w.push_str(&quote_ident(col));
            }
            w.push_str("\n  FROM unnest(");
            for (i, (ty, arr)) in column_types.iter().zip(column_arrays.iter()).enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                let arr_ty = PgType::Array(Box::new(ty.clone()));
                w.push_param(Value::Array(ty.clone(), arr.clone()), arr_ty);
            }
            w.push_str(") WITH ORDINALITY AS u(");
            for (i, col) in columns.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
            w.push_str(", ord)\n  ORDER BY u.ord\n)");
        }
        MergeSource::Select(sub) => {
            w.push_str("(\n");
            write_select(&mut w, sub);
            w.push_str("\n)");
        }
    }
    w.push_str(" AS s\nON ");
    for (i, (tcol, scol)) in stmt.on.iter().enumerate() {
        if i > 0 {
            w.push_str(" AND ");
        }
        w.push_str("t.");
        w.push_str(&quote_ident(tcol));
        w.push_str(" = s.");
        w.push_str(&quote_ident(scol));
    }
    if let Some(tf) = &stmt.target_filter {
        w.push_str(" AND (");
        w.write_expr(tf, 0, true);
        w.push_str(")");
    }

    for clause in &stmt.clauses {
        if clause.matched {
            w.push_str("\nWHEN MATCHED THEN\n");
        } else {
            w.push_str("\nWHEN NOT MATCHED THEN\n");
        }
        match &clause.action {
            MergeAction::Update { sets } => {
                if sets.len() == 1 {
                    let (tc, sc) = &sets[0];
                    w.push_str("  UPDATE SET ");
                    w.push_str(&quote_ident(tc));
                    w.push_str(" = s.");
                    w.push_str(&quote_ident(sc));
                } else {
                    w.push_str("  UPDATE SET\n");
                    for (i, (tc, sc)) in sets.iter().enumerate() {
                        if i > 0 {
                            w.push_str(",\n");
                        }
                        w.push_str("    ");
                        w.push_str(&quote_ident(tc));
                        w.push_str(" = s.");
                        w.push_str(&quote_ident(sc));
                    }
                }
            }
            MergeAction::Insert { columns } => {
                w.push_str("  INSERT (");
                for (i, (tc, _)) in columns.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    w.push_str(&quote_ident(tc));
                }
                w.push_str(")\n  VALUES (");
                for (i, (_, sc)) in columns.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    w.push_str("s.");
                    w.push_str(&quote_ident(sc));
                }
                w.push_str(")");
            }
            MergeAction::Delete => w.push_str("  DELETE"),
            MergeAction::DoNothing => w.push_str("  DO NOTHING"),
        }
    }

    if !stmt.returning.is_empty() {
        w.push_str("\nRETURNING ");
        for (i, item) in stmt.returning.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            match item {
                MergeReturningItem::MergeAction => w.push_str("merge_action()"),
                MergeReturningItem::TargetCol(c) => {
                    w.push_str("t.");
                    w.push_str(&quote_ident(c));
                }
                MergeReturningItem::Old(c) => {
                    w.push_str("OLD.");
                    w.push_str(&quote_ident(c));
                }
                MergeReturningItem::New(c) => {
                    w.push_str("NEW.");
                    w.push_str(&quote_ident(c));
                }
            }
        }
    }

    if source_is_temp {
        w.mark_uncacheable();
    }
    w.finish()
}
