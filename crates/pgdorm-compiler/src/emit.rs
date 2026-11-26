//! Canonical PostgreSQL SQL emitter with structural `ShapeHash` calculation.

use std::hash::{Hash, Hasher};

use ahash::AHasher;
use pgdorm_ir::{PgType, Value};

use crate::ast::{DeleteStmt, Expr, InsertManyStmt, InsertStmt, SelectStmt, UpdateStmt};
use crate::ddl::{qualify_table, quote_ident};

/// Deterministic compiled PostgreSQL statement ready for binary wire execution.
#[derive(Debug, Clone)]
pub struct CompiledQuery {
    pub sql: String,
    pub shape_hash: u64,
    pub param_types: Vec<PgType>,
    pub params: Vec<Value>,
    pub is_safe_to_cache_prepared: bool,
}

struct SqlWriter {
    sql: String,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    itoa_buf: itoa::Buffer,
}

impl SqlWriter {
    fn new(tag: Option<&str>) -> Self {
        let mut sql = String::with_capacity(256);
        if let Some(t) = tag {
            let clean = t.replace("*/", "");
            sql.push_str("/* op:");
            sql.push_str(&clean);
            sql.push_str(" */ ");
        }
        Self {
            sql,
            param_types: Vec::new(),
            params: Vec::new(),
            itoa_buf: itoa::Buffer::new(),
        }
    }

    fn push_str(&mut self, s: &str) {
        self.sql.push_str(s);
    }

    fn push_param(&mut self, value: Value, pg_type: PgType) {
        self.params.push(value);
        self.param_types.push(pg_type);
        self.sql.push('$');
        self.sql.push_str(self.itoa_buf.format(self.params.len()));
    }

    fn write_returning(&mut self, returning: &[String]) {
        if !returning.is_empty() {
            self.push_str(" RETURNING ");
            for (i, col) in returning.iter().enumerate() {
                if i > 0 {
                    self.push_str(", ");
                }
                self.sql.push_str(&quote_ident(col));
            }
        }
    }

    fn write_expr(&mut self, expr: &Expr, parent_prec: u8) {
        match expr {
            Expr::Column { name } => self.sql.push_str(&quote_ident(name)),
            Expr::Param { value, pg_type } => self.push_param(value.clone(), pg_type.clone()),
            Expr::Binary { left, op, right } => {
                let prec = op.precedence();
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(left, prec);
                self.sql.push(' ');
                self.sql.push_str(op.as_sql());
                self.sql.push(' ');
                self.write_expr(right, prec + 1);
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::EqAny {
                expr,
                elem_type,
                values,
            } => {
                let prec = 3;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec);
                self.sql.push_str(" = ANY(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param(Value::Array(elem_type.clone(), values.clone()), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::IsNull(inner) => {
                self.write_expr(inner, 4);
                self.sql.push_str(" IS NULL");
            }
            Expr::IsNotNull(inner) => {
                self.write_expr(inner, 4);
                self.sql.push_str(" IS NOT NULL");
            }
            Expr::Not(inner) => {
                self.sql.push_str("NOT (");
                self.write_expr(inner, 0);
                self.sql.push(')');
            }
        }
    }

    fn finish(self, is_safe_to_cache_prepared: bool) -> CompiledQuery {
        let mut hasher = AHasher::default();
        self.sql.hash(&mut hasher);
        for ty in &self.param_types {
            ty.pg_oid().hash(&mut hasher);
        }
        let shape_hash = hasher.finish();
        CompiledQuery {
            sql: self.sql,
            shape_hash,
            param_types: self.param_types,
            params: self.params,
            is_safe_to_cache_prepared,
        }
    }
}

/// Compile a `SELECT` AST into canonical PostgreSQL SQL + typed bind parameters.
pub fn compile_select(stmt: &SelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("SELECT ");
    for (i, col) in stmt.columns.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&quote_ident(col));
    }
    w.push_str(" FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));

    if let Some(filter) = &stmt.filter {
        w.push_str(" WHERE ");
        w.write_expr(filter, 0);
    }

    if !stmt.order_by.is_empty() {
        w.push_str(" ORDER BY ");
        for (i, ob) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(&ob.column));
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }

    if let Some(limit) = stmt.limit {
        w.push_str(" LIMIT ");
        w.push_param(Value::Int8(limit), PgType::Int8);
    }

    w.finish(true)
}

/// Compile a single-row `INSERT ... RETURNING ...` into canonical PostgreSQL SQL.
pub fn compile_insert(stmt: &InsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.columns.is_empty() {
        w.push_str(" DEFAULT VALUES");
    } else {
        w.push_str(" (");
        for (i, col) in stmt.columns.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(col));
        }
        w.push_str(") VALUES (");
        for (i, (val, ty)) in stmt.values.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_param(val.clone(), ty.clone());
        }
        w.push_str(")");
    }

    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile a multi-row bulk `INSERT` via PostgreSQL `UNNEST(...) WITH ORDINALITY`.
