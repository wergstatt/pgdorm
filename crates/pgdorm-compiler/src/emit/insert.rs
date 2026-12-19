//! `INSERT`, `INSERT ... UNNEST` / `VALUES`, and `ON CONFLICT` emitters.

use pgdorm_ir::{quote_ident, PgType, Value};

use crate::ast::{
    InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, OnConflict, OnConflictAction,
};
use crate::compose::write_query_ast;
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
        } => w.write_currval(schema.as_deref(), table, column),
        InsertValue::Expr(expr) => w.write_expr(expr, 0, false),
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
    if stmt.columns.is_empty() && stmt.values.is_empty() {
        w.push_str("\nDEFAULT VALUES");
    } else {
        if !stmt.columns.is_empty() {
            w.write_ident_parens(&stmt.columns);
        }
        w.push_str("\nVALUES (");
        w.write_sep(&stmt.values, ", ", write_insert_value);
        w.push_str(")");
    }

    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(w, oc);
    }

    w.write_returning(&stmt.returning, false);
}

pub fn compile_insert(stmt: &InsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_insert(&mut w, stmt);
    w.finish()
}

#[derive(Clone, Copy)]
pub(crate) struct ColumnarSource<'a> {
    pub columns: &'a [String],
    pub column_types: &'a [PgType],
    pub column_arrays: &'a [Vec<Value>],
    pub column_defaults: &'a [Option<(Vec<bool>, Option<String>)>],
}

impl ColumnarSource<'_> {
    pub(crate) fn needs_values(&self) -> bool {
        self.column_types
            .iter()
            .any(|t| matches!(t, PgType::Array(_)))
            || self
                .column_defaults
                .iter()
                .any(|d| matches!(d, Some((_, None))))
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum ColumnarMode {
    Insert,
    MergeSource,
    ProbeCte,
}

fn write_values_rows(w: &mut SqlWriter, src: ColumnarSource<'_>, mode: ColumnarMode) {
    let row_count = src.column_arrays.first().map_or(0, Vec::len);
    for row_idx in 0..row_count {
        if row_idx > 0 {
            w.push_str(", ");
        }
        w.push_str("(");
        for (col_idx, (ty, arr)) in src
            .column_types
            .iter()
            .zip(src.column_arrays.iter())
            .enumerate()
        {
            if col_idx > 0 {
                w.push_str(", ");
            }
            if let Some(Some((provided, def_sql))) = src.column_defaults.get(col_idx) {
                if !provided[row_idx] {
                    if mode == ColumnarMode::ProbeCte {
                        match def_sql {
                            Some(sql) => {
                                w.push_str("(");
                                w.push_str(sql);
                                w.push_str(")::");
                                w.push_str(&ty.sql_name());
                            }
                            None => {
                                w.push_str("NULL::");
                                w.push_str(&ty.sql_name());
                            }
                        }
                    } else if mode == ColumnarMode::MergeSource {
                        match def_sql {
                            Some(sql) => {
                                w.push_str("(");
                                w.push_str(sql);
                                w.push_str(")::");
                                w.push_str(&ty.sql_name());
                            }
                            None => w.push_str("DEFAULT"),
                        }
                    } else {
                        w.push_str("DEFAULT");
                    }
                    continue;
                }
            }
            w.push_param(arr[row_idx].clone(), ty.clone());
        }
        w.push_str(")");
    }
}

pub(crate) fn write_columnar_values(
    w: &mut SqlWriter,
    src: ColumnarSource<'_>,
    mode: ColumnarMode,
) {
    match mode {
        ColumnarMode::Insert => {
            w.push_str("\nVALUES ");
            write_values_rows(w, src, mode);
            w.mark_uncacheable();
        }
        ColumnarMode::MergeSource => {
            w.push_str("(\n  SELECT * FROM (VALUES ");
            write_values_rows(w, src, mode);
            w.push_str(") AS u(");
            w.write_idents(src.columns);
            w.push_str(")\n)");
            w.mark_uncacheable();
        }
        ColumnarMode::ProbeCte => {
            w.push_str("SELECT _v.*, row_number() OVER () AS _cov_ord\nFROM (VALUES ");
            write_values_rows(w, src, mode);
            w.push_str(") AS _v(");
            w.write_idents(src.columns);
            w.push_str(")");
        }
    }
}

fn write_unnest_binds(w: &mut SqlWriter, src: ColumnarSource<'_>) {
    let mut unnest_arg_count = 0usize;
    for (i, (ty, arr)) in src
        .column_types
        .iter()
        .zip(src.column_arrays.iter())
        .enumerate()
    {
        if unnest_arg_count > 0 {
            w.push_str(", ");
        }
        w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
        unnest_arg_count += 1;

        if let Some(Some((provided, Some(_)))) = src.column_defaults.get(i) {
            w.push_str(", ");
            let mask_vals: Vec<Value> = provided.iter().copied().map(Value::Bool).collect();
            w.push_param(
                Value::Array(PgType::Bool, mask_vals),
                PgType::Array(Box::new(PgType::Bool)),
            );
            unnest_arg_count += 1;
        }
    }
}

pub(crate) fn write_columnar_unnest(
    w: &mut SqlWriter,
    src: ColumnarSource<'_>,
    mode: ColumnarMode,
) {
    let has_default_masks = src
        .column_defaults
        .iter()
        .any(|d| matches!(d, Some((_, Some(_)))));
    let named_cols = matches!(mode, ColumnarMode::MergeSource | ColumnarMode::ProbeCte);
    let (lead, nl, ord_col, order_tail) = match mode {
        ColumnarMode::Insert => ("\n", "\n", "ord", "\nORDER BY u.ord"),
        ColumnarMode::MergeSource => ("(\n  ", "\n  ", "ord", "\n  ORDER BY u.ord\n)"),
        ColumnarMode::ProbeCte => ("", "\n", "_cov_ord", ""),
    };
    w.push_str(lead);
    w.push_str("SELECT ");
    let mut ibuf = itoa::Buffer::new();
    for (i, col) in src.columns.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        if has_default_masks || !named_cols {
            let idx_str = ibuf.format(i);
            if let Some(Some((_, Some(def_sql)))) = src.column_defaults.get(i) {
                w.push_str("CASE WHEN u.p");
                w.push_str(idx_str);
                w.push_str(" THEN u.c");
                w.push_str(idx_str);
                if named_cols {
                    w.push_str(" ELSE (");
                    w.push_str(def_sql);
                    w.push_str(") END AS ");
                    w.push_str(&quote_ident(col));
                } else {
                    w.push_str(" ELSE ");
                    w.push_str(def_sql);
                    w.push_str(" END");
                }
            } else {
                w.push_str("u.c");
                w.push_str(idx_str);
                if named_cols {
                    w.push_str(" AS ");
                    w.push_str(&quote_ident(col));
                }
            }
        } else {
            w.push_str("u.");
            w.push_str(&quote_ident(col));
        }
    }
    if mode == ColumnarMode::ProbeCte {
        w.push_str(", u._cov_ord");
    }
    w.push_str(nl);
    w.push_str("FROM unnest(");
    write_unnest_binds(w, src);
    w.push_str(") WITH ORDINALITY AS u(");
    if has_default_masks || !named_cols {
        for i in 0..src.columns.len() {
            if i > 0 {
                w.push_str(", ");
            }
            let idx_str = ibuf.format(i);
            w.push_str("c");
            w.push_str(idx_str);
            if let Some(Some((_, Some(_)))) = src.column_defaults.get(i) {
                w.push_str(", p");
                w.push_str(idx_str);
            }
        }
    } else {
        w.write_idents(src.columns);
    }
    w.push_str(", ");
    w.push_str(ord_col);
    w.push_str(")");
    w.push_str(order_tail);
}

