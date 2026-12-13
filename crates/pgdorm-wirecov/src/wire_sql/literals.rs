//! Literal parsing, PG integer width inference, homogeneous `IN` lists, and `VALUES` matrix unification.

use pgdorm_ir::{PgNumeric, PgType, Value};
use sqlparser::ast::{self, CastKind, Expr as SqlExpr, UnaryOperator, Value as SqlValue};

use crate::wire_sql::types::lower_data_type;
use crate::wire_sql::LowerCtx;
use pgdorm_compiler::ast::{Expr, UnnestTable};
use pgdorm_compiler::coverage::ProbeSkipReason;

/// Controls whether a bare inline string literal hoists as `PgType::Unknown` (OID 0) or `PgType::Text` (OID 25).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum StrLiteralTypeCtx {
    /// Type-constrained slot (`col = '2026-01-01'`, `col LIKE '%x'`, `COALESCE(col, 'a')`).
    Constrained,
    /// Unconstrained slot (`SELECT 'a'`, `CASE THEN 'a'`, `func('a')`, `CAST('a' AS T)`).
    Unconstrained,
}

/// Parse a PostgreSQL `$k` (1-based) positional placeholder into `Some(k)`.
pub(crate) fn parse_placeholder_slot(raw: &str) -> Option<usize> {
    let digits = raw.strip_prefix('$')?;
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let idx: usize = digits.parse().ok()?;
    (idx >= 1).then_some(idx)
}

/// Resolve a 1-based client bind slot OID into a `PgType` (`PgType::Unknown` if omitted or unknown OID).
pub(crate) fn client_slot_pg_type(slot: usize, client_param_oids: &[u32]) -> PgType {
    client_param_oids
        .get(slot.saturating_sub(1))
        .copied()
        .and_then(PgType::from_oid)
        .unwrap_or(PgType::Unknown)
}

/// Unwrap parenthesized `Expr::Nested` wrappers.
pub(crate) fn unwrap_nested(mut expr: &SqlExpr) -> &SqlExpr {
    while let SqlExpr::Nested(inner) = expr {
        expr = inner;
    }
    expr
}

/// Returns `true` if `expr` is an untyped literal (`NULL` or a bare string literal) that cannot
/// constrain a sibling string literal's PostgreSQL type.
pub(crate) fn is_untyped_literal_expr(expr: &SqlExpr) -> bool {
    match unwrap_nested(expr) {
        SqlExpr::Value(v) => {
            matches!(v.value, SqlValue::Null) || extract_sql_string(&v.value).is_some()
        }
        _ => false,
    }
}

/// Extract text payload from any SQL string literal variant.
pub(crate) fn extract_sql_string(val: &SqlValue) -> Option<&str> {
    match val {
        SqlValue::SingleQuotedString(s)
        | SqlValue::EscapedStringLiteral(s)
        | SqlValue::NationalStringLiteral(s)
        | SqlValue::UnicodeStringLiteral(s) => Some(s.as_str()),
        SqlValue::DollarQuotedString(dq) => Some(dq.value.as_str()),
        _ => None,
    }
}

/// Parse a numeric literal using PostgreSQL lexer width rules (`i32` -> `Int4`, `i64` -> `Int8`, else `Numeric`/`Float8`).
pub(crate) fn parse_numeric_literal(
    raw: &str,
    neg: bool,
) -> Result<(Value, PgType), ProbeSkipReason> {
    let signed = if neg {
        format!("-{raw}")
    } else {
        raw.to_owned()
    };
    let is_int = !raw.contains(['.', 'e', 'E']);
    if is_int {
        if let Ok(v) = signed.parse::<i32>() {
            return Ok((Value::Int4(v), PgType::Int4));
        }
        if let Ok(v) = signed.parse::<i64>() {
            return Ok((Value::Int8(v), PgType::Int8));
        }
    }
    if let Ok(num) = signed.parse::<PgNumeric>() {
        return Ok((
            Value::Numeric(num),
            PgType::Numeric {
                precision: None,
                scale: None,
            },
        ));
    }
    if let Ok(f) = signed.parse::<f64>() {
        return Ok((Value::Float8(f), PgType::Float8));
    }
    Err(ProbeSkipReason::UnsupportedSql("numeric_literal".into()))
}

