//! Canonical PostgreSQL SQL emitter with structural `ShapeHash` calculation.

use std::hash::{Hash, Hasher};

use ahash::AHasher;
use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, InsertStmt, SelectStmt};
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
    fn new() -> Self {
        Self {
            sql: String::with_capacity(256),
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
    let mut w = SqlWriter::new();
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
    let mut w = SqlWriter::new();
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

    if !stmt.returning.is_empty() {
        w.push_str(" RETURNING ");
        for (i, col) in stmt.returning.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(col));
        }
    }

    w.finish(true)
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
}
