//! Emitter for `INSERT INTO ... SELECT ... [ON CONFLICT ...] [RETURNING ...]`.

use crate::ast::InsertFromSelectStmt;
use crate::compose::write_query_ast;
use crate::ddl::qualify_table;
use crate::emit::write_on_conflict;
use crate::writer::{CompiledQuery, SqlWriter};

pub(crate) fn write_insert_from_select(w: &mut SqlWriter, stmt: &InsertFromSelectStmt) {
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if !stmt.columns.is_empty() {
        w.push_str(" (");
        w.write_idents(&stmt.columns);
        w.push_str(")");
    }
    w.push_str("\n");
    write_query_ast(w, &stmt.source);
    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(w, oc);
    }
    w.write_returning(&stmt.returning);
}

pub fn compile_insert_from_select(stmt: &InsertFromSelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_insert_from_select(&mut w, stmt);
    w.finish()
}

#[cfg(test)]
mod tests {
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
            qualify: None,
            order_by: vec![],
            limit: None,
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
                    where_clause: Some(Expr::Binary {
                        left: Box::new(Expr::Column {
                            table: Some("dst".into()),
                            name: "label".into(),
                        }),
                        op: BinOp::Ne,
                        right: Box::new(Expr::Param {
                            value: Value::Text("locked".into()),
                            pg_type: PgType::Text,
                        }),
                    }),
                },
            }),
            returning: vec![ReturningItem::Column("dst_id".into())],
            tag: Some("dst.sync".into()),
        });
        assert!(q.sql.starts_with("INSERT INTO \"public\".\"dst\" (\"dst_id\", \"label\")\nSELECT \"id\", \"name\"\nFROM \"src\"\nWHERE \"active\" = $1"));
        assert!(q.sql.contains("WHERE \"dst\".\"label\" <> $2"));
        assert!(q.sql.ends_with("\nRETURNING \"dst_id\"\n/* op:dst.sync */"));
        assert_eq!(q.params.len(), 2);
    }
}