/// Lower a `sqlparser::ast::Value` into a `pgdorm_compiler::ast::Expr`.
pub(crate) fn lower_value(
    val: &SqlValue,
    str_ctx: StrLiteralTypeCtx,
    ctx: &LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match val {
        SqlValue::Null => Ok(Expr::Null),
        SqlValue::Boolean(b) => Ok(Expr::Param {
            value: Value::Bool(*b),
            pg_type: PgType::Bool,
        }),
        SqlValue::Number(raw, _) => {
            let (value, pg_type) = parse_numeric_literal(raw, false)?;
            Ok(Expr::Param { value, pg_type })
        }
        SqlValue::Placeholder(raw) => {
            let slot = parse_placeholder_slot(raw)
                .ok_or_else(|| ProbeSkipReason::UnsupportedSql("non_pg_placeholder".into()))?;
            let pg_type = client_slot_pg_type(slot, ctx.client_param_oids);
            Ok(Expr::ParamSlot {
                name: format!("${slot}"),
                pg_type,
            })
        }
        other => {
            if let Some(s) = extract_sql_string(other) {
                let pg_type = match str_ctx {
                    StrLiteralTypeCtx::Constrained => PgType::Unknown,
                    StrLiteralTypeCtx::Unconstrained => PgType::Text,
                };
                Ok(Expr::Param {
                    value: Value::Text(s.to_owned()),
                    pg_type,
                })
            } else {
                Err(ProbeSkipReason::UnsupportedSql("literal_value".into()))
            }
        }
    }
}

/// Lower `DATE '...'`, `TIMESTAMP '...'`, `UUID '...'`, etc. to `cast($N AS <TYPE>)`.
pub(crate) fn lower_typed_string(ts: &ast::TypedString) -> Result<Expr, ProbeSkipReason> {
    let pg_type = lower_data_type(&ts.data_type)?;
    let s = extract_sql_string(&ts.value.value)
        .ok_or_else(|| ProbeSkipReason::UnsupportedSql("typed_string_value".into()))?;
    Ok(Expr::Cast {
        expr: Box::new(Expr::Param {
            value: Value::Text(s.to_owned()),
            pg_type: PgType::Text,
        }),
        pg_type,
    })
}

/// Lower `INTERVAL '1 microsecond'` or `INTERVAL '1' DAY` to `cast($N AS INTERVAL)`.
pub(crate) fn lower_interval(iv: &ast::Interval) -> Result<Expr, ProbeSkipReason> {
    let SqlExpr::Value(v) = unwrap_nested(&iv.value) else {
        return Err(ProbeSkipReason::UnsupportedSql("interval_expr".into()));
    };
    let Some(base) = extract_sql_string(&v.value) else {
        return Err(ProbeSkipReason::UnsupportedSql("interval_value".into()));
    };
    let text = match (&iv.leading_field, &iv.last_field) {
        (None, None) => base.to_owned(),
        (Some(lead), None) => format!("{base} {lead}"),
        (Some(lead), Some(last)) => format!("{base} {lead} TO {last}"),
        (None, Some(last)) => format!("{base} {last}"),
    };
    Ok(Expr::Cast {
        expr: Box::new(Expr::Param {
            value: Value::Text(text),
            pg_type: PgType::Text,
        }),
        pg_type: PgType::Interval,
    })
}

enum CellLit {
    Null(Option<PgType>),
    Val(Value, PgType),
}

