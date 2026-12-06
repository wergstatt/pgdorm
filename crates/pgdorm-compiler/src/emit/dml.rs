//! UPDATE, DELETE, and MERGE SQL emitters.

use pgdorm_ir::Value;

use crate::ast::{
    DeleteStmt, FromTable, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, UpdateStmt,
};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::write_select;
use crate::writer::{CompiledQuery, SqlWriter};

fn write_from_tables(w: &mut SqlWriter, kw: &str, tables: &[FromTable]) {
    if tables.is_empty() {
        return;
    }
    w.push_str(kw);
    w.write_sep(tables, ", ", |w, t| {
        let eff_schema = t.schema.as_deref().or(if t.is_cte_ref {
            None
        } else {
            w.default_schema.as_deref()
        });
        w.push_str(&qualify_table(eff_schema, &t.table));
        if let Some(alias) = &t.alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    });
}

pub(crate) fn write_update(w: &mut SqlWriter, stmt: &UpdateStmt) {
    let qualify = !stmt.from.is_empty();
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    w.write_assignments("\nSET", "  ", &stmt.sets, qualify);
    write_from_tables(w, "\nFROM ", &stmt.from);
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }
    w.write_returning(&stmt.returning);
}

pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_update(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_delete(w: &mut SqlWriter, stmt: &DeleteStmt) {
    let qualify = !stmt.using.is_empty();
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    write_from_tables(w, "\nUSING ", &stmt.using);
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }
    w.write_returning(&stmt.returning);
}

pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_delete(&mut w, stmt);
    w.finish()
}

fn write_merge_source(w: &mut SqlWriter, source: &MergeSource) -> bool {
    match source {
        MergeSource::Table {
            schema,
            table,
            is_temp,
        } => {
            let src_schema = if *is_temp {
                Some("pg_temp")
            } else {
                schema.as_deref()
            };
            w.push_str(&qualify_table(src_schema, table));
            *is_temp
        }
        MergeSource::Unnest {
            columns,
            column_types,
            column_arrays,
            ..
        } => {
            w.push_str("(\n  SELECT ");
            w.write_sep(columns, ", ", |w, col| {
                w.push_str("u.");
                w.push_str(&quote_ident(col));
            });
            w.push_str("\n  FROM unnest(");
            for (i, (ty, arr)) in column_types.iter().zip(column_arrays.iter()).enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
            }
            w.push_str(") WITH ORDINALITY AS u(");
            w.write_idents(columns);
            w.push_str(", ord)\n  ORDER BY u.ord\n)");
            false
        }
        MergeSource::Select(sub) => {
            w.push_str("(\n");
            write_select(w, sub);
            w.push_str("\n)");
            false
        }
    }
}

fn write_merge_value(w: &mut SqlWriter, val: &MergeValue) {
    match val {
        MergeValue::SourceCol(sc) => {
            w.push_str("s.");
            w.push_str(&quote_ident(sc));
        }
        MergeValue::Expr(expr) => w.write_expr(expr, 0, true),
    }
}

fn write_merge_clause(w: &mut SqlWriter, clause: &MergeClause) {
    w.push_str(if clause.matched {
        "\nWHEN MATCHED THEN\n"
    } else {
        "\nWHEN NOT MATCHED THEN\n"
    });
    match &clause.action {
        MergeAction::Update { sets } => {
            w.write_assignments_with("  UPDATE SET", "    ", sets, |w, (tc, val)| {
                w.push_str(&quote_ident(tc));
                w.push_str(" = ");
                write_merge_value(w, val);
            });
        }
        MergeAction::Insert { columns } => {
            w.push_str("  INSERT (");
            w.write_sep(columns, ", ", |w, (tc, _)| w.push_str(&quote_ident(tc)));
            w.push_str(")\n  VALUES (");
            w.write_sep(columns, ", ", |w, (_, val)| write_merge_value(w, val));
            w.push_str(")");
        }
        MergeAction::Delete => w.push_str("  DELETE"),
        MergeAction::DoNothing => w.push_str("  DO NOTHING"),
    }
}

fn write_merge_returning(w: &mut SqlWriter, returning: &[MergeReturningItem]) {
    if returning.is_empty() {
        return;
    }
    let sep = if returning.len() > 3 {
        w.push_str("\nRETURNING\n  ");
        ",\n  "
    } else {
        w.push_str("\nRETURNING ");
        ", "
    };
    w.write_sep(returning, sep, |w, item| match item {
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
        MergeReturningItem::Expr { expr, alias } => {
            w.write_expr(expr, 0, false);
            if let Some(a) = alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(a));
            }
        }
    });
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
    let source_is_temp = write_merge_source(&mut w, &stmt.source);
    w.push_str(" AS s\nON ");
    w.write_sep(&stmt.on, " AND ", |w, (tcol, scol)| {
        w.push_str("t.");
        w.push_str(&quote_ident(tcol));
        w.push_str(" = s.");
        w.push_str(&quote_ident(scol));
    });
    if let Some(tf) = &stmt.target_filter {
        w.push_str(" AND (");
        w.write_expr(tf, 0, true);
        w.push_str(")");
    }
    let source_table: Option<&str> = match &stmt.source {
        MergeSource::Table { table, .. } => Some(table.as_str()),
        MergeSource::Unnest { table, .. } => table.as_deref(),
        MergeSource::Select(sub) => sub.table_alias.as_deref().or(Some(sub.table.as_str())),
    };
    if let Some(src_tbl) = source_table {
        w.table_aliases.push((src_tbl.to_owned(), "s"));
    }
    if source_table != Some(stmt.target_table.as_str()) {
        w.table_aliases.push((stmt.target_table.clone(), "t"));
    }
    for clause in &stmt.clauses {
        write_merge_clause(&mut w, clause);
    }
    write_merge_returning(&mut w, &stmt.returning);
    if source_is_temp {
        w.mark_uncacheable();
    }
    w.finish()
}

pub fn compile_explain(query: &CompiledQuery, analyze: bool, buffers: bool) -> CompiledQuery {
    let mut opts = vec!["FORMAT JSON"];
    if analyze {
        opts.push("ANALYZE");
    }
    if buffers {
        opts.push("BUFFERS");
    }
    CompiledQuery {
        sql: format!("EXPLAIN ({})\n{}", opts.join(", "), query.sql),
        shape_hash: 0,
        param_types: query.param_types.clone(),
        params: query.params.clone(),
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: false,
        requires_pg19: query.requires_pg19,
        temp_init_key: None,
        op_tag: query.op_tag.clone(),
        result_formats: Vec::new(),
        statement_timeout_ms: query.statement_timeout_ms,
    }
}