///
/// Produces **1 constant SQL string, 1 `ShapeHash`, and 1 `pg_stat_statements` `queryid`**
/// regardless of batch size, while preserving deterministic `RETURNING` order!
pub fn compile_insert_many(stmt: &InsertManyStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    w.push_str(" (");
    for (i, col) in stmt.columns.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&quote_ident(col));
    }
    w.push_str(") SELECT ");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("u.c{i}"));
    }
    w.push_str(" FROM unnest(");
    for (i, (ty, arr)) in stmt
        .column_types
        .iter()
        .zip(stmt.column_arrays.iter())
        .enumerate()
    {
        if i > 0 {
            w.push_str(", ");
        }
        let arr_ty = PgType::Array(Box::new(ty.clone()));
        w.push_param(Value::Array(ty.clone(), arr.clone()), arr_ty);
    }
    w.push_str(") WITH ORDINALITY AS u(");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("c{i}"));
    }
    w.push_str(", ord) ORDER BY u.ord");
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile an `UPDATE ... SET ... WHERE ... RETURNING ...` statement.
pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    w.push_str(" SET ");
    for (i, (col, val, ty)) in stmt.sets.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&quote_ident(col));
        w.push_str(" = ");
        w.push_param(val.clone(), ty.clone());
    }
    if let Some(filter) = &stmt.filter {
        w.push_str(" WHERE ");
        w.write_expr(filter, 0);
    }
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile a `DELETE FROM ... WHERE ... RETURNING ...` statement.
pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(filter) = &stmt.filter {
        w.push_str(" WHERE ");
        w.write_expr(filter, 0);
    }
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Wrap any `CompiledQuery` in `EXPLAIN (FORMAT JSON[, ANALYZE][, BUFFERS]) ...`
/// without caching the EXPLAIN statement itself.
pub fn compile_explain(query: &CompiledQuery, analyze: bool, buffers: bool) -> CompiledQuery {
    let mut opts = vec!["FORMAT JSON"];
    if analyze {
        opts.push("ANALYZE");
    }
    if buffers {
        opts.push("BUFFERS");
    }
    CompiledQuery {
        sql: format!("EXPLAIN ({}) {}", opts.join(", "), query.sql),
        shape_hash: 0,
        param_types: query.param_types.clone(),
        params: query.params.clone(),
        is_safe_to_cache_prepared: false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{BinOp, OrderBy};

    #[test]
    fn shape_hash_is_invariant_across_bind_values() {
        let mk = |id: i64| {
            compile_select(&SelectStmt {
                schema: Some("public".into()),
                table: "users".into(),
                columns: vec!["id".into(), "email".into()],
                filter: Some(Expr::Binary {
                    left: Box::new(Expr::Column { name: "id".into() }),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Int8(id),
                        pg_type: PgType::Int8,
                    }),
                }),
                order_by: vec![OrderBy {
                    column: "id".into(),
                    descending: false,
                    nulls_last: false,
                }],
                limit: Some(10),
                tag: None,
            })
        };

        let q1 = mk(1);
        let q2 = mk(999);
        assert_eq!(q1.sql, q2.sql);
        assert_eq!(q1.shape_hash, q2.shape_hash);
        assert_eq!(
            q1.sql,
            "SELECT \"id\", \"email\" FROM \"public\".\"users\" WHERE \"id\" = $1 ORDER BY \"id\" ASC LIMIT $2"
        );
    }

    #[test]
    fn in_any_and_unnest_have_constant_shape_for_any_batch_size() {
        let any_small = compile_select(&SelectStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["id".into()],
            filter: Some(Expr::EqAny {
                expr: Box::new(Expr::Column {
                    name: "author_id".into(),
                }),
                elem_type: PgType::Int8,
                values: vec![Value::Int8(1)],
            }),
            order_by: vec![],
            limit: None,
            tag: Some("posts.by_authors".into()),
        });
        let any_large = compile_select(&SelectStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["id".into()],
            filter: Some(Expr::EqAny {
                expr: Box::new(Expr::Column {
                    name: "author_id".into(),
                }),
                elem_type: PgType::Int8,
                values: vec![Value::Int8(1), Value::Int8(2), Value::Int8(3)],
            }),
            order_by: vec![],
            limit: None,
            tag: Some("posts.by_authors".into()),
        });
        assert_eq!(any_small.sql, any_large.sql);
        assert_eq!(any_small.shape_hash, any_large.shape_hash);
        assert_eq!(
            any_small.sql,
            "/* op:posts.by_authors */ SELECT \"id\" FROM \"posts\" WHERE \"author_id\" = ANY($1)"
        );

        let batch1 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![vec![Value::Int8(1)], vec![Value::Text("a".into())]],
            returning: vec!["id".into()],
            tag: None,
        });
        let batch3 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![
                vec![Value::Int8(1), Value::Int8(2), Value::Int8(3)],
                vec![
                    Value::Text("a".into()),
                    Value::Text("b".into()),
                    Value::Text("c".into()),
                ],
            ],
            returning: vec!["id".into()],
            tag: None,
        });
        assert_eq!(batch1.sql, batch3.sql);
        assert_eq!(batch1.shape_hash, batch3.shape_hash);
        assert_eq!(
            batch1.sql,
            "INSERT INTO \"posts\" (\"author_id\", \"title\") SELECT u.c0, u.c1 FROM unnest($1, $2) WITH ORDINALITY AS u(c0, c1, ord) ORDER BY u.ord RETURNING \"id\""
        );
    }
}