pub(crate) fn write_insert_many(w: &mut SqlWriter, stmt: &InsertManyStmt) {
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if !stmt.columns.is_empty() {
        w.write_ident_parens(&stmt.columns);
    }

    // PostgreSQL `unnest()` flattens multidimensional arrays and forbids jagged lengths, and
    // server-managed defaults without a SQL expression require literal `DEFAULT` in `VALUES`.
    let src = ColumnarSource {
        columns: &stmt.columns,
        column_types: &stmt.column_types,
        column_arrays: &stmt.column_arrays,
        column_defaults: &stmt.column_defaults,
    };
    if src.needs_values() {
        write_columnar_values(w, src, ColumnarMode::Insert);
    } else {
        write_columnar_unnest(w, src, ColumnarMode::Insert);
    }
    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(w, oc);
    }
    w.write_returning(&stmt.returning, false);
}

pub fn compile_insert_many(stmt: &InsertManyStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_insert_many(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_insert_from_select(w: &mut SqlWriter, stmt: &InsertFromSelectStmt) {
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if !stmt.columns.is_empty() {
        w.write_ident_parens(&stmt.columns);
    }
    w.push_str("\n");
    write_query_ast(w, &stmt.source);
    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(w, oc);
    }
    w.write_returning(&stmt.returning, false);
}

pub fn compile_insert_from_select(stmt: &InsertFromSelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_insert_from_select(&mut w, stmt);
    w.finish()
}

#[cfg(test)]
mod insert_tests {
    use super::*;
    use crate::ast::{
        BinOp, Expr, OnConflict, OnConflictAction, ReturningItem, SelectColumn, SelectItem,
        SelectStmt, UpdateValue,
    };
    use crate::compose::QueryAst;
    use pgdorm_ir::{PgType, Value};

    #[test]
    fn emits_insert_from_select_with_unified_param_numbering() {
        let sel = SelectStmt {
            schema: None,
            table: "src".into(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![
                SelectItem::Column(SelectColumn {
                    table: None,
                    name: "id".into(),
                }),
                SelectItem::Column(SelectColumn {
                    table: None,
                    name: "name".into(),
                }),
            ],
            joins: vec![],
            filter: Some(Expr::Binary {
                left: Box::new(Expr::Column {
                    table: None,
                    name: "active".into(),
                }),
                op: BinOp::Eq,
                right: Box::new(Expr::Param {
                    value: Value::Bool(true),
                    pg_type: PgType::Bool,
                }),
            }),
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        };
        let q = compile_insert_from_select(&InsertFromSelectStmt {
            schema: Some("public".into()),
            table: "dst".into(),
            columns: vec!["dst_id".into(), "label".into()],
            source: QueryAst::Select(Box::new(sel)),
            on_conflict: Some(OnConflict {
                target_columns: vec!["dst_id".into()],
                action: OnConflictAction::DoUpdate {
                    sets: vec![(
                        "label".into(),
                        UpdateValue::Expr(Expr::Excluded("label".into())),
                    )],
                    where_clause: Some(Box::new(Expr::Binary {
                        left: Box::new(Expr::Column {
                            table: Some("dst".into()),
                            name: "label".into(),
                        }),
                        op: BinOp::Ne,
                        right: Box::new(Expr::Param {
                            value: Value::Text("locked".into()),
                            pg_type: PgType::Text,
                        }),
                    })),
                },
            }),
            returning: vec![ReturningItem::Column("dst_id".into())],
            tag: Some("dst.sync".into()),
        });
        assert!(q.sql.starts_with(
            "INSERT INTO public.dst (dst_id, label)\nSELECT id, name\nFROM src\nWHERE active = $1"
        ));
        assert!(q.sql.contains("WHERE dst.label <> $2"));
        assert!(q.sql.ends_with("\nRETURNING dst_id\n/* op:dst.sync */"));
        assert_eq!(q.params.len(), 2);
    }
}

pub fn compile_type_table_seed(
    schema: Option<&str>,
    table: &str,
    pk_column: &str,
    pk_type: &PgType,
    seeds: &[(Value, String)],
) -> CompiledQuery {
    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();
    let q_pk = quote_ident(pk_column);
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(schema, table));
    w.push_str(" (");
    w.push_str(&q_pk);
    w.push_str(", code)\nVALUES ");
    w.write_sep(seeds, ", ", |w, (pk_val, code)| {
        w.push_str("(");
        w.push_param(pk_val.clone(), pk_type.clone());
        w.push_str(", ");
        w.push_param(Value::Text(code.clone()), PgType::Text);
        w.push_str(")");
    });
    w.push_str("\nON CONFLICT (");
    w.push_str(&q_pk);
    w.push_str(") DO NOTHING");
    w.finish()
}

pub fn compile_type_table_prune(
    schema: Option<&str>,
    table: &str,
    pk_column: &str,
    pk_type: &PgType,
    keep_pks: &[Value],
) -> CompiledQuery {
    let mut w = SqlWriter::new(None);
    w.mark_uncacheable();
    let q_pk = quote_ident(pk_column);
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(schema, table));
    w.push_str("\nWHERE ");
    w.push_str(&q_pk);
    w.push_str(" <> ALL(");
    w.push_param(
        Value::Array(pk_type.clone(), keep_pks.to_vec()),
        PgType::Array(Box::new(pk_type.clone())),
    );
    w.push_str(")");
    w.finish()
}

#[cfg(test)]
mod type_seed_tests {
    use super::*;

    #[test]
    fn emits_type_table_seed_and_prune() {
        let q = compile_type_table_seed(
            Some("dorm"),
            "room_type",
            "room_type_id",
            &PgType::Int4,
            &[
                (Value::Int4(1), "suite".into()),
                (Value::Int4(2), "loft".into()),
            ],
        );
        assert!(!q.is_safe_to_cache_prepared);
        assert_eq!(
            q.sql,
            "INSERT INTO dorm.room_type (room_type_id, code)\nVALUES ($1, $2), ($3, $4)\nON CONFLICT (room_type_id) DO NOTHING"
        );
        let p = compile_type_table_prune(
            Some("dorm"),
            "room_type",
            "room_type_id",
            &PgType::Int4,
            &[Value::Int4(1), Value::Int4(2)],
        );
        assert!(!p.is_safe_to_cache_prepared);
        assert_eq!(
            p.sql,
            "DELETE FROM dorm.room_type\nWHERE room_type_id <> ALL($1)"
        );
    }
}
