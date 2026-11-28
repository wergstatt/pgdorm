//! Core SQL writer with clause-per-line formatting, `$1..$N` bind numbering, and `ShapeHash`.

use pgdorm_ir::{PgType, Value};

use crate::ast::{validate_func_name, Expr, FrameBound, ReturningItem, WindowFrame};
use crate::ddl::quote_ident;

#[derive(Debug, Clone)]
pub struct CompiledQuery {
    pub sql: String,
    pub shape_hash: u64,
    pub param_types: Vec<PgType>,
    pub params: Vec<Value>,
    pub param_slots: Vec<Option<String>>,
    pub is_safe_to_cache_prepared: bool,
    pub requires_pg19: bool,
    pub temp_init_key: Option<String>,
    pub op_tag: Option<String>,
    pub result_formats: Vec<i16>,
    pub statement_timeout_ms: Option<u64>,
}

pub(crate) struct SqlWriter {
    pub(crate) sql: String,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    param_slots: Vec<Option<String>>,
    itoa_buf: itoa::Buffer,
    tag: Option<String>,
    cacheable: bool,
    pub(crate) requires_pg19: bool,
    pub(crate) default_schema: Option<String>,
}

impl SqlWriter {
    pub(crate) fn new(tag: Option<&str>) -> Self {
        Self {
            sql: String::with_capacity(256),
            param_types: Vec::new(),
            params: Vec::new(),
            param_slots: Vec::new(),
            itoa_buf: itoa::Buffer::new(),
            tag: tag.map(|t| t.replace("*/", "")),
            cacheable: true,
            requires_pg19: false,
            default_schema: None,
        }
    }

    /// Taint this query so the wire layer never stores it in the prepared-statement LRU cache.
    pub(crate) fn mark_uncacheable(&mut self) {
        self.cacheable = false;
    }

    pub(crate) fn push_str(&mut self, s: &str) {
        self.sql.push_str(s);
    }

    pub(crate) fn push_param(&mut self, value: Value, pg_type: PgType) {
        self.params.push(value);
        self.param_types.push(pg_type);
        self.param_slots.push(None);
        self.sql.push('$');
        self.sql.push_str(self.itoa_buf.format(self.params.len()));
    }

