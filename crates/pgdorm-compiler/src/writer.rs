//! Core SQL writer with clause-per-line formatting, `$1..$N` bind numbering, and `ShapeHash`.

use pgdorm_ir::{PgType, Value};

use crate::ast::{OrderBy, ReturningItem, UpdateValue};
use crate::ddl::quote_ident;

#[derive(Clone, Copy)]
pub(crate) enum OrderQualify<'a> {
    None,
    Table,
    Fixed(&'a str),
}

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

impl CompiledQuery {
    /// Wrap compiler-generated DDL SQL (e.g. temp table creation / index / analyze) for pipeline execution.
    pub fn from_ddl_sql(sql: String, temp_init_key: Option<String>) -> Self {
        Self {
            sql,
            shape_hash: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            param_slots: Vec::new(),
            is_safe_to_cache_prepared: false,
            requires_pg19: false,
            temp_init_key,
            op_tag: None,
            result_formats: Vec::new(),
            statement_timeout_ms: None,
        }
    }
}

pub(crate) struct SqlWriter {
    pub(crate) sql: String,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    param_slots: Vec<Option<String>>,
    pub(crate) itoa_buf: itoa::Buffer,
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

    pub(crate) fn with_parens(&mut self, need: bool, f: impl FnOnce(&mut Self)) {
        if need {
            self.sql.push('(');
        }
        f(self);
        if need {
            self.sql.push(')');
        }
    }

    pub(crate) fn write_sep<T>(
        &mut self,
        items: &[T],
        sep: &str,
        mut f: impl FnMut(&mut Self, &T),
    ) {
        for (i, item) in items.iter().enumerate() {
            if i > 0 {
                self.sql.push_str(sep);
            }
            f(self, item);
        }
    }

    pub(crate) fn write_idents(&mut self, cols: &[String]) {
        self.write_sep(cols, ", ", |w, c| w.push_str(&quote_ident(c)));
    }

    pub(crate) fn write_order_by(&mut self, items: &[OrderBy], qualify: OrderQualify<'_>) {
        self.write_sep(items, ", ", |w, ob| {
            match qualify {
                OrderQualify::None => {}
                OrderQualify::Table => {
                    if let Some(t) = &ob.table {
                        w.push_str(&quote_ident(t));
                        w.sql.push('.');
                    }
                }
                OrderQualify::Fixed(alias) => {
                    w.push_str(&quote_ident(alias));
                    w.sql.push('.');
                }
            }
            w.push_str(&quote_ident(&ob.column));
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        });
    }

    pub(crate) fn write_assignments_with<T>(
        &mut self,
        prefix: &str,
        indent: &str,
        items: &[T],
        mut write_item: impl FnMut(&mut Self, &T),
    ) {
        self.sql.push_str(prefix);
        if items.len() == 1 {
            self.sql.push(' ');
            write_item(self, &items[0]);
        } else {
            self.sql.push('\n');
            self.write_sep(items, ",\n", |w, item| {
                w.sql.push_str(indent);
                write_item(w, item);
            });
        }
    }

    pub(crate) fn write_assignments(
        &mut self,
        prefix: &str,
        indent: &str,
        sets: &[(String, UpdateValue)],
        qualify: bool,
    ) {
        self.write_assignments_with(prefix, indent, sets, |w, (col, val)| {
            w.push_str(&quote_ident(col));
            w.push_str(" = ");
            match val {
                UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
                UpdateValue::Expr(expr) => w.write_expr(expr, 0, qualify),
            }
        });
    }

    pub(crate) fn push_bind(&mut self, value: Value, pg_type: PgType, slot: Option<String>) {
        self.params.push(value);
        self.param_types.push(pg_type);
        self.param_slots.push(slot);
        self.sql.push('$');
        self.sql.push_str(self.itoa_buf.format(self.params.len()));
    }

    pub(crate) fn push_param(&mut self, value: Value, pg_type: PgType) {
        self.push_bind(value, pg_type, None);
    }

    pub(crate) fn push_param_slot(&mut self, name: String, pg_type: PgType) {
        self.push_bind(Value::Null, pg_type, Some(name));
    }

    pub(crate) fn write_returning(&mut self, returning: &[ReturningItem]) {
        if returning.is_empty() {
            return;
        }
        self.push_str("\nRETURNING ");
        self.write_sep(returning, ", ", |w, item| match item {
            ReturningItem::Column(c) => w.sql.push_str(&quote_ident(c)),
            ReturningItem::Old(c) => {
                w.push_str("OLD.");
                w.sql.push_str(&quote_ident(c));
            }
            ReturningItem::New(c) => {
                w.push_str("NEW.");
                w.sql.push_str(&quote_ident(c));
            }
        });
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
