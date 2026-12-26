//! Statement emitters (`SELECT`, `INSERT`, `UNNEST`, `UPDATE`, `DELETE`, `MERGE`, `EXPLAIN`).

use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, RowLockWait, SelectStmt};
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::{compute_shape_hash, CompiledQuery, OrderQualify, SqlWriter};

mod dml;
pub(crate) mod insert;
mod json_server;
mod select;
#[cfg(test)]
mod select_tests;
pub use dml::{
    compile_delete, compile_explain, compile_explain_opts, compile_lock_table, compile_merge,
    compile_truncate, compile_update, TableLockMode,
};
pub(crate) use dml::{
    write_delete, write_from_tables, write_merge, write_merge_source, write_truncate, write_update,
};
pub use insert::compile_insert_from_select;
pub(crate) use insert::write_insert_from_select;
pub use insert::{compile_insert, compile_insert_many};
pub use insert::{compile_type_table_prune, compile_type_table_seed};
pub(crate) use insert::{write_insert, write_insert_many, write_insert_value};
pub use json_server::wrap_server_json;
use select::write_select_projection;
pub(crate) use select::{
    write_from_source, write_group_by_clause, write_join_clause, write_join_condition_only,
    write_unnest_table,
};

pub(crate) fn write_select_body(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    include_tail: bool,
    force_qualify: bool,
    exists_one: bool,
) {
    let qualify = force_qualify
        || w.force_qualify
        || !stmt.joins.is_empty()
        || stmt.table_alias.is_some()
        || stmt.unnest_from.is_some()
        || stmt.from_source.is_some();
    w.with_group_by_expr_cache(&stmt.group_by, |w| {
        let caches = write_select_projection(
            w,
            &stmt.items,
            qualify,
            exists_one,
            !stmt.group_by.is_empty(),
        );
        if let Some(unnest) = &stmt.unnest_from {
            w.push_str("\nFROM ");
            write_unnest_table(w, unnest);
        } else if let Some(src) = &stmt.from_source {
            w.push_str("\nFROM ");
            write_from_source(w, src);
        } else if !stmt.table.is_empty() {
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

        write_group_by_clause(w, &stmt.group_by, qualify, &caches.select);

        if let Some(having) = &stmt.having {
            w.push_str("\nHAVING ");
            w.write_expr(having, 0, qualify);
        }

        if include_tail {
            write_select_tail(w, stmt, qualify, &caches.distinct_on);
        }
    });
}

pub(crate) fn write_limit_offset(w: &mut SqlWriter, stmt: &SelectStmt) {
    if let Some(limit) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(limit), PgType::Int8);
    }

    if let Some(offset) = stmt.offset {
        w.push_str("\nOFFSET ");
        w.push_param(Value::Int8(offset), PgType::Int8);
    }
}

pub(super) fn write_select_tail(
    w: &mut SqlWriter,
    stmt: &SelectStmt,
    qualify: bool,
    distinct_on_cache: &[(&Expr, String)],
) {
    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        let q = if qualify {
            OrderQualify::Table
        } else {
            OrderQualify::None
        };
        w.write_order_by_cached(&stmt.order_by, q, distinct_on_cache);
    }

    write_limit_offset(w, stmt);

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
    write_select_body(w, stmt, true, force_qualify, exists_one);
}

/// Validate `ON CONFLICT` clauses before emitting SQL (e.g., PG 19 `DO SELECT` requires
/// both an explicit conflict target and a `RETURNING` clause).
pub fn validate_on_conflict(
    oc: &crate::ast::OnConflict,
    has_returning: bool,
) -> Result<(), crate::error::CompileError> {
    if matches!(oc.action, crate::ast::OnConflictAction::DoSelect { .. }) {
        if oc.target_columns.is_empty() {
            return Err(crate::error::CompileError::InvalidOnConflict {
                reason: "ON CONFLICT DO SELECT requires an explicit conflict target",
            });
        }
        if !has_returning {
            return Err(crate::error::CompileError::InvalidOnConflict {
                reason: "ON CONFLICT DO SELECT requires a RETURNING clause",
            });
        }
    }
    Ok(())
}

pub fn compile_select(stmt: &SelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_select(&mut w, stmt);
    let mut q = w.finish();
    q.is_retry_safe = crate::refs::is_select_retry_safe(stmt);
    q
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
    CompiledQuery::new(sql, shape_hash, param_types, params, cache_prepared)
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
                unnest_from: None,
                from_source: None,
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
                order_by: vec![OrderBy {
                    table: None,
                    column: "id".into(),
                    descending: false,
                    nulls_first: false,
                    nulls_last: false,
                    expr: None,
                }],
                limit: Some(10),
                offset: None,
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
                unnest_from: None,
                from_source: None,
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
                order_by: vec![],
                limit: None,
                offset: None,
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
}