fn coerce_str_to_target(s: &str, target: &PgType) -> Option<Value> {
    match target {
        PgType::Text
        | PgType::Varchar(_)
        | PgType::Unknown
        | PgType::Custom(_)
        | PgType::Jsonpath
        | PgType::Tsvector
        | PgType::Tsquery
        | PgType::Regconfig => Some(Value::Text(s.to_owned())),
        PgType::Json => Some(Value::Json(s.to_owned())),
        PgType::Jsonb => Some(Value::Jsonb(s.to_owned())),
        PgType::Bool => match s.trim().to_ascii_lowercase().as_str() {
            "true" | "t" | "1" | "yes" | "y" | "on" => Some(Value::Bool(true)),
            "false" | "f" | "0" | "no" | "n" | "off" => Some(Value::Bool(false)),
            _ => None,
        },
        PgType::Int2 => s.trim().parse::<i16>().ok().map(Value::Int2),
        PgType::Int4 => s.trim().parse::<i32>().ok().map(Value::Int4),
        PgType::Int8 => s.trim().parse::<i64>().ok().map(Value::Int8),
        PgType::Float4 => s.trim().parse::<f32>().ok().map(Value::Float4),
        PgType::Float8 => s.trim().parse::<f64>().ok().map(Value::Float8),
        PgType::Numeric { .. } => s.trim().parse::<PgNumeric>().ok().map(Value::Numeric),
        _ => None,
    }
}

fn coerce_val_to_target(val: Value, target: &PgType) -> Option<Value> {
    match (val, target) {
        (Value::Null, _) => Some(Value::Null),
        (Value::Bool(b), PgType::Bool) => Some(Value::Bool(b)),
        (Value::Int2(n), PgType::Int2) => Some(Value::Int2(n)),
        (Value::Int2(n), PgType::Int4) => Some(Value::Int4(i32::from(n))),
        (Value::Int2(n), PgType::Int8) => Some(Value::Int8(i64::from(n))),
        (Value::Int4(n), PgType::Int2) => i16::try_from(n).ok().map(Value::Int2),
        (Value::Int4(n), PgType::Int4) => Some(Value::Int4(n)),
        (Value::Int4(n), PgType::Int8) => Some(Value::Int8(i64::from(n))),
        (Value::Int8(n), PgType::Int2) => i16::try_from(n).ok().map(Value::Int2),
        (Value::Int8(n), PgType::Int4) => i32::try_from(n).ok().map(Value::Int4),
        (Value::Int8(n), PgType::Int8) => Some(Value::Int8(n)),
        (Value::Int4(n), PgType::Float4) => Some(Value::Float4(n as f32)),
        (Value::Int4(n), PgType::Float8) => Some(Value::Float8(f64::from(n))),
        (Value::Int8(n), PgType::Float8) => Some(Value::Float8(n as f64)),
        (Value::Int4(n), PgType::Numeric { .. }) => n.to_string().parse().ok().map(Value::Numeric),
        (Value::Int8(n), PgType::Numeric { .. }) => n.to_string().parse().ok().map(Value::Numeric),
        (Value::Numeric(n), PgType::Numeric { .. }) => Some(Value::Numeric(n)),
        (Value::Numeric(n), PgType::Float4) => n.to_string().parse::<f32>().ok().map(Value::Float4),
        (Value::Numeric(n), PgType::Float8) => n.to_string().parse::<f64>().ok().map(Value::Float8),
        (Value::Float8(f), PgType::Float4) => Some(Value::Float4(f as f32)),
        (Value::Float8(f), PgType::Float8) => Some(Value::Float8(f)),
        (Value::Text(s), target) => coerce_str_to_target(&s, target),
        _ => None,
    }
}

