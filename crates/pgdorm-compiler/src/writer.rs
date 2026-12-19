//! Core SQL writer with clause-per-line formatting, `$1..$N` bind numbering, and `ShapeHash`.

use std::hash::Hasher;

use pgdorm_ir::{IrError, PgType, Value};
use siphasher::sip::SipHasher24;

use crate::ast::{Expr, GroupByItem, OrderBy, ReturningItem, UpdateValue};
use crate::ddl::quote_ident;

#[derive(Clone, Copy)]
pub(crate) enum OrderQualify {
    None,
    Table,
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
    /// Construct a `CompiledQuery` with default metadata flags.
    pub(crate) fn new(
        sql: String,
        shape_hash: u64,
        param_types: Vec<PgType>,
        params: Vec<Value>,
        is_safe_to_cache_prepared: bool,
    ) -> Self {
        Self {
            sql,
            shape_hash,
            param_types,
            params,
            param_slots: Vec::new(),
            is_safe_to_cache_prepared,
            requires_pg19: false,
            temp_init_key: None,
            op_tag: None,
            result_formats: Vec::new(),
            statement_timeout_ms: None,
        }
    }

    /// Wrap compiler-generated DDL SQL (e.g. temp table creation / index / analyze) for pipeline execution.
    pub fn from_ddl_sql(sql: String, temp_init_key: Option<String>) -> Self {
        let mut q = Self::new(sql, 0, Vec::new(), Vec::new(), false);
        q.temp_init_key = temp_init_key;
        q
    }
}

pub(crate) struct SqlWriter {
    pub(crate) sql: String,
    indent: usize,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    param_slots: Vec<Option<String>>,
    pub(crate) itoa_buf: itoa::Buffer,
    tag: Option<String>,
    cacheable: bool,
    pub(crate) requires_pg19: bool,
    pub(crate) default_schema: Option<String>,
    pub(crate) force_qualify: bool,
    pub(crate) table_aliases: Vec<(String, &'static str)>,
    pub(crate) cte_names: Vec<String>,
    pub(crate) group_by_cache: Vec<(Expr, Option<String>)>,
    pub(crate) inline_literals: bool,
    pub(crate) strict_ddl: bool,
    pub(crate) ddl_expr_root: bool,
    pub(crate) inline_error: Option<IrError>,
}

impl SqlWriter {
    pub(crate) fn new(tag: Option<&str>) -> Self {
        Self {
            sql: String::with_capacity(256),
            indent: 0,
            param_types: Vec::new(),
            params: Vec::new(),
            param_slots: Vec::new(),
            itoa_buf: itoa::Buffer::new(),
            tag: tag.map(sanitize_op_tag),
            cacheable: true,
            requires_pg19: false,
            default_schema: None,
            force_qualify: false,
            table_aliases: Vec::new(),
            cte_names: Vec::new(),
            group_by_cache: Vec::new(),
            inline_literals: false,
            strict_ddl: false,
            ddl_expr_root: false,
            inline_error: None,
        }
    }

    pub(crate) fn new_inline_literals() -> Self {
        let mut w = Self::new(None);
        w.inline_literals = true;
        w
    }

    pub(crate) fn new_ddl_expr(strict_ddl: bool) -> Self {
        let mut w = Self::new_inline_literals();
        w.strict_ddl = strict_ddl;
        w.ddl_expr_root = true;
        w
    }

    pub(crate) fn record_inline_err(&mut self, err: IrError) {
        if self.inline_error.is_none() {
            self.inline_error = Some(err);
        }
    }

    pub(crate) fn take_inline_result(self) -> Result<String, IrError> {
        if let Some(err) = self.inline_error {
            return Err(err);
        }
        Ok(self.sql)
    }

    /// Taint this query so the wire layer never stores it in the prepared-statement LRU cache.
    pub(crate) fn mark_uncacheable(&mut self) {
        self.cacheable = false;
    }

    /// Replace `default_schema` and return the previous value.
    pub(crate) fn replace_default_schema(&mut self, schema: Option<String>) -> Option<String> {
        std::mem::replace(&mut self.default_schema, schema)
    }

    /// Run `f` with `force_qualify = true` so outer correlated table qualifiers stay intact.
    pub(crate) fn with_force_qualify(&mut self, f: impl FnOnce(&mut Self)) {
        let prev = std::mem::replace(&mut self.force_qualify, true);
        f(self);
        self.force_qualify = prev;
    }

    fn push_indent(&mut self) {
        for _ in 0..self.indent {
            self.sql.push_str("  ");
        }
    }

