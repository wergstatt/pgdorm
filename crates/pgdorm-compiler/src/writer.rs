//! Core SQL writer with clause-per-line formatting, `$1..$N` bind numbering, and `ShapeHash`.

use std::hash::{Hash, Hasher};

use ahash::AHasher;
use pgdorm_ir::{PgType, Value};

use crate::ast::{Expr, ReturningItem};
use crate::ddl::quote_ident;

#[derive(Debug, Clone)]
pub struct CompiledQuery {
    pub sql: String,
    pub shape_hash: u64,
    pub param_types: Vec<PgType>,
    pub params: Vec<Value>,
    pub is_safe_to_cache_prepared: bool,
    pub requires_pg19: bool,
    pub temp_init_key: Option<String>,
}

pub(crate) struct SqlWriter {
    pub(crate) sql: String,
    tag: Option<String>,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    itoa_buf: itoa::Buffer,
    pub(crate) requires_pg19: bool,
}

impl SqlWriter {
    pub(crate) fn new(tag: Option<&str>) -> Self {
        Self {
            sql: String::with_capacity(256),
            tag: tag.map(|t| t.replace("*/", "")),
            param_types: Vec::new(),
            params: Vec::new(),
            itoa_buf: itoa::Buffer::new(),
            requires_pg19: false,
        }
    }

    pub(crate) fn push_str(&mut self, s: &str) {
        self.sql.push_str(s);
    }

    pub(crate) fn push_param(&mut self, value: Value, pg_type: PgType) {
        self.params.push(value);
        self.param_types.push(pg_type);
        self.sql.push('$');
        self.sql.push_str(self.itoa_buf.format(self.params.len()));
    }

    pub(crate) fn write_returning(&mut self, returning: &[ReturningItem]) {
        if returning.is_empty() {
            return;
        }
        self.push_str("\nRETURNING ");
        for (i, item) in returning.iter().enumerate() {
            if i > 0 {
                self.push_str(", ");
            }
            match item {
                ReturningItem::Column(c) => self.sql.push_str(&quote_ident(c)),
                ReturningItem::Old(c) => {
                    self.push_str("OLD.");
                    self.sql.push_str(&quote_ident(c));
                }
                ReturningItem::New(c) => {
                    self.push_str("NEW.");
                    self.sql.push_str(&quote_ident(c));
                }
            }
        }
    }

    pub(crate) fn write_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        match expr {
            Expr::Column { table, name } => {
                if qualify_tables {
                    if let Some(t) = table {
                        self.sql.push_str(&quote_ident(t));
                        self.sql.push('.');
                    }
                }
                self.sql.push_str(&quote_ident(name));
            }
            Expr::Param { value, pg_type } => self.push_param(value.clone(), pg_type.clone()),
            Expr::Binary { left, op, right } => {
                let prec = op.precedence();
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(left, prec, qualify_tables);
                self.sql.push(' ');
                self.sql.push_str(op.as_sql());
                self.sql.push(' ');
                self.write_expr(right, prec + 1, qualify_tables);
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
                self.write_expr(expr, prec, qualify_tables);
                self.sql.push_str(" = ANY(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param(Value::Array(elem_type.clone(), values.clone()), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::IsNull(inner) => {
                self.write_expr(inner, 4, qualify_tables);
                self.sql.push_str(" IS NULL");
            }
            Expr::IsNotNull(inner) => {
                self.write_expr(inner, 4, qualify_tables);
                self.sql.push_str(" IS NOT NULL");
            }
            Expr::Not(inner) => {
                self.sql.push_str("NOT (");
                self.write_expr(inner, 0, qualify_tables);
                self.sql.push(')');
            }
        }
    }

    pub(crate) fn finish(mut self, is_safe_to_cache_prepared: bool) -> CompiledQuery {
        // Trailing `/* op:... */` is preserved in PostgreSQL 18 `pg_stat_statements`.
        if let Some(tag) = &self.tag {
            self.sql.push_str("\n\n/* op:");
            self.sql.push_str(tag);
            self.sql.push_str(" */");
        }
        let shape_hash = compute_shape_hash(&self.sql, &self.param_types);
        CompiledQuery {
            sql: self.sql,
            shape_hash,
            param_types: self.param_types,
            params: self.params,
            is_safe_to_cache_prepared,
            requires_pg19: self.requires_pg19,
            temp_init_key: None,
        }
    }
}

pub(crate) fn compute_shape_hash(sql: &str, param_types: &[PgType]) -> u64 {
    let mut hasher = AHasher::default();
    sql.hash(&mut hasher);
    for ty in param_types {
        ty.pg_oid().hash(&mut hasher);
    }
    hasher.finish()
}
