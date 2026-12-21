//! Bind numbering, array binds, deterministic `ShapeHash`, and probe bind deduplication.

use std::hash::{Hash, Hasher};

use pgdorm_ir::{PgNumeric, PgRange, PgType, Value};
use siphasher::sip::SipHasher24;

use super::SqlWriter;

fn leaf_elem_type(mut ty: &PgType) -> &PgType {
    while let PgType::Array(inner) = ty {
        ty = inner;
    }
    ty
}

fn replace_leaf_with_text(ty: &PgType) -> PgType {
    match ty {
        PgType::Array(inner) => PgType::Array(Box::new(replace_leaf_with_text(inner))),
        _ => PgType::Text,
    }
}

fn retag_array_value_to_text(value: Value) -> Value {
    match value {
        Value::Array(inner_ty, items) => {
            let new_ty = replace_leaf_with_text(&inner_ty);
            let new_items = if matches!(inner_ty, PgType::Array(_)) {
                items.into_iter().map(retag_array_value_to_text).collect()
            } else {
                items
            };
            Value::Array(new_ty, new_items)
        }
        other => other,
    }
}

impl SqlWriter {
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
        let leaf = leaf_elem_type(elem_type);
        if matches!(leaf, PgType::Unknown) {
            let arr_ty = PgType::Array(Box::new(elem_type.clone()));
            self.push_bind(value, arr_ty, slot);
        } else if leaf.uses_text_param_format() {
            let bind_ty = PgType::Array(Box::new(replace_leaf_with_text(elem_type)));
            let bound_val = retag_array_value_to_text(value);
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
        if let PgType::Array(ref inner) = pg_type {
            let leaf = leaf_elem_type(inner);
            if leaf.uses_text_param_format() && !matches!(leaf, PgType::Unknown) {
                self.push_array_bind(value, inner, slot);
                return;
            }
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
}

/// Fixed SipHash-2-4 keys so `shape_hash` is deterministic across processes & deploys (F19).
const SHAPE_HASH_K0: u64 = 0x7067_646f_726d_7631; // "pgdormv1"
const SHAPE_HASH_K1: u64 = 0x5f73_6861_7065_6831; // "_shapeh1"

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
pub(super) struct ProbeBindKey {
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
        Value::Xid(x) => matches!(b, Value::Xid(y) if x == y),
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
        Value::Xid(v) => v.hash(state),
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