    pub(crate) fn push_str(&mut self, s: &str) {
        if self.indent == 0 || !s.contains('\n') {
            self.sql.push_str(s);
            return;
        }
        let pad = "  ".repeat(self.indent);
        crate::layout::push_indented(&mut self.sql, s, &pad);
    }

    pub(crate) fn with_indented_parens(&mut self, f: impl FnOnce(&mut Self)) {
        self.sql.push_str("(\n");
        self.indent += 1;
        self.push_indent();
        f(self);
        self.indent -= 1;
        self.push_str("\n)");
    }

    pub(crate) fn with_group_by_expr_cache(
        &mut self,
        group_by: &[GroupByItem],
        f: impl FnOnce(&mut Self),
    ) {
        let mut cache: Vec<(Expr, Option<String>)> = Vec::new();
        for gb in group_by {
            let mut push = |e: &Expr| {
                let peeled = e.peel();
                if !matches!(peeled, Expr::Column { .. })
                    && !cache.iter().any(|(prev, _)| prev.peel() == peeled)
                {
                    cache.push((peeled.clone(), None));
                }
            };
            match gb {
                GroupByItem::Expr(e) => push(e),
                GroupByItem::Rollup(es) | GroupByItem::Cube(es) => es.iter().for_each(push),
                GroupByItem::GroupingSets(sets) => sets.iter().flatten().for_each(push),
            }
        }
        if cache.is_empty() {
            f(self);
            return;
        }
        let prev = std::mem::replace(&mut self.group_by_cache, cache);
        f(self);
        self.group_by_cache = prev;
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
                self.push_str(sep);
            }
            f(self, item);
        }
    }

    pub(crate) fn write_idents(&mut self, cols: &[String]) {
        self.write_sep(cols, ", ", |w, c| w.push_str(&quote_ident(c)));
    }

    pub(crate) fn write_order_by(&mut self, items: &[OrderBy], qualify: OrderQualify) {
        self.write_order_by_inner(items, qualify, false);
    }

    pub(crate) fn write_window_order_by(&mut self, items: &[OrderBy], qualify: OrderQualify) {
        self.write_order_by_inner(items, qualify, true);
    }

    fn write_order_by_inner(
        &mut self,
        items: &[OrderBy],
        qualify: OrderQualify,
        prefer_expr: bool,
    ) {
        self.write_sep(items, ", ", |w, ob| {
            if let Some(expr) = ob
                .expr
                .as_ref()
                .filter(|_| prefer_expr || ob.column.is_empty())
            {
                w.write_expr(expr, 0, !matches!(qualify, OrderQualify::None));
            } else {
                match qualify {
                    OrderQualify::None => {}
                    OrderQualify::Table => {
                        if let Some(t) = &ob.table {
                            w.push_str(&quote_ident(t));
                            w.sql.push('.');
                        }
                    }
                }
                w.push_str(&quote_ident(&ob.column));
            }
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_first {
                w.push_str(" NULLS FIRST");
            } else if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        });
    }

    pub(crate) fn push_array_bind(
        &mut self,
        value: Value,
        elem_type: &PgType,
        slot: Option<String>,
    ) {
        if self.inline_literals {
            if slot.is_some() {
                self.record_inline_err(crate::ddl_expr::ddl_err(if self.strict_ddl {
                    "parameter slots ($N) are not valid in DDL expressions"
                } else {
                    "parameter slots ($N) are not valid in RLS policy expressions"
                }));
                return;
            }
            let res = match &value {
                Value::Array(_, items) => {
                    crate::ddl_expr::write_ddl_array(elem_type, items, &mut self.sql)
                }
                other => crate::ddl_expr::write_ddl_value(other, Some(elem_type), &mut self.sql),
            };
            if let Err(err) = res {
                self.record_inline_err(err);
            }
            return;
        }
        if matches!(elem_type, PgType::Unknown) {
            let arr_ty = PgType::Array(Box::new(PgType::Unknown));
            self.push_bind(value, arr_ty, slot);
        } else if elem_type.uses_text_param_format() {
            let bind_ty = PgType::Array(Box::new(PgType::Text));
            let bound_val = match value {
                Value::Array(_, items) => Value::Array(PgType::Text, items),
                other => other,
            };
            self.sql.push_str("cast(");
            self.push_bind(bound_val, bind_ty, slot);
            self.sql.push_str(" AS ");
            self.sql.push_str(&elem_type.sql_name());
            self.sql.push_str("[])");
        } else {
            let arr_ty = PgType::Array(Box::new(elem_type.clone()));
            self.push_bind(value, arr_ty, slot);
        }
    }

    pub(crate) fn write_assignments_with<T>(
        &mut self,
        prefix: &str,
        indent: &str,
        items: &[T],
        mut write_item: impl FnMut(&mut Self, &T),
    ) {
        self.push_str(prefix);
        if items.len() == 1 {
            self.sql.push(' ');
            write_item(self, &items[0]);
        } else {
            self.push_str("\n");
            self.write_sep(items, ",\n", |w, item| {
                w.push_str(indent);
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
        if self.inline_literals {
            if slot.is_some() {
                self.record_inline_err(crate::ddl_expr::ddl_err(if self.strict_ddl {
                    "parameter slots ($N) are not valid in DDL expressions"
                } else {
                    "parameter slots ($N) are not valid in RLS policy expressions"
                }));
                return;
            }
            if let Err(err) =
                crate::ddl_expr::write_ddl_value(&value, Some(&pg_type), &mut self.sql)
            {
                self.record_inline_err(err);
            }
            return;
        }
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

    pub(crate) fn write_ident_parens(&mut self, idents: &[String]) {
        self.push_str(" (");
        self.write_idents(idents);
        self.push_str(")");
    }

    pub(crate) fn write_returning_sep<T>(
        &mut self,
        returning: &[T],
        wrap_multiline: bool,
        mut write_item: impl FnMut(&mut Self, &T),
    ) {
        if returning.is_empty() {
            return;
        }
        let sep = if wrap_multiline && returning.len() > 3 {
            self.push_str("\nRETURNING\n  ");
            ",\n  "
        } else {
            self.push_str("\nRETURNING ");
            ", "
        };
        self.write_sep(returning, sep, &mut write_item);
    }

    pub(crate) fn write_returning(&mut self, returning: &[ReturningItem], qualify: bool) {
        self.write_returning_sep(returning, false, |w, item| match item {
            ReturningItem::Column(c) => w.sql.push_str(&quote_ident(c)),
            ReturningItem::Qualified(q, c) => {
                w.sql.push_str(&quote_ident(q));
                w.push_str(".");
                w.sql.push_str(&quote_ident(c));
            }
            ReturningItem::Old(c) => {
                w.push_str("OLD.");
                w.sql.push_str(&quote_ident(c));
            }
            ReturningItem::New(c) => {
                w.push_str("NEW.");
                w.sql.push_str(&quote_ident(c));
            }
            ReturningItem::Expr { expr, alias } => {
                w.write_expr(expr, 0, qualify);
                if let Some(a) = alias {
                    w.push_str(" AS ");
                    w.sql.push_str(&quote_ident(a));
                }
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
        let mut q = CompiledQuery::new(
            self.sql,
            shape_hash,
            self.param_types,
            self.params,
            self.cacheable,
        );
        q.param_slots = self.param_slots;
        q.requires_pg19 = self.requires_pg19;
        q.op_tag = self.tag;
        q
    }
}

/// Fixed SipHash-2-4 keys so `shape_hash` is deterministic across processes & deploys (F19).
const SHAPE_HASH_K0: u64 = 0x7067_646f_726d_7631; // "pgdormv1"
const SHAPE_HASH_K1: u64 = 0x5f73_6861_7065_6831; // "_shapeh1"

fn sanitize_op_tag(raw: &str) -> String {
    let mut out = raw.replace(['\r', '\n', '\0'], " ");
    while out.contains("*/") || out.contains("/*") {
        out = out.replace("*/", "").replace("/*", "");
    }
    out
}

fn hash_pg_type(hasher: &mut SipHasher24, ty: &PgType) {
    hasher.write(&ty.pg_oid().to_le_bytes());
    match ty {
        PgType::Custom(name) => {
            hasher.write_u8(0xC0);
            hasher.write(&(name.len() as u64).to_le_bytes());
            hasher.write(name.as_bytes());
        }
        PgType::Unknown => {
            hasher.write_u8(0xD0);
        }
        PgType::Array(inner) => {
            hasher.write_u8(0xA0);
            hash_pg_type(hasher, inner);
        }
        _ => {}
    }
}

pub(crate) fn compute_shape_hash(sql: &str, param_types: &[PgType]) -> u64 {
    let mut hasher = SipHasher24::new_with_keys(SHAPE_HASH_K0, SHAPE_HASH_K1);
    hasher.write(&(sql.len() as u64).to_le_bytes());
    hasher.write(sql.as_bytes());
    hasher.write(&(param_types.len() as u64).to_le_bytes());
    for ty in param_types {
        hash_pg_type(&mut hasher, ty);
    }
    hasher.finish()
}