fn extract_cell_lit(expr: &SqlExpr, bare_str_ty: PgType) -> Option<CellLit> {
    match unwrap_nested(expr) {
        SqlExpr::Value(v) => match &v.value {
            SqlValue::Null => Some(CellLit::Null(None)),
            SqlValue::Boolean(b) => Some(CellLit::Val(Value::Bool(*b), PgType::Bool)),
            SqlValue::Number(raw, _) => {
                let (val, ty) = parse_numeric_literal(raw, false).ok()?;
                Some(CellLit::Val(val, ty))
            }
            other => extract_sql_string(other)
                .map(|s| CellLit::Val(Value::Text(s.to_owned()), bare_str_ty)),
        },
        SqlExpr::UnaryOp {
            op: op @ (UnaryOperator::Minus | UnaryOperator::Plus),
            expr: inner,
        } => {
            let SqlExpr::Value(v) = unwrap_nested(inner) else {
                return None;
            };
            let SqlValue::Number(raw, _) = &v.value else {
                return None;
            };
            let (val, ty) = parse_numeric_literal(raw, matches!(op, UnaryOperator::Minus)).ok()?;
            Some(CellLit::Val(val, ty))
        }
        SqlExpr::Cast {
            kind: CastKind::Cast | CastKind::DoubleColon,
            expr: inner,
            data_type,
            format: None,
            ..
        } => {
            let target = lower_data_type(data_type).ok()?;
            match extract_cell_lit(inner, PgType::Text)? {
                CellLit::Null(_) => Some(CellLit::Null(Some(target))),
                CellLit::Val(val, _) => {
                    let coerced = coerce_val_to_target(val, &target)?;
                    Some(CellLit::Val(coerced, target))
                }
            }
        }
        SqlExpr::TypedString(ts) => {
            let target = lower_data_type(&ts.data_type).ok()?;
            let s = extract_sql_string(&ts.value.value)?;
            let coerced = coerce_str_to_target(s, &target)?;
            Some(CellLit::Val(coerced, target))
        }
        _ => None,
    }
}

fn unify_two_types(a: &PgType, b: &PgType) -> Option<PgType> {
    if a == b {
        return Some(a.clone());
    }
    match (a, b) {
        (PgType::Int2, PgType::Int4) | (PgType::Int4, PgType::Int2) => Some(PgType::Int4),
        (PgType::Int2 | PgType::Int4, PgType::Int8)
        | (PgType::Int8, PgType::Int2 | PgType::Int4) => Some(PgType::Int8),
        (PgType::Int2 | PgType::Int4 | PgType::Int8, PgType::Numeric { .. })
        | (PgType::Numeric { .. }, PgType::Int2 | PgType::Int4 | PgType::Int8)
        | (PgType::Numeric { .. }, PgType::Numeric { .. }) => Some(PgType::Numeric {
            precision: None,
            scale: None,
        }),
        (PgType::Float4, PgType::Float8)
        | (PgType::Float8, PgType::Float4)
        | (
            PgType::Int2 | PgType::Int4 | PgType::Int8 | PgType::Numeric { .. },
            PgType::Float4 | PgType::Float8,
        )
        | (
            PgType::Float4 | PgType::Float8,
            PgType::Int2 | PgType::Int4 | PgType::Int8 | PgType::Numeric { .. },
        ) => Some(PgType::Float8),
        (
            PgType::Text | PgType::Varchar(_) | PgType::Unknown,
            PgType::Text | PgType::Varchar(_) | PgType::Unknown,
        ) => Some(PgType::Text),
        _ => None,
    }
}

