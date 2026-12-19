//! Core SQL writer with clause-per-line formatting, `$1..$N` bind numbering, and `ShapeHash`.

use std::collections::HashMap;
use std::hash::{Hash, Hasher};

use pgdorm_ir::{push_quoted_ident, IrError, PgNumeric, PgRange, PgType, Value};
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
    probe_bind_dedupe: Option<HashMap<ProbeBindKey, usize>>,
}

fn write_returning_item(w: &mut SqlWriter, item: &ReturningItem, qualify: bool) {
    match item {
        ReturningItem::Column(c) => push_quoted_ident(&mut w.sql, c),
        ReturningItem::Qualified(q, c) => {
            push_quoted_ident(&mut w.sql, q);
            w.push_str(".");
            push_quoted_ident(&mut w.sql, c);
        }
        ReturningItem::Old(c) => {
            w.push_str("OLD.");
            push_quoted_ident(&mut w.sql, c);
        }
        ReturningItem::New(c) => {
            w.push_str("NEW.");
            push_quoted_ident(&mut w.sql, c);
        }
        ReturningItem::Expr { expr, alias } => {
            w.write_expr(expr, 0, qualify);
            if let Some(a) = alias {
                w.push_as_alias(a);
            }
        }
        ReturningItem::Aliased { item, alias } => {
            write_returning_item_base(w, item, qualify);
            w.push_as_alias(alias);
        }
    }
}

