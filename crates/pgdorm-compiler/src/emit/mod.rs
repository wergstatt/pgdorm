//! Statement emitters (`SELECT`, `INSERT`, `UNNEST`, `UPDATE`, `DELETE`, `MERGE`, `EXPLAIN`).

use pgdorm_ir::{PgType, Value};

use crate::ast::{RowLockWait, SelectStmt};
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::{compute_shape_hash, CompiledQuery, OrderQualify, SqlWriter};

mod dml;
mod insert;
mod insert_select;
mod json_server;
mod qualify;
mod select;
mod type_seed;
pub use dml::{compile_delete, compile_explain, compile_merge, compile_update};
pub(crate) use dml::{write_delete, write_update};
pub use insert::{compile_insert, compile_insert_many};
pub(crate) use insert::{write_insert, write_insert_value, write_on_conflict};
pub use insert_select::compile_insert_from_select;
pub(crate) use insert_select::write_insert_from_select;
pub use json_server::wrap_server_json;
use qualify::write_select_with_qualify;
use select::{write_group_by_clause, write_join_clause, write_select_projection};
pub use type_seed::{compile_type_table_prune, compile_type_table_seed};

pub(super) fn write_select_body(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    include_tail: bool,
    force_qualify: bool,
    exists_one: bool,
) {
    let qualify = force_qualify || !stmt.joins.is_empty() || stmt.table_alias.is_some();
    let select_cache = write_select_projection(
        w,
        &stmt.items,
        qualify,
        exists_one,
        !stmt.group_by.is_empty(),
    );
    if !stmt.table.is_empty() {
        let eff_schema = stmt.schema.as_deref().or(if stmt.is_cte_ref {
            None
        } else {
            w.default_schema.as_deref()
        });
        let q = qualify_table(eff_schema, &stmt.table);
        w.push_str("\nFROM ");
        w.push_str(&q);
        if let Some(alias) = &stmt.table_alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    }

    for j in &stmt.joins {
        write_join_clause(w, j);
    }

    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }

    write_group_by_clause(w, &stmt.group_by, qualify, &select_cache);

    if let Some(having) = &stmt.having {
        w.push_str("\nHAVING ");
        w.write_expr(having, 0, qualify);
    }

    if include_tail {
        write_select_tail(w, stmt, qualify);
    }
}

pub(super) fn write_select_tail(w: &mut SqlWriter, stmt: &SelectStmt, qualify: bool) {
    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        let q = if qualify {
            OrderQualify::Table
        } else {
            OrderQualify::None
        };
        w.write_order_by(&stmt.order_by, q);
    }

    if let Some(limit) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(limit), PgType::Int8);
    }

    if let Some(lock) = &stmt.for_lock {
        w.push_str("\n");
        w.push_str(lock.mode.as_sql());
        if !lock.of_tables.is_empty() {
            w.push_str(" OF ");
            w.write_idents(&lock.of_tables);
        }
        match lock.wait {
            RowLockWait::Wait => {}
            RowLockWait::Nowait => w.push_str(" NOWAIT"),
            RowLockWait::SkipLocked => w.push_str(" SKIP LOCKED"),
        }
    }
}

pub(crate) fn write_select(w: &mut SqlWriter, stmt: &SelectStmt) {
    write_select_inner(w, stmt, false, false);
}

pub(crate) fn write_select_subquery(w: &mut SqlWriter, stmt: &SelectStmt, exists_one: bool) {
    write_select_inner(w, stmt, true, exists_one);
}

fn write_select_inner(w: &mut SqlWriter, stmt: &SelectStmt, force_qualify: bool, exists_one: bool) {
    if let Some(qualify_expr) = &stmt.qualify {
        write_select_with_qualify(w, stmt, qualify_expr, force_qualify, exists_one);
    } else {
        write_select_body(w, stmt, true, force_qualify, exists_one);
    }
}

pub fn compile_select(stmt: &SelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_select(&mut w, stmt);
    w.finish()
}