    pub(crate) fn push_param_slot(&mut self, name: String, pg_type: PgType) {
        self.params.push(Value::Null);
        self.param_types.push(pg_type);
        self.param_slots.push(Some(name));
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
            Expr::ParamSlot { name, pg_type } => {
                self.push_param_slot(name.clone(), pg_type.clone())
            }
            Expr::Binary { left, op, right } => {
                let prec = op.precedence();
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                let left_prec = if op.is_non_associative() {
                    prec + 1
                } else {
                    prec
                };
                self.write_expr(left, left_prec, qualify_tables);
                self.sql.push(' ');
                self.sql.push_str(op.as_sql());
                self.sql.push(' ');
                if matches!(op, crate::ast::BinOp::JsonPathExists) {
                    self.sql.push_str("CAST(");
                    self.write_expr(right, 0, qualify_tables);
                    self.sql.push_str(" AS JSONPATH)");
                } else {
                    self.write_expr(right, prec + 1, qualify_tables);
                }
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::EqAny {
                expr,
                elem_type,
                values,
            } => {
                let prec = 4;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                self.sql.push_str(" = ANY(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param(Value::Array(elem_type.clone(), values.clone()), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::EqAnySlot {
                expr,
                name,
                elem_type,
            } => {
                let prec = 4;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                self.sql.push_str(" = ANY(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param_slot(name.clone(), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::NeAll {
                expr,
                elem_type,
                values,
            } => {
                let prec = 4;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                self.sql.push_str(" <> ALL(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param(Value::Array(elem_type.clone(), values.clone()), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::Between {
                expr,
                low,
                high,
                negated,
            } => {
                let prec = 5;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                self.sql.push_str(if *negated {
                    " NOT BETWEEN "
                } else {
                    " BETWEEN "
                });
                self.write_expr(low, prec + 1, qualify_tables);
                self.sql.push_str(" AND ");
                self.write_expr(high, prec + 1, qualify_tables);
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::IsBool {
                expr,
                expected,
                negated,
            } => {
                let prec = 3;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                match (expected, negated) {
                    (true, false) => self.sql.push_str(" IS TRUE"),
                    (false, false) => self.sql.push_str(" IS FALSE"),
                    (true, true) => self.sql.push_str(" IS NOT TRUE"),
                    (false, true) => self.sql.push_str(" IS NOT FALSE"),
                }
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::Case { whens, else_expr } => {
                self.sql.push_str("CASE");
                for (cond, res) in whens {
                    self.sql.push_str(" WHEN ");
                    self.write_expr(cond, 0, qualify_tables);
                    self.sql.push_str(" THEN ");
                    self.write_expr(res, 0, qualify_tables);
                }
                if let Some(el) = else_expr {
                    self.sql.push_str(" ELSE ");
                    self.write_expr(el, 0, qualify_tables);
                }
                self.sql.push_str(" END");
            }
            Expr::Exists { subquery, negated } => {
                if *negated {
                    self.sql.push_str("NOT EXISTS (");
                } else {
                    self.sql.push_str("EXISTS (");
                }
                crate::emit::write_select(self, subquery);
                self.sql.push(')');
            }
            Expr::InSubquery {
                expr,
                subquery,
                negated,
            } => {
                let prec = 4;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec + 1, qualify_tables);
                self.sql
                    .push_str(if *negated { " NOT IN (" } else { " IN (" });
                crate::emit::write_select(self, subquery);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::ScalarSubquery(subquery) => {
                self.sql.push('(');
                crate::emit::write_select(self, subquery);
                self.sql.push(')');
            }
            Expr::Collate { expr, collation } => {
                let prec = 9;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec, qualify_tables);
                self.sql.push_str(" COLLATE ");
                self.sql.push_str(&quote_ident(collation));
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::AtTimeZone { expr, tz } => {
                let prec = 9;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec, qualify_tables);
                self.sql.push_str(" AT TIME ZONE ");
                self.write_expr(tz, prec, qualify_tables);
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
            Expr::Star => {
                self.sql.push('*');
            }
            Expr::Tuple(items) => {
                self.sql.push('(');
                for (i, item) in items.iter().enumerate() {
                    if i > 0 {
                        self.sql.push_str(", ");
                    }
                    self.write_expr(item, 0, qualify_tables);
                }
                self.sql.push(')');
            }
            Expr::Cast { expr, pg_type } => {
                self.sql.push_str("CAST(");
                self.write_expr(expr, 0, qualify_tables);
                self.sql.push_str(" AS ");
                self.sql.push_str(&pg_type.sql_name());
                self.sql.push(')');
            }
            Expr::Excluded(col) => {
                self.push_str("EXCLUDED.");
                self.sql.push_str(&quote_ident(col));
            }
            Expr::Func {
                name,
                args,
                distinct,
                filter,
                null_treatment,
                over,
            } => {
                debug_assert!(
                    validate_func_name(name).is_ok(),
                    "invalid func name: {name}"
                );
                self.sql.push_str(name);
                self.sql.push('(');
                if *distinct {
                    self.sql.push_str("DISTINCT ");
                }
                for (i, arg) in args.iter().enumerate() {
                    if i > 0 {
                        self.sql.push_str(", ");
                    }
                    self.write_expr(arg, 0, qualify_tables);
                }
                self.sql.push(')');
                if let Some(nt) = null_treatment {
                    self.requires_pg19 = true;
                    self.sql.push(' ');
                    self.sql.push_str(nt.as_sql());
                }
                if let Some(pred) = filter {
                    self.sql.push_str(" FILTER (WHERE ");
                    self.write_expr(pred, 0, qualify_tables);
                    self.sql.push(')');
                }
                if let Some(win) = over {
                    self.sql.push_str(" OVER (");
                    let mut need_space = false;
                    if !win.partition_by.is_empty() {
                        self.sql.push_str("PARTITION BY ");
                        for (i, pe) in win.partition_by.iter().enumerate() {
                            if i > 0 {
                                self.sql.push_str(", ");
                            }
                            self.write_expr(pe, 0, qualify_tables);
                        }
                        need_space = true;
                    }
                    if !win.order_by.is_empty() {
                        if need_space {
                            self.sql.push(' ');
                        }
                        self.sql.push_str("ORDER BY ");
                        for (i, ob) in win.order_by.iter().enumerate() {
                            if i > 0 {
                                self.sql.push_str(", ");
                            }
                            if qualify_tables {
                                if let Some(t) = &ob.table {
                                    self.sql.push_str(&quote_ident(t));
                                    self.sql.push('.');
                                }
                            }
                            self.sql.push_str(&quote_ident(&ob.column));
                            self.sql
                                .push_str(if ob.descending { " DESC" } else { " ASC" });
                            if ob.nulls_last {
                                self.sql.push_str(" NULLS LAST");
                            }
                        }
                        need_space = true;
                    }
                    if let Some(frame) = &win.frame {
                        if need_space {
                            self.sql.push(' ');
                        }
                        self.write_window_frame(frame);
                    }
                    self.sql.push(')');
                }
            }
        }
    }

    fn write_frame_bound(&mut self, bound: FrameBound) {
        match bound {
            FrameBound::UnboundedPreceding => self.sql.push_str("UNBOUNDED PRECEDING"),
            FrameBound::Preceding(n) => {
                self.sql.push_str(self.itoa_buf.format(n));
                self.sql.push_str(" PRECEDING");
            }
            FrameBound::CurrentRow => self.sql.push_str("CURRENT ROW"),
            FrameBound::Following(n) => {
                self.sql.push_str(self.itoa_buf.format(n));
                self.sql.push_str(" FOLLOWING");
            }
            FrameBound::UnboundedFollowing => self.sql.push_str("UNBOUNDED FOLLOWING"),
        }
    }

    fn write_window_frame(&mut self, frame: &WindowFrame) {
        self.sql.push_str(frame.units.as_sql());
        if let Some(end) = frame.end {
            self.sql.push_str(" BETWEEN ");
            self.write_frame_bound(frame.start);
            self.sql.push_str(" AND ");
            self.write_frame_bound(end);
        } else {
            self.sql.push(' ');
            self.write_frame_bound(frame.start);
        }
        if let Some(ex) = frame.exclude {
            self.sql.push(' ');
            self.sql.push_str(ex.as_sql());
        }
    }

    pub(crate) fn finish(mut self) -> CompiledQuery {
        // Emit trailing comment so PostgreSQL `pg_stat_statements` preserves the `/* op:... */` tag.
        if let Some(t) = &self.tag {
            self.sql.push_str("\n/* op:");
            self.sql.push_str(t);
            self.sql.push_str(" */");
        }
        let shape_hash = compute_shape_hash(&self.sql, &self.param_types);
        CompiledQuery {
            sql: self.sql,
            shape_hash,
            param_types: self.param_types,
            params: self.params,
            param_slots: self.param_slots,
            is_safe_to_cache_prepared: self.cacheable,
            requires_pg19: self.requires_pg19,
            temp_init_key: None,
            op_tag: self.tag,
            result_formats: Vec::new(),
            statement_timeout_ms: None,
        }
    }
}

/// Deterministic fixed-key SipHash-2-4 so `shape_hash` is stable across processes & deploys (F19).
struct FixedSipHash24 {
    v0: u64,
    v1: u64,
    v2: u64,
    v3: u64,
    buf: u64,
    buf_len: usize,
    total_len: usize,
}

impl FixedSipHash24 {
    const K0: u64 = 0x7067_646f_726d_7631; // "pgdormv1"
    const K1: u64 = 0x5f73_6861_7065_6831; // "_shapeh1"

    fn new() -> Self {
        Self {
            v0: Self::K0 ^ 0x736f_6d65_7073_6575,
            v1: Self::K1 ^ 0x646f_7261_6e64_6f6d,
            v2: Self::K0 ^ 0x6c79_6765_6e65_7261,
            v3: Self::K1 ^ 0x7465_6462_7974_6573,
            buf: 0,
            buf_len: 0,
            total_len: 0,
        }
    }

    #[inline]
    fn sip_round(&mut self) {
        self.v0 = self.v0.wrapping_add(self.v1);
        self.v1 = self.v1.rotate_left(13);
        self.v1 ^= self.v0;
        self.v0 = self.v0.rotate_left(32);
        self.v2 = self.v2.wrapping_add(self.v3);
        self.v3 = self.v3.rotate_left(16);
        self.v3 ^= self.v2;
        self.v0 = self.v0.wrapping_add(self.v3);
        self.v3 = self.v3.rotate_left(21);
        self.v3 ^= self.v0;
        self.v2 = self.v2.wrapping_add(self.v1);
        self.v1 = self.v1.rotate_left(17);
        self.v1 ^= self.v2;
        self.v2 = self.v2.rotate_left(32);
    }

    #[inline]
    fn compress(&mut self, m: u64) {
        self.v3 ^= m;
        self.sip_round();
        self.sip_round();
        self.v0 ^= m;
    }

    fn write(&mut self, bytes: &[u8]) {
        self.total_len = self.total_len.wrapping_add(bytes.len());
        for &b in bytes {
            self.buf |= u64::from(b) << (self.buf_len * 8);
            self.buf_len += 1;
            if self.buf_len == 8 {
                let block = self.buf;
                self.buf = 0;
                self.buf_len = 0;
                self.compress(block);
            }
        }
    }

    fn finish(mut self) -> u64 {
        let last = self.buf | ((self.total_len as u64 & 0xff) << 56);
        self.compress(last);
        self.v2 ^= 0xff;
        for _ in 0..4 {
            self.sip_round();
        }
        self.v0 ^ self.v1 ^ self.v2 ^ self.v3
    }
}

pub(crate) fn compute_shape_hash(sql: &str, param_types: &[PgType]) -> u64 {
    let mut hasher = FixedSipHash24::new();
    hasher.write(&(sql.len() as u64).to_le_bytes());
    hasher.write(sql.as_bytes());
    hasher.write(&(param_types.len() as u64).to_le_bytes());
    for ty in param_types {
        hasher.write(&ty.pg_oid().to_le_bytes());
    }
    hasher.finish()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shape_hash_is_deterministic_and_type_sensitive() {
        let h1 = compute_shape_hash("SELECT $1", &[PgType::Int4]);
        let h2 = compute_shape_hash("SELECT $1", &[PgType::Int4]);
        let h3 = compute_shape_hash("SELECT $1", &[PgType::Int8]);
        assert_eq!(h1, h2);
        assert_ne!(h1, h3);
    }
}