fn promote_value(val: Value, target: &PgType) -> Option<Value> {
    if matches!(val, Value::Null) {
        return Some(Value::Null);
    }
    match (&val, target) {
        (Value::Bool(_), PgType::Bool)
        | (Value::Int2(_), PgType::Int2)
        | (Value::Int4(_), PgType::Int4)
        | (Value::Int8(_), PgType::Int8)
        | (Value::Float4(_), PgType::Float4)
        | (Value::Float8(_), PgType::Float8)
        | (Value::Numeric(_), PgType::Numeric { .. })
        | (
            Value::Text(_),
            PgType::Text | PgType::Varchar(_) | PgType::Unknown | PgType::Custom(_),
        )
        | (Value::Json(_), PgType::Json)
        | (Value::Jsonb(_), PgType::Jsonb) => Some(val),
        (Value::Int2(n), PgType::Int4) => Some(Value::Int4(i32::from(*n))),
        (Value::Int2(n), PgType::Int8) => Some(Value::Int8(i64::from(*n))),
        (Value::Int4(n), PgType::Int8) => Some(Value::Int8(i64::from(*n))),
        (Value::Int2(n), PgType::Numeric { .. }) => n.to_string().parse().ok().map(Value::Numeric),
        (Value::Int4(n), PgType::Numeric { .. }) => n.to_string().parse().ok().map(Value::Numeric),
        (Value::Int8(n), PgType::Numeric { .. }) => n.to_string().parse().ok().map(Value::Numeric),
        (Value::Int2(n), PgType::Float8) => Some(Value::Float8(f64::from(*n))),
        (Value::Int4(n), PgType::Float8) => Some(Value::Float8(f64::from(*n))),
        (Value::Int8(n), PgType::Float8) => Some(Value::Float8(*n as f64)),
        (Value::Numeric(n), PgType::Float8) => n.to_string().parse::<f64>().ok().map(Value::Float8),
        (Value::Float4(f), PgType::Float8) => Some(Value::Float8(f64::from(*f))),
        _ => None,
    }
}

/// Attempt to hoist a homogeneous, non-NULL literal `IN (...)` / `ANY(ARRAY[...])` list into `(elem_type, values)`.
pub(crate) fn try_lower_literal_in_list(
    list: &[SqlExpr],
    lhs_is_untyped: bool,
) -> Option<(PgType, Vec<Value>)> {
    if list.is_empty() {
        return None;
    }
    let bare_str_ty = if lhs_is_untyped {
        PgType::Text
    } else {
        PgType::Unknown
    };
    let mut unified: Option<PgType> = None;
    let mut raw_vals = Vec::with_capacity(list.len());
    for item in list {
        let CellLit::Val(val, ty) = extract_cell_lit(item, bare_str_ty.clone())? else {
            return None;
        };
        unified = Some(match unified {
            None => ty,
            Some(prev) => unify_two_types(&prev, &ty)?,
        });
        raw_vals.push(val);
    }
    let elem_type = unified?;
    let promoted = raw_vals
        .into_iter()
        .map(|v| promote_value(v, &elem_type))
        .collect::<Option<Vec<_>>>()?;
    Some((elem_type, promoted))
}

/// Attempt to hoist a standalone homogeneous literal `ARRAY[...]` expression (allowing `NULL` elements).
pub(crate) fn try_lower_literal_array(
    list: &[SqlExpr],
    str_ctx: StrLiteralTypeCtx,
) -> Option<(PgType, Vec<Value>)> {
    if list.is_empty() {
        return None;
    }
    let bare_str_ty = match str_ctx {
        StrLiteralTypeCtx::Constrained => PgType::Unknown,
        StrLiteralTypeCtx::Unconstrained => PgType::Text,
    };
    let mut unified: Option<PgType> = None;
    let mut raw_vals = Vec::with_capacity(list.len());
    for item in list {
        match extract_cell_lit(item, bare_str_ty.clone())? {
            CellLit::Null(opt_ty) => {
                if let Some(ty) = opt_ty {
                    unified = Some(match unified {
                        None => ty,
                        Some(prev) => unify_two_types(&prev, &ty)?,
                    });
                }
                raw_vals.push(Value::Null);
            }
            CellLit::Val(val, ty) => {
                unified = Some(match unified {
                    None => ty,
                    Some(prev) => unify_two_types(&prev, &ty)?,
                });
                raw_vals.push(val);
            }
        }
    }
    let elem_type = unified.unwrap_or(bare_str_ty);
    let promoted = raw_vals
        .into_iter()
        .map(|v| promote_value(v, &elem_type))
        .collect::<Option<Vec<_>>>()?;
    Some((elem_type, promoted))
}