/// Compile an idempotent `TypeTable` seed upsert (`INSERT ... VALUES ... ON CONFLICT DO UPDATE`).
#[doc(hidden)]
pub fn compile_raw(
    sql: String,
    params: Vec<Value>,
    param_types: Vec<PgType>,
    cache_prepared: bool,
) -> CompiledQuery {
    let shape_hash = if cache_prepared {
        compute_shape_hash(&sql, &param_types)
    } else {
        0
    };
    CompiledQuery {
        sql,
        shape_hash,
        param_types,
        params,
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: cache_prepared,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{
        BinOp, Expr, InsertManyStmt, InsertStmt, InsertValue, LockMode, OnConflict,
        OnConflictAction, OrderBy, ReturningItem, SelectColumn, SelectItem,
    };

    #[test]
    fn shape_hash_is_invariant_across_bind_values() {
        let mk = |id: i64| {
            compile_select(&SelectStmt {
                schema: Some("public".into()),
                table: "users".into(),
                table_alias: None,
                is_cte_ref: false,
                items: vec![
                    SelectItem::Column(SelectColumn {
                        table: None,
                        name: "id".into(),
                    }),
                    SelectItem::Column(SelectColumn {
                        table: None,
                        name: "email".into(),
                    }),
                ],
                joins: vec![],
                filter: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: None,
                        name: "id".into(),
                    }),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Int8(id),
                        pg_type: PgType::Int8,
                    }),
                }),
                group_by: vec![],
                having: None,
                qualify: None,
                order_by: vec![OrderBy {
                    table: None,
                    column: "id".into(),
                    descending: false,
                    nulls_first: false,
                    nulls_last: false,
                    expr: None,
                }],
                limit: Some(10),
                for_lock: None,
                tag: None,
            })
        };

        let q1 = mk(1);
        let q2 = mk(999);
        assert_eq!(q1.sql, q2.sql);
        assert_eq!(q1.shape_hash, q2.shape_hash);
    }

    #[test]
    fn emits_pg18_returning_old_new_and_pg19_on_conflict_do_select() {
        let q = compile_insert(&InsertStmt {
            schema: None,
            table: "tags".into(),
            columns: vec!["name".into()],
            values: vec![InsertValue::Param(Value::Text("rust".into()), PgType::Text)],
            on_conflict: Some(OnConflict {
                target_columns: vec!["name".into()],
                action: OnConflictAction::DoSelect {
                    lock: Some(LockMode::ForUpdate),
                },
            }),
            returning: vec![
                ReturningItem::Old("id".into()),
                ReturningItem::New("id".into()),
                ReturningItem::Column("name".into()),
            ],
            tag: Some("tags.get_or_create".into()),
        });
        assert!(q.requires_pg19);
        assert_eq!(
            q.sql,
            "INSERT INTO tags (name)\nVALUES ($1)\nON CONFLICT (name) DO SELECT FOR UPDATE\nRETURNING OLD.id, NEW.id, name\n/* op:tags.get_or_create */"
        );
    }

    #[test]
    fn is_not_distinct_from_keeps_constant_shape_for_null_and_non_null() {
        let mk = |val: Value| {
            compile_select(&SelectStmt {
                schema: None,
                table: "users".into(),
                table_alias: None,
                is_cte_ref: false,
                items: vec![SelectItem::Column(SelectColumn {
                    table: None,
                    name: "id".into(),
                })],
                joins: vec![],
                filter: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: None,
                        name: "deleted_at".into(),
                    }),
                    op: BinOp::IsNotDistinctFrom,
                    right: Box::new(Expr::Param {
                        value: val,
                        pg_type: PgType::Text,
                    }),
                }),
                group_by: vec![],
                having: None,
                qualify: None,
                order_by: vec![],
                limit: None,
                for_lock: None,
                tag: None,
            })
        };
        let q_null = mk(Value::Null);
        let q_val = mk(Value::Text("2026-01-01".into()));
        assert_eq!(q_null.sql, q_val.sql);
        assert_eq!(q_null.shape_hash, q_val.shape_hash);
        assert!(q_null.sql.contains("deleted_at IS NOT DISTINCT FROM $1"));
        assert!(q_null.is_safe_to_cache_prepared);
    }

    #[test]
    fn in_any_and_unnest_have_constant_shape_for_any_batch_size() {
        let batch1 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![vec![Value::Int8(1)], vec![Value::Text("a".into())]],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![ReturningItem::Column("id".into())],
            tag: None,
        });
        let batch2 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![
                vec![Value::Int8(1), Value::Int8(2)],
                vec![Value::Text("a".into()), Value::Text("b".into())],
            ],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![ReturningItem::Column("id".into())],
            tag: None,
        });
        assert_eq!(batch1.sql, batch2.sql);
        assert_eq!(batch1.shape_hash, batch2.shape_hash);
    }

    #[test]
    fn insert_many_with_array_column_uses_values_fallback() {
        let q = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "items".into(),
            columns: vec!["name".into(), "tags".into()],
            column_types: vec![PgType::Text, PgType::Array(Box::new(PgType::Text))],
            column_arrays: vec![
                vec![Value::Text("a".into()), Value::Text("b".into())],
                vec![
                    Value::Array(PgType::Text, vec![]),
                    Value::Array(PgType::Text, vec![Value::Text("x".into()), Value::Null]),
                ],
            ],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![],
            tag: None,
        });
        assert!(q.sql.contains("VALUES ($1, $2), ($3, $4)"));
        assert!(!q.sql.contains("unnest("));
        assert!(!q.is_safe_to_cache_prepared);
    }
}