fn write_returning_item_base(w: &mut SqlWriter, item: &ReturningItem, qualify: bool) {
    match item {
        ReturningItem::Expr { expr, .. } => w.write_expr(expr, 0, qualify),
        ReturningItem::Aliased { item, .. } => write_returning_item_base(w, item, qualify),
        other => write_returning_item(w, other, qualify),
    }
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
            probe_bind_dedupe: None,
        }
    }

    pub(crate) fn new_probe() -> Self {
        let mut w = Self::new(None);
        w.cacheable = false;
        w.probe_bind_dedupe = Some(HashMap::new());
        w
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
        if let Some(dedupe) = self.probe_bind_dedupe.as_mut() {
            if slot.is_none() && pg_type.pg_oid() != 0 {
                let key = ProbeBindKey {
                    value: value.clone(),
                    pg_type: pg_type.clone(),
                };
                if let Some(&idx) = dedupe.get(&key) {
                    self.sql.push('$');
                    self.sql.push_str(self.itoa_buf.format(idx));
                    return;
                }
                let idx = self.params.len() + 1;
                dedupe.insert(key, idx);
            }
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

    pub(crate) fn push_as_alias(&mut self, alias: &str) {
        self.push_str(" AS ");
        push_quoted_ident(&mut self.sql, alias);
    }

    pub(crate) fn write_returning(&mut self, returning: &[ReturningItem], qualify: bool) {
        self.write_returning_sep(returning, false, |w, item| {
            write_returning_item(w, item, qualify);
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

/// Bind key used exclusively by SQL coverage probes to deduplicate identical `(Value, PgType)`
/// pairs while preserving bit-level float equality and distinct PostgreSQL type slots.
struct ProbeBindKey {
    value: Value,
    pg_type: PgType,
}

impl PartialEq for ProbeBindKey {
    fn eq(&self, other: &Self) -> bool {
        self.pg_type == other.pg_type && eq_value(&self.value, &other.value)
    }
}

impl Eq for ProbeBindKey {}

impl Hash for ProbeBindKey {
    fn hash<H: Hasher>(&self, state: &mut H) {
        self.pg_type.hash(state);
        hash_value(&self.value, state);
    }
}

fn eq_opt_value(a: Option<&Value>, b: Option<&Value>) -> bool {
    match (a, b) {
        (None, None) => true,
        (Some(x), Some(y)) => eq_value(x, y),
        _ => false,
    }
}

fn eq_value_slice(a: &[Value], b: &[Value]) -> bool {
    a.len() == b.len() && a.iter().zip(b).all(|(x, y)| eq_value(x, y))
}

fn eq_range(a: &PgRange, b: &PgRange) -> bool {
    a.empty == b.empty
        && a.lower_inc == b.lower_inc
        && a.upper_inc == b.upper_inc
        && eq_opt_value(a.lower.as_deref(), b.lower.as_deref())
        && eq_opt_value(a.upper.as_deref(), b.upper.as_deref())
}

fn eq_value(a: &Value, b: &Value) -> bool {
    match a {
        Value::Null => matches!(b, Value::Null),
        Value::Bool(x) => matches!(b, Value::Bool(y) if x == y),
        Value::Int2(x) => matches!(b, Value::Int2(y) if x == y),
        Value::Int4(x) => matches!(b, Value::Int4(y) if x == y),
        Value::Int8(x) => matches!(b, Value::Int8(y) if x == y),
        Value::Float4(x) => matches!(b, Value::Float4(y) if x.to_bits() == y.to_bits()),
        Value::Float8(x) => matches!(b, Value::Float8(y) if x.to_bits() == y.to_bits()),
        Value::Text(x) => matches!(b, Value::Text(y) if x == y),
        Value::Bytea(x) => matches!(b, Value::Bytea(y) if x == y),
        other => eq_value_ids_and_time(other, b),
    }
}

fn eq_value_ids_and_time(a: &Value, b: &Value) -> bool {
    match a {
        Value::Uuid(x) => matches!(b, Value::Uuid(y) if x == y),
        Value::Oid8(x) => matches!(b, Value::Oid8(y) if x == y),
        Value::Xid8(x) => matches!(b, Value::Xid8(y) if x == y),
        Value::PgLsn(x) => matches!(b, Value::PgLsn(y) if x == y),
        Value::Tid(xb, xo) => matches!(b, Value::Tid(yb, yo) if xb == yb && xo == yo),
        Value::DateDays(x) => matches!(b, Value::DateDays(y) if x == y),
        Value::TimeMicros(x) => matches!(b, Value::TimeMicros(y) if x == y),
        Value::TimestampMicros(x) => matches!(b, Value::TimestampMicros(y) if x == y),
        Value::TimestamptzMicros(x) => matches!(b, Value::TimestamptzMicros(y) if x == y),
        other => eq_value_structured(other, b),
    }
}

fn eq_value_structured(a: &Value, b: &Value) -> bool {
    match a {
        Value::Interval {
            micros,
            days,
            months,
        } => {
            matches!(b, Value::Interval { micros: m2, days: d2, months: mo2 } if micros == m2 && days == d2 && months == mo2)
        }
        Value::Numeric(x) => matches!(b, Value::Numeric(y) if x == y),
        Value::Json(x) => matches!(b, Value::Json(y) if x == y),
        Value::Jsonb(x) => matches!(b, Value::Jsonb(y) if x == y),
        Value::Inet { family, bits, addr } => {
            matches!(b, Value::Inet { family: f2, bits: b2, addr: a2 } if family == f2 && bits == b2 && addr == a2)
        }
        Value::Cidr { family, bits, addr } => {
            matches!(b, Value::Cidr { family: f2, bits: b2, addr: a2 } if family == f2 && bits == b2 && addr == a2)
        }
        Value::Range(st, r) => matches!(b, Value::Range(st2, r2) if st == st2 && eq_range(r, r2)),
        Value::Array(ty, xs) => {
            matches!(b, Value::Array(ty2, ys) if ty == ty2 && eq_value_slice(xs, ys))
        }
        Value::Record(xs) => matches!(b, Value::Record(ys) if eq_value_slice(xs, ys)),
        _ => false,
    }
}

fn hash_numeric<H: Hasher>(n: &PgNumeric, state: &mut H) {
    std::mem::discriminant(n).hash(state);
    if let PgNumeric::Finite {
        negative,
        weight,
        dscale,
        digits,
    } = n
    {
        negative.hash(state);
        weight.hash(state);
        dscale.hash(state);
        digits.hash(state);
    }
}

fn hash_range<H: Hasher>(r: &PgRange, state: &mut H) {
    r.empty.hash(state);
    r.lower_inc.hash(state);
    r.upper_inc.hash(state);
    r.lower.is_some().hash(state);
    if let Some(v) = &r.lower {
        hash_value(v, state);
    }
    r.upper.is_some().hash(state);
    if let Some(v) = &r.upper {
        hash_value(v, state);
    }
}

fn hash_value<H: Hasher>(value: &Value, state: &mut H) {
    std::mem::discriminant(value).hash(state);
    match value {
        Value::Null => {}
        Value::Bool(v) => v.hash(state),
        Value::Int2(v) => v.hash(state),
        Value::Int4(v) => v.hash(state),
        Value::Int8(v) => v.hash(state),
        Value::Float4(v) => v.to_bits().hash(state),
        Value::Float8(v) => v.to_bits().hash(state),
        Value::Text(v) | Value::Json(v) | Value::Jsonb(v) => v.hash(state),
        Value::Bytea(v) => v.hash(state),
        Value::Uuid(v) => v.hash(state),
        Value::DateDays(v) => v.hash(state),
        Value::TimeMicros(v) | Value::TimestampMicros(v) | Value::TimestamptzMicros(v) => {
            v.hash(state);
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            micros.hash(state);
            days.hash(state);
            months.hash(state);
        }
        Value::Numeric(n) => hash_numeric(n, state),
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            family.hash(state);
            bits.hash(state);
            addr.hash(state);
        }
        Value::Range(st, r) => {
            st.hash(state);
            hash_range(r, state);
        }
        Value::Array(ty, items) => {
            ty.hash(state);
            items.len().hash(state);
            for item in items {
                hash_value(item, state);
            }
        }
        Value::Oid8(v) | Value::Xid8(v) | Value::PgLsn(v) => v.hash(state),
        Value::Tid(b, o) => {
            b.hash(state);
            o.hash(state);
        }
        Value::Record(items) => {
            items.len().hash(state);
            for item in items {
                hash_value(item, state);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use pgdorm_ir::RangeSubType;

    #[test]
    fn probe_mode_deduplicates_identical_value_and_type_pairs() {
        let mut w = SqlWriter::new_probe();
        w.push_param(Value::Int4(42), PgType::Int4);
        w.push_str(", ");
        w.push_param(Value::Int4(42), PgType::Int4);
        w.push_str(", ");
        w.push_param(Value::Int4(7), PgType::Int4);
        w.push_str(", ");
        w.push_param(Value::Int4(42), PgType::Int4);
        let q = w.finish();
        assert_eq!(q.sql, "$1, $1, $2, $1");
        assert_eq!(q.params, vec![Value::Int4(42), Value::Int4(7)]);
        assert_eq!(q.param_types, vec![PgType::Int4, PgType::Int4]);
        assert!(!q.is_safe_to_cache_prepared);
    }

    #[test]
    fn production_mode_does_not_deduplicate_binds() {
        let mut w = SqlWriter::new(None);
        w.push_param(Value::Int4(42), PgType::Int4);
        w.push_str(", ");
        w.push_param(Value::Int4(42), PgType::Int4);
        let q = w.finish();
        assert_eq!(q.sql, "$1, $2");
        assert_eq!(q.params.len(), 2);
        assert!(q.is_safe_to_cache_prepared);
    }

    #[test]
    fn probe_mode_isolates_distinct_types_and_zero_oid_and_slots() {
        let mut w = SqlWriter::new_probe();
        w.push_param(Value::Int4(1), PgType::Int4);
        w.push_str(", ");
        w.push_param(Value::Int8(1), PgType::Int8);
        w.push_str(", ");
        w.push_param(Value::Text("english".into()), PgType::Text);
        w.push_str(", ");
        w.push_param(Value::Text("english".into()), PgType::Regconfig);
        w.push_str(", ");
        w.push_param(Value::Text("x".into()), PgType::Unknown);
        w.push_str(", ");
        w.push_param(Value::Text("x".into()), PgType::Unknown);
        w.push_str(", ");
        w.push_param(
            Value::Text("active".into()),
            PgType::Custom("dorm.status".into()),
        );
        w.push_str(", ");
        w.push_param(
            Value::Text("active".into()),
            PgType::Custom("dorm.status".into()),
        );
        w.push_str(", ");
        w.push_param_slot("p".into(), PgType::Int4);
        w.push_str(", ");
        w.push_param_slot("p".into(), PgType::Int4);
        let q = w.finish();
        assert_eq!(q.sql, "$1, $2, $3, $4, $5, $6, $7, $8, $9, $10");
        assert_eq!(q.params.len(), 10);
    }

    #[test]
    fn probe_mode_float_bits_and_compound_values() {
        let mut w = SqlWriter::new_probe();
        w.push_param(Value::Float8(0.0), PgType::Float8);
        w.push_str(", ");
        w.push_param(Value::Float8(-0.0), PgType::Float8);
        w.push_str(", ");
        w.push_param(Value::Float8(0.0), PgType::Float8);
        w.push_str(", ");
        w.push_param(Value::Float4(f32::NAN), PgType::Float4);
        w.push_str(", ");
        w.push_param(Value::Float4(f32::NAN), PgType::Float4);
        let rng = Value::Range(
            RangeSubType::Int4,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Int4(1))),
                upper: Some(Box::new(Value::Int4(10))),
                lower_inc: true,
                upper_inc: false,
            },
        );
        w.push_str(", ");
        w.push_param(rng.clone(), PgType::Range(RangeSubType::Int4));
        w.push_str(", ");
        w.push_param(rng, PgType::Range(RangeSubType::Int4));
        let num = Value::Numeric(PgNumeric::Finite {
            negative: false,
            weight: 0,
            dscale: 2,
            digits: vec![1, 5000],
        });
        let num_ty = PgType::Numeric {
            precision: Some(10),
            scale: Some(2),
        };
        w.push_str(", ");
        w.push_param(num.clone(), num_ty.clone());
        w.push_str(", ");
        w.push_param(num, num_ty);
        let arr = Value::Array(PgType::Int4, vec![Value::Int4(1), Value::Int4(2)]);
        w.push_str(", ");
        w.push_param(arr.clone(), PgType::Array(Box::new(PgType::Int4)));
        w.push_str(", ");
        w.push_param(arr, PgType::Array(Box::new(PgType::Int4)));
        w.push_str(", ");
        let u = Default::default();
        w.push_param(Value::Uuid(u), PgType::Uuid);
        w.push_str(", ");
        w.push_param(Value::Uuid(u), PgType::Uuid);
        let q = w.finish();
        assert_eq!(q.sql, "$1, $2, $1, $3, $3, $4, $4, $5, $5, $6, $6, $7, $7");
        assert_eq!(q.params.len(), 7);
    }

    #[test]
    fn probe_mode_dedupes_all_remaining_value_variants() {
        let pairs: Vec<(Value, PgType)> = vec![
            (Value::Null, PgType::Text),
            (Value::Bool(true), PgType::Bool),
            (Value::Int2(3), PgType::Int2),
            (Value::Int8(9), PgType::Int8),
            (Value::Bytea(vec![1, 2]), PgType::Bytea),
            (Value::DateDays(10), PgType::Date),
            (Value::TimeMicros(20), PgType::Time),
            (Value::TimestampMicros(30), PgType::Timestamp),
            (Value::TimestamptzMicros(40), PgType::Timestamptz),
            (
                Value::Interval {
                    micros: 1,
                    days: 2,
                    months: 3,
                },
                PgType::Interval,
            ),
            (Value::Json("{}".into()), PgType::Json),
            (Value::Jsonb("{}".into()), PgType::Jsonb),
            (
                Value::Inet {
                    family: 2,
                    bits: 32,
                    addr: vec![127, 0, 0, 1],
                },
                PgType::Inet,
            ),
            (
                Value::Cidr {
                    family: 2,
                    bits: 24,
                    addr: vec![10, 0, 0, 0],
                },
                PgType::Cidr,
            ),
            (Value::Oid8(11), PgType::Oid8),
            (Value::Xid8(12), PgType::Xid8),
            (Value::PgLsn(13), PgType::PgLsn),
            (Value::Tid(1, 2), PgType::Tid),
            (
                Value::Record(vec![Value::Int4(1), Value::Text("a".into())]),
                PgType::Record,
            ),
        ];
        let mut w = SqlWriter::new_probe();
        for (v, ty) in &pairs {
            w.push_param(v.clone(), ty.clone());
            w.push_str(", ");
            w.push_param(v.clone(), ty.clone());
            w.push_str("; ");
        }
        let q = w.finish();
        assert_eq!(q.params.len(), pairs.len());
    }
}