/// Coerce a literal list explicitly to `target_elem` (for `ARRAY[...]::T[]`).
pub(crate) fn try_lower_typed_literal_array(
    list: &[SqlExpr],
    target_elem: &PgType,
) -> Option<Vec<Value>> {
    let mut vals = Vec::with_capacity(list.len());
    for item in list {
        match extract_cell_lit(item, target_elem.clone())? {
            CellLit::Null(_) => vals.push(Value::Null),
            CellLit::Val(val, _) => vals.push(coerce_val_to_target(val, target_elem)?),
        }
    }
    Some(vals)
}

/// Columnar `(types, arrays)` produced from a rectangular literal `VALUES` matrix.
pub(crate) type ValuesMatrix = (Vec<PgType>, Vec<Vec<Value>>);

/// Unify a rectangular literal `VALUES (...), (...)` matrix into columnar `(types, arrays)`.
///
/// Bare string literals always use `PgType::Text` because `unnest(anyarray)` rejects `PgType::Unknown`.
pub(crate) fn try_lower_values_matrix(
    rows: &[ast::Parens<Vec<SqlExpr>>],
) -> Result<Option<ValuesMatrix>, ProbeSkipReason> {
    let Some(first) = rows.first() else {
        return Ok(None);
    };
    let ncols = first.content.len();
    if ncols == 0 || rows.iter().any(|r| r.content.len() != ncols) {
        return Ok(None);
    }
    let mut parsed_cols: Vec<Vec<CellLit>> =
        (0..ncols).map(|_| Vec::with_capacity(rows.len())).collect();
    for row in rows {
        for (c, cell) in row.content.iter().enumerate() {
            let Some(lit) = extract_cell_lit(cell, PgType::Text) else {
                return Ok(None);
            };
            parsed_cols[c].push(lit);
        }
    }
    let mut col_types = Vec::with_capacity(ncols);
    let mut col_arrays = Vec::with_capacity(ncols);
    for col in parsed_cols {
        let (ty, vals) = unify_values_column(col)?;
        col_types.push(ty);
        col_arrays.push(vals);
    }
    Ok(Some((col_types, col_arrays)))
}

fn unify_values_column(cells: Vec<CellLit>) -> Result<(PgType, Vec<Value>), ProbeSkipReason> {
    let mut unified: Option<PgType> = None;
    let mut vals = Vec::with_capacity(cells.len());
    for cell in cells {
        match cell {
            CellLit::Null(opt_ty) => {
                if let Some(ty) = opt_ty {
                    unified = Some(match unified {
                        None => ty,
                        Some(prev) => unify_two_types(&prev, &ty).ok_or_else(|| {
                            ProbeSkipReason::UnsupportedSql("heterogeneous_values_column".into())
                        })?,
                    });
                }
                vals.push(Value::Null);
            }
            CellLit::Val(val, ty) => {
                unified = Some(match unified {
                    None => ty,
                    Some(prev) => unify_two_types(&prev, &ty).ok_or_else(|| {
                        ProbeSkipReason::UnsupportedSql("heterogeneous_values_column".into())
                    })?,
                });
                vals.push(val);
            }
        }
    }
    let final_ty = unified.unwrap_or(PgType::Text);
    let promoted = vals
        .into_iter()
        .map(|v| {
            promote_value(v, &final_ty).ok_or_else(|| {
                ProbeSkipReason::UnsupportedSql("heterogeneous_values_column".into())
            })
        })
        .collect::<Result<Vec<_>, _>>()?;
    Ok((final_ty, promoted))
}

/// Build a canonical `UnnestTable` (`_v(c0, c1, ..., ord)`) from a rectangular literal `VALUES` matrix.
pub(crate) fn build_values_unnest_table(
    col_types: Vec<PgType>,
    col_arrays: Vec<Vec<Value>>,
) -> UnnestTable {
    let columns = (0..col_types.len()).map(|i| format!("c{i}")).collect();
    UnnestTable {
        alias: "_v".to_owned(),
        columns,
        column_types: col_types,
        column_arrays: col_arrays,
    }
}
