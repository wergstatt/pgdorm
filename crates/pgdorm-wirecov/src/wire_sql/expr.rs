//! `sqlparser::ast::Expr` lowering into `pgdorm_compiler::ast::Expr`.

use pgdorm_ir::PgType;
use sqlparser::ast::{
    self, BinaryOperator, CastKind, DuplicateTreatment, Expr as SqlExpr, FunctionArg,
    FunctionArgExpr, FunctionArgumentClause, FunctionArguments, InTarget, TrimWhereField,
    UnaryOperator, Value as SqlValue, WindowFrameBound, WindowFrameUnits, WindowType,
};

use crate::wire_sql::literals::{
    client_slot_pg_type, extract_sql_string, is_untyped_literal_expr, lower_interval,
    lower_typed_string, lower_value, parse_numeric_literal, parse_placeholder_slot,
    try_lower_literal_array, try_lower_literal_in_list, try_lower_typed_literal_array,
    unwrap_nested, StrLiteralTypeCtx,
};
use crate::wire_sql::query::{lower_order_by_expr, lower_subquery_to_select};
use crate::wire_sql::types::{lower_data_type, object_name_single, object_name_to_pair, pg_ident};
use crate::wire_sql::LowerCtx;
use pgdorm_compiler::ast::{
    BinOp, Expr, ExtractField, FrameBound, FrameUnits, FuncExpr, FuncName, OrderBy, WindowFrame,
    WindowSpec,
};
use pgdorm_compiler::coverage::ProbeSkipReason;

/// Lower a `sqlparser::ast::Expr` with the given string-literal typing context.
pub(crate) fn lower_expr(
    expr: &SqlExpr,
    str_ctx: StrLiteralTypeCtx,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match expr {
        SqlExpr::Nested(inner) => lower_expr(inner, str_ctx, ctx),
        SqlExpr::Identifier(ident) => Ok(Expr::Column {
            table: None,
            name: pg_ident(ident),
        }),
        SqlExpr::CompoundIdentifier(idents) => lower_compound_ident(idents, ctx),
        SqlExpr::Value(v) => lower_value(&v.value, str_ctx, ctx),
        SqlExpr::TypedString(ts) => lower_typed_string(ts),
        SqlExpr::Interval(iv) => lower_interval(iv),
        SqlExpr::Wildcard(_) => Ok(Expr::Star),
        SqlExpr::QualifiedWildcard(obj, _) => Ok(Expr::QualifiedStar(object_name_single(obj)?)),
        SqlExpr::UnaryOp { op, expr: inner } => lower_unary_op(*op, inner, str_ctx, ctx),
        SqlExpr::BinaryOp { left, op, right } => lower_binary_op(left, op, right, ctx),
        SqlExpr::IsNull(e) => Ok(Expr::IsNull(Box::new(lower_expr(
            e,
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?))),
        SqlExpr::IsNotNull(e) => Ok(Expr::IsNotNull(Box::new(lower_expr(
            e,
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?))),
        SqlExpr::IsTrue(e) => lower_is_bool(e, true, false, ctx),
        SqlExpr::IsNotTrue(e) => lower_is_bool(e, true, true, ctx),
        SqlExpr::IsFalse(e) => lower_is_bool(e, false, false, ctx),
        SqlExpr::IsNotFalse(e) => lower_is_bool(e, false, true, ctx),
        SqlExpr::IsUnknown(e) => Ok(Expr::IsNull(Box::new(lower_expr(
            e,
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?))),
        SqlExpr::IsNotUnknown(e) => Ok(Expr::IsNotNull(Box::new(lower_expr(
            e,
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?))),
        SqlExpr::IsDistinctFrom(l, r) => lower_distinct_from(l, r, false, ctx),
        SqlExpr::IsNotDistinctFrom(l, r) => lower_distinct_from(l, r, true, ctx),
        SqlExpr::Tuple(items) => Ok(Expr::Tuple(
            items
                .iter()
                .map(|i| lower_expr(i, str_ctx, ctx))
                .collect::<Result<Vec<_>, _>>()?,
        )),
        _ => lower_expr_complex(expr, str_ctx, ctx),
    }
}

fn lower_expr_complex(
    expr: &SqlExpr,
    str_ctx: StrLiteralTypeCtx,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match expr {
        SqlExpr::In {
            expr: lhs,
            target,
            negated,
            global: false,
        } => lower_in_expr(lhs, target, *negated, ctx),
        SqlExpr::Between {
            expr: target,
            negated,
            low,
            high,
        } => lower_between(target, low, high, *negated, ctx),
        SqlExpr::Like {
            negated,
            any: false,
            expr: lhs,
            pattern,
            escape_char,
        } => lower_like(lhs, pattern, escape_char.as_deref(), *negated, false, ctx),
        SqlExpr::ILike {
            negated,
            any: false,
            expr: lhs,
            pattern,
            escape_char,
        } => lower_like(lhs, pattern, escape_char.as_deref(), *negated, true, ctx),
        SqlExpr::AnyOp {
            left,
            compare_op,
            right,
            ..
        } => lower_any_all_op(left, compare_op, right, false, ctx),
        SqlExpr::AllOp {
            left,
            compare_op,
            right,
        } => lower_any_all_op(left, compare_op, right, true, ctx),
        SqlExpr::Cast {
            kind: CastKind::Cast | CastKind::DoubleColon,
            expr: inner,
            data_type,
            format: None,
            ..
        } => lower_cast(inner, data_type, ctx),
        SqlExpr::Case {
            operand,
            conditions,
            else_result,
            ..
        } => lower_case(operand.as_deref(), conditions, else_result.as_deref(), ctx),
        SqlExpr::Exists { subquery, negated } => Ok(Expr::Exists {
            subquery: Box::new(lower_subquery_to_select(subquery, ctx)?),
            negated: *negated,
        }),
        SqlExpr::Subquery(subquery) => Ok(Expr::ScalarSubquery(Box::new(
            lower_subquery_to_select(subquery, ctx)?,
        ))),
        _ => lower_expr_special(expr, str_ctx, ctx),
    }
}

fn lower_cast(
    inner: &SqlExpr,
    data_type: &ast::DataType,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let pg_type = lower_data_type(data_type)?;
    if let (SqlExpr::Array(arr), PgType::Array(elem)) = (unwrap_nested(inner), &pg_type) {
        if arr.elem.is_empty() {
            let bind_elem = if elem.uses_text_param_format() {
                PgType::Text
            } else {
                (**elem).clone()
            };
            let param = Expr::Param {
                value: pgdorm_ir::Value::Array(bind_elem.clone(), Vec::new()),
                pg_type: PgType::Array(Box::new(bind_elem)),
            };
            return Ok(Expr::Cast {
                expr: Box::new(param),
                pg_type,
            });
        }
    }
    Ok(Expr::Cast {
        expr: Box::new(lower_expr(inner, StrLiteralTypeCtx::Unconstrained, ctx)?),
        pg_type,
    })
}

fn lower_expr_special(
    expr: &SqlExpr,
    str_ctx: StrLiteralTypeCtx,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match expr {
        SqlExpr::Collate {
            expr: inner,
            collation,
        } => Ok(Expr::Collate {
            expr: Box::new(lower_expr(inner, StrLiteralTypeCtx::Unconstrained, ctx)?),
            collation: object_name_single(collation)?,
        }),
        SqlExpr::AtTimeZone {
            timestamp,
            time_zone,
        } => Ok(Expr::AtTimeZone {
            expr: Box::new(lower_expr(
                timestamp,
                StrLiteralTypeCtx::Unconstrained,
                ctx,
            )?),
            tz: Box::new(lower_expr(
                time_zone,
                StrLiteralTypeCtx::Unconstrained,
                ctx,
            )?),
        }),
        SqlExpr::Extract {
            field, expr: src, ..
        } => lower_extract(field, src, ctx),
        SqlExpr::Substring {
            expr: src,
            substring_from,
            substring_for,
            ..
        } => lower_substring(
            src,
            substring_from.as_deref(),
            substring_for.as_deref(),
            ctx,
        ),
        SqlExpr::Trim {
            trim_where,
            trim_what,
            expr: src,
            trim_characters,
        } => lower_trim(
            *trim_where,
            trim_what.as_deref(),
            src,
            trim_characters.as_deref(),
            ctx,
        ),
        SqlExpr::Position { expr: sub, r#in } => lower_position(sub, r#in, ctx),
        SqlExpr::Array(arr) => lower_array_literal(&arr.elem, str_ctx),
        SqlExpr::Function(func) => lower_function(func, ctx),
        _ => Err(ProbeSkipReason::UnsupportedSql("expr".into())),
    }
}

fn lower_array_literal(
    elems: &[SqlExpr],
    str_ctx: StrLiteralTypeCtx,
) -> Result<Expr, ProbeSkipReason> {
    let (elem_ty, vals) = try_lower_literal_array(elems, str_ctx)
        .ok_or_else(|| ProbeSkipReason::UnsupportedSql("array_expr".into()))?;
    if elem_ty.uses_text_param_format() && !matches!(elem_ty, PgType::Unknown) {
        let param = Expr::Param {
            value: pgdorm_ir::Value::Array(PgType::Text, vals),
            pg_type: PgType::Array(Box::new(PgType::Text)),
        };
        return Ok(Expr::Cast {
            expr: Box::new(param),
            pg_type: PgType::Array(Box::new(elem_ty)),
        });
    }
    Ok(Expr::Param {
        value: pgdorm_ir::Value::Array(elem_ty.clone(), vals),
        pg_type: PgType::Array(Box::new(elem_ty)),
    })
}

fn lower_compound_ident(
    idents: &[ast::Ident],
    ctx: &LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match idents {
        [single] => Ok(Expr::Column {
            table: None,
            name: pg_ident(single),
        }),
        [tbl, col] => {
            let tbl_name = pg_ident(tbl);
            if ctx.in_on_conflict_update && tbl_name == "excluded" {
                return Ok(Expr::Excluded(pg_ident(col)));
            }
            Ok(Expr::Column {
                table: Some(tbl_name),
                name: pg_ident(col),
            })
        }
        [_schema, tbl, col] => Ok(Expr::Column {
            table: Some(pg_ident(tbl)),
            name: pg_ident(col),
        }),
        _ => Err(ProbeSkipReason::UnsupportedSql(
            "compound_identifier".into(),
        )),
    }
}

fn lower_is_bool(
    inner: &SqlExpr,
    expected: bool,
    negated: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    Ok(Expr::IsBool {
        expr: Box::new(lower_expr(inner, StrLiteralTypeCtx::Unconstrained, ctx)?),
        expected,
        negated,
    })
}

fn lower_unary_op(
    op: UnaryOperator,
    inner: &SqlExpr,
    str_ctx: StrLiteralTypeCtx,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    match op {
        UnaryOperator::Not => Ok(Expr::Not(Box::new(lower_expr(
            inner,
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?))),
        UnaryOperator::Plus => {
            if let SqlExpr::Value(v) = unwrap_nested(inner) {
                if let SqlValue::Number(raw, _) = &v.value {
                    let (value, pg_type) = parse_numeric_literal(raw, false)?;
                    return Ok(Expr::Param { value, pg_type });
                }
            }
            lower_expr(inner, str_ctx, ctx)
        }
        UnaryOperator::Minus => {
            if let SqlExpr::Value(v) = unwrap_nested(inner) {
                if let SqlValue::Number(raw, _) = &v.value {
                    let (value, pg_type) = parse_numeric_literal(raw, true)?;
                    return Ok(Expr::Param { value, pg_type });
                }
            }
            Ok(Expr::UnaryMinus(Box::new(lower_expr(
                inner,
                StrLiteralTypeCtx::Unconstrained,
                ctx,
            )?)))
        }
        _ => Err(ProbeSkipReason::UnsupportedSql("unary_operator".into())),
    }
}

fn map_binary_op(op: &BinaryOperator) -> Result<BinOp, ProbeSkipReason> {
    Ok(match op {
        BinaryOperator::Eq => BinOp::Eq,
        BinaryOperator::NotEq => BinOp::Ne,
        BinaryOperator::Lt => BinOp::Lt,
        BinaryOperator::LtEq => BinOp::Le,
        BinaryOperator::Gt => BinOp::Gt,
        BinaryOperator::GtEq => BinOp::Ge,
        BinaryOperator::And => BinOp::And,
        BinaryOperator::Or => BinOp::Or,
        BinaryOperator::Plus => BinOp::Add,
        BinaryOperator::Minus => BinOp::Sub,
        BinaryOperator::Multiply => BinOp::Mul,
        BinaryOperator::Divide => BinOp::Div,
        BinaryOperator::Modulo => BinOp::Mod,
        BinaryOperator::StringConcat => BinOp::Concat,
        BinaryOperator::PGOverlap => BinOp::Overlaps,
        BinaryOperator::AtArrow => BinOp::Contains,
        BinaryOperator::ArrowAt => BinOp::ContainedBy,
        BinaryOperator::PGBitwiseShiftLeft => BinOp::InetContainedBy,
        BinaryOperator::PGBitwiseShiftRight => BinOp::InetContains,
        BinaryOperator::PGRegexMatch => BinOp::Regex,
        BinaryOperator::PGRegexIMatch => BinOp::IRegex,
        BinaryOperator::PGRegexNotMatch => BinOp::NotRegex,
        BinaryOperator::PGRegexNotIMatch => BinOp::NotIRegex,
        BinaryOperator::PGLikeMatch => BinOp::Like,
        BinaryOperator::PGILikeMatch => BinOp::ILike,
        BinaryOperator::PGNotLikeMatch => BinOp::NotLike,
        BinaryOperator::PGNotILikeMatch => BinOp::NotILike,
        BinaryOperator::Arrow => BinOp::JsonGet,
        BinaryOperator::LongArrow => BinOp::JsonText,
        BinaryOperator::HashArrow => BinOp::JsonPath,
        BinaryOperator::HashLongArrow => BinOp::JsonPathText,
        BinaryOperator::Question => BinOp::JsonHasKey,
        BinaryOperator::QuestionPipe => BinOp::JsonHasAny,
        BinaryOperator::QuestionAnd => BinOp::JsonHasAll,
        BinaryOperator::HashMinus => BinOp::JsonMinusPath,
        BinaryOperator::AtQuestion => BinOp::JsonPathExists,
        BinaryOperator::AtAt => BinOp::TsMatch,
        BinaryOperator::Custom(s) if s == "<<=" => BinOp::InetContainedByOrEq,
        BinaryOperator::Custom(s) if s == ">>=" => BinOp::InetContainsOrEq,
        _ => return Err(ProbeSkipReason::UnsupportedSql("binary_operator".into())),
    })
}

fn constrains_string_literal(op: BinOp) -> bool {
    matches!(
        op,
        BinOp::Eq
            | BinOp::Ne
            | BinOp::IsDistinctFrom
            | BinOp::IsNotDistinctFrom
            | BinOp::Lt
            | BinOp::Le
            | BinOp::Gt
            | BinOp::Ge
            | BinOp::Like
            | BinOp::NotLike
            | BinOp::ILike
            | BinOp::NotILike
            | BinOp::Regex
            | BinOp::IRegex
            | BinOp::NotRegex
            | BinOp::NotIRegex
            | BinOp::Overlaps
            | BinOp::Contains
            | BinOp::ContainedBy
            | BinOp::InetContainedBy
            | BinOp::InetContainedByOrEq
            | BinOp::InetContains
            | BinOp::InetContainsOrEq
            | BinOp::TsMatch
    )
}

fn lower_binary_op(
    left: &SqlExpr,
    op: &BinaryOperator,
    right: &SqlExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let bin_op = map_binary_op(op)?;
    let (l_ctx, r_ctx) = if constrains_string_literal(bin_op) {
        let l = if is_untyped_literal_expr(right) {
            StrLiteralTypeCtx::Unconstrained
        } else {
            StrLiteralTypeCtx::Constrained
        };
        let r = if is_untyped_literal_expr(left) {
            StrLiteralTypeCtx::Unconstrained
        } else {
            StrLiteralTypeCtx::Constrained
        };
        (l, r)
    } else {
        (
            StrLiteralTypeCtx::Unconstrained,
            StrLiteralTypeCtx::Unconstrained,
        )
    };
    Ok(Expr::Binary {
        left: Box::new(lower_expr(left, l_ctx, ctx)?),
        op: bin_op,
        right: Box::new(lower_expr(right, r_ctx, ctx)?),
    })
}

fn lower_distinct_from(
    left: &SqlExpr,
    right: &SqlExpr,
    negated: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let l_ctx = if is_untyped_literal_expr(right) {
        StrLiteralTypeCtx::Unconstrained
    } else {
        StrLiteralTypeCtx::Constrained
    };
    let r_ctx = if is_untyped_literal_expr(left) {
        StrLiteralTypeCtx::Unconstrained
    } else {
        StrLiteralTypeCtx::Constrained
    };
    Ok(Expr::Binary {
        left: Box::new(lower_expr(left, l_ctx, ctx)?),
        op: if negated {
            BinOp::IsNotDistinctFrom
        } else {
            BinOp::IsDistinctFrom
        },
        right: Box::new(lower_expr(right, r_ctx, ctx)?),
    })
}

fn lower_in_expr(
    lhs: &SqlExpr,
    target: &InTarget,
    negated: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let lhs_is_untyped = is_untyped_literal_expr(lhs);
    let lowered_lhs = Box::new(lower_expr(lhs, StrLiteralTypeCtx::Unconstrained, ctx)?);
    match target {
        InTarget::List(items) => {
            if let Some((elem_type, values)) = try_lower_literal_in_list(items, lhs_is_untyped) {
                return Ok(if negated {
                    Expr::NeAll {
                        expr: lowered_lhs,
                        elem_type,
                        values,
                    }
                } else {
                    Expr::EqAny {
                        expr: lowered_lhs,
                        elem_type,
                        values,
                    }
                });
            }
            let item_ctx = if lhs_is_untyped {
                StrLiteralTypeCtx::Unconstrained
            } else {
                StrLiteralTypeCtx::Constrained
            };
            let list = items
                .iter()
                .map(|i| lower_expr(i, item_ctx, ctx))
                .collect::<Result<Vec<_>, _>>()?;
            Ok(Expr::InList {
                expr: lowered_lhs,
                list,
                negated,
            })
        }
        InTarget::Subquery(sub) => Ok(Expr::InSubquery {
            expr: lowered_lhs,
            subquery: Box::new(lower_subquery_to_select(sub, ctx)?),
            negated,
        }),
        _ => Err(ProbeSkipReason::UnsupportedSql("in_target".into())),
    }
}

fn lower_between(
    target: &SqlExpr,
    low: &SqlExpr,
    high: &SqlExpr,
    negated: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let bound_ctx = if is_untyped_literal_expr(target) {
        StrLiteralTypeCtx::Unconstrained
    } else {
        StrLiteralTypeCtx::Constrained
    };
    Ok(Expr::Between {
        expr: Box::new(lower_expr(target, StrLiteralTypeCtx::Unconstrained, ctx)?),
        low: Box::new(lower_expr(low, bound_ctx, ctx)?),
        high: Box::new(lower_expr(high, bound_ctx, ctx)?),
        negated,
    })
}

fn lower_like(
    lhs: &SqlExpr,
    pattern: &SqlExpr,
    escape: Option<&SqlExpr>,
    negated: bool,
    case_insensitive: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let pat_ctx = if is_untyped_literal_expr(lhs) {
        StrLiteralTypeCtx::Unconstrained
    } else {
        StrLiteralTypeCtx::Constrained
    };
    let lowered_lhs = Box::new(lower_expr(lhs, StrLiteralTypeCtx::Unconstrained, ctx)?);
    let lowered_pat = Box::new(lower_expr(pattern, pat_ctx, ctx)?);
    if let Some(esc) = escape {
        let lowered_esc = Box::new(lower_expr(esc, StrLiteralTypeCtx::Constrained, ctx)?);
        return Ok(Expr::LikeEscape {
            expr: lowered_lhs,
            pattern: lowered_pat,
            escape: lowered_esc,
            negated,
            case_insensitive,
        });
    }
    let op = match (case_insensitive, negated) {
        (false, false) => BinOp::Like,
        (false, true) => BinOp::NotLike,
        (true, false) => BinOp::ILike,
        (true, true) => BinOp::NotILike,
    };
    Ok(Expr::Binary {
        left: lowered_lhs,
        op,
        right: lowered_pat,
    })
}

fn lower_any_all_op(
    left: &SqlExpr,
    compare_op: &BinaryOperator,
    right: &SqlExpr,
    is_all: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let lhs_is_untyped = is_untyped_literal_expr(left);
    let lowered_lhs = Box::new(lower_expr(left, StrLiteralTypeCtx::Unconstrained, ctx)?);
    let inner_right = unwrap_nested(right);
    match (is_all, compare_op, inner_right) {
        (false, BinaryOperator::Eq, SqlExpr::Value(v)) => {
            let SqlValue::Placeholder(raw) = &v.value else {
                return Err(ProbeSkipReason::UnsupportedSql("any_op".into()));
            };
            let slot = parse_placeholder_slot(raw)
                .ok_or_else(|| ProbeSkipReason::UnsupportedSql("non_pg_placeholder".into()))?;
            let elem_type = match client_slot_pg_type(slot, ctx.client_param_oids) {
                PgType::Array(inner) if !inner.uses_text_param_format() => *inner,
                _ => PgType::Unknown,
            };
            Ok(Expr::EqAnySlot {
                expr: lowered_lhs,
                name: format!("${slot}"),
                elem_type,
            })
        }
        (false, BinaryOperator::Eq, SqlExpr::Array(arr)) => {
            let (elem_type, values) = try_lower_literal_in_list(&arr.elem, lhs_is_untyped)
                .ok_or_else(|| ProbeSkipReason::UnsupportedSql("any_array_expr".into()))?;
            Ok(Expr::EqAny {
                expr: lowered_lhs,
                elem_type,
                values,
            })
        }
        (true, BinaryOperator::NotEq, SqlExpr::Array(arr)) => {
            let (elem_type, values) = try_lower_literal_in_list(&arr.elem, lhs_is_untyped)
                .ok_or_else(|| ProbeSkipReason::UnsupportedSql("all_array_expr".into()))?;
            Ok(Expr::NeAll {
                expr: lowered_lhs,
                elem_type,
                values,
            })
        }
        (
            false,
            BinaryOperator::Eq,
            SqlExpr::Cast {
                kind: CastKind::Cast | CastKind::DoubleColon,
                expr: cast_inner,
                data_type,
                format: None,
                ..
            },
        ) => lower_cast_array_any_all(lowered_lhs, cast_inner, data_type, false),
        (
            true,
            BinaryOperator::NotEq,
            SqlExpr::Cast {
                kind: CastKind::Cast | CastKind::DoubleColon,
                expr: cast_inner,
                data_type,
                format: None,
                ..
            },
        ) => lower_cast_array_any_all(lowered_lhs, cast_inner, data_type, true),
        (false, BinaryOperator::Eq, SqlExpr::Subquery(sub)) => Ok(Expr::InSubquery {
            expr: lowered_lhs,
            subquery: Box::new(lower_subquery_to_select(sub, ctx)?),
            negated: false,
        }),
        (true, BinaryOperator::NotEq, SqlExpr::Subquery(sub)) => Ok(Expr::InSubquery {
            expr: lowered_lhs,
            subquery: Box::new(lower_subquery_to_select(sub, ctx)?),
            negated: true,
        }),
        (true, BinaryOperator::NotEq, SqlExpr::Value(_)) => {
            Err(ProbeSkipReason::UnsupportedSql("ne_all_slot".into()))
        }
        (false, _, _) => Err(ProbeSkipReason::UnsupportedSql("any_op".into())),
        (true, _, _) => Err(ProbeSkipReason::UnsupportedSql("all_op".into())),
    }
}

fn lower_cast_array_any_all(
    lowered_lhs: Box<Expr>,
    cast_inner: &SqlExpr,
    data_type: &ast::DataType,
    is_all: bool,
) -> Result<Expr, ProbeSkipReason> {
    let err_tag = if is_all {
        "all_array_expr"
    } else {
        "any_array_expr"
    };
    let SqlExpr::Array(arr) = unwrap_nested(cast_inner) else {
        return Err(ProbeSkipReason::UnsupportedSql(
            if is_all { "all_op" } else { "any_op" }.into(),
        ));
    };
    let PgType::Array(target_elem) = lower_data_type(data_type)? else {
        return Err(ProbeSkipReason::UnsupportedSql(err_tag.into()));
    };
    let values = try_lower_typed_literal_array(&arr.elem, &target_elem)
        .filter(|vs| !vs.iter().any(|v| matches!(v, pgdorm_ir::Value::Null)))
        .ok_or_else(|| ProbeSkipReason::UnsupportedSql(err_tag.into()))?;
    Ok(if is_all {
        Expr::NeAll {
            expr: lowered_lhs,
            elem_type: *target_elem,
            values,
        }
    } else {
        Expr::EqAny {
            expr: lowered_lhs,
            elem_type: *target_elem,
            values,
        }
    })
}

fn lower_case(
    operand: Option<&SqlExpr>,
    conditions: &[ast::CaseWhen],
    else_result: Option<&SqlExpr>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let has_typed_result = conditions
        .iter()
        .any(|cw| !is_untyped_literal_expr(&cw.result))
        || else_result.is_some_and(|el| !is_untyped_literal_expr(el));
    let res_ctx = if has_typed_result {
        StrLiteralTypeCtx::Constrained
    } else {
        StrLiteralTypeCtx::Unconstrained
    };
    let mut whens = Vec::with_capacity(conditions.len());
    if let Some(op_expr) = operand {
        let op_is_untyped = is_untyped_literal_expr(op_expr);
        let lowered_op = lower_expr(op_expr, StrLiteralTypeCtx::Unconstrained, ctx)?;
        let val_ctx = if op_is_untyped {
            StrLiteralTypeCtx::Unconstrained
        } else {
            StrLiteralTypeCtx::Constrained
        };
        for cw in conditions {
            let cmp = Expr::Binary {
                left: Box::new(lowered_op.clone()),
                op: BinOp::Eq,
                right: Box::new(lower_expr(&cw.condition, val_ctx, ctx)?),
            };
            let res = lower_expr(&cw.result, res_ctx, ctx)?;
            whens.push((cmp, res));
        }
    } else {
        for cw in conditions {
            let cond = lower_expr(&cw.condition, StrLiteralTypeCtx::Unconstrained, ctx)?;
            let res = lower_expr(&cw.result, res_ctx, ctx)?;
            whens.push((cond, res));
        }
    }
    let else_expr = else_result
        .map(|el| lower_expr(el, res_ctx, ctx).map(Box::new))
        .transpose()?;
    Ok(Expr::Case { whens, else_expr })
}

fn lower_extract(
    field: &ast::DateTimeField,
    src: &SqlExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let parsed: ExtractField = field
        .to_string()
        .parse()
        .map_err(|_| ProbeSkipReason::UnsupportedSql("extract_field".into()))?;
    Ok(Expr::Extract {
        field: parsed,
        source: Box::new(lower_expr(src, StrLiteralTypeCtx::Unconstrained, ctx)?),
    })
}

fn lower_substring(
    src: &SqlExpr,
    from: Option<&SqlExpr>,
    len: Option<&SqlExpr>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let s = lower_expr(src, StrLiteralTypeCtx::Unconstrained, ctx)?;
    let (name, args) = match (from, len) {
        (Some(f), Some(l)) => {
            let is_pattern = matches!(
                unwrap_nested(f),
                SqlExpr::Value(v) if extract_sql_string(&v.value).is_some()
            );
            (
                if is_pattern { "substring" } else { "substr" },
                vec![
                    s,
                    lower_expr(f, StrLiteralTypeCtx::Unconstrained, ctx)?,
                    lower_expr(l, StrLiteralTypeCtx::Unconstrained, ctx)?,
                ],
            )
        }
        (Some(f), None) => (
            "substring",
            vec![s, lower_expr(f, StrLiteralTypeCtx::Unconstrained, ctx)?],
        ),
        (None, Some(l)) => (
            "substr",
            vec![
                s,
                Expr::Param {
                    value: pgdorm_ir::Value::Int4(1),
                    pg_type: PgType::Int4,
                },
                lower_expr(l, StrLiteralTypeCtx::Unconstrained, ctx)?,
            ],
        ),
        (None, None) => return Err(ProbeSkipReason::UnsupportedSql("substring_args".into())),
    };
    let func_name =
        FuncName::parse(name).map_err(|_| ProbeSkipReason::UnsupportedSql("func_name".into()))?;
    Ok(Expr::Func(Box::new(FuncExpr {
        name: func_name,
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    })))
}

fn lower_trim(
    trim_where: Option<TrimWhereField>,
    trim_what: Option<&SqlExpr>,
    src: &SqlExpr,
    trim_characters: Option<&[SqlExpr]>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let name = match trim_where {
        None | Some(TrimWhereField::Both) => "btrim",
        Some(TrimWhereField::Leading) => "ltrim",
        Some(TrimWhereField::Trailing) => "rtrim",
    };
    let mut args = vec![lower_expr(src, StrLiteralTypeCtx::Unconstrained, ctx)?];
    if let Some(what) = trim_what {
        args.push(lower_expr(what, StrLiteralTypeCtx::Unconstrained, ctx)?);
    } else if let Some(chars) = trim_characters {
        if chars.len() != 1 {
            return Err(ProbeSkipReason::UnsupportedSql("trim_characters".into()));
        }
        args.push(lower_expr(
            &chars[0],
            StrLiteralTypeCtx::Unconstrained,
            ctx,
        )?);
    }
    let func_name =
        FuncName::parse(name).map_err(|_| ProbeSkipReason::UnsupportedSql("func_name".into()))?;
    Ok(Expr::Func(Box::new(FuncExpr {
        name: func_name,
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    })))
}

fn lower_position(
    sub: &SqlExpr,
    haystack: &SqlExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let func_name = FuncName::parse("strpos")
        .map_err(|_| ProbeSkipReason::UnsupportedSql("func_name".into()))?;
    Ok(Expr::Func(Box::new(FuncExpr {
        name: func_name,
        args: vec![
            lower_expr(haystack, StrLiteralTypeCtx::Unconstrained, ctx)?,
            lower_expr(sub, StrLiteralTypeCtx::Unconstrained, ctx)?,
        ],
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    })))
}

fn lower_func_arg(
    arg: &FunctionArg,
    str_ctx: StrLiteralTypeCtx,
    ctx: &mut LowerCtx<'_>,
) -> Result<Expr, ProbeSkipReason> {
    let FunctionArg::Unnamed(expr) = arg else {
        return Err(ProbeSkipReason::UnsupportedSql("named_func_arg".into()));
    };
    match expr {
        FunctionArgExpr::Expr(e) => lower_expr(e, str_ctx, ctx),
        FunctionArgExpr::Wildcard => Ok(Expr::Star),
        FunctionArgExpr::QualifiedWildcard(obj) => {
            Ok(Expr::QualifiedStar(object_name_single(obj)?))
        }
        FunctionArgExpr::WildcardWithOptions(_) => {
            Err(ProbeSkipReason::UnsupportedSql("wildcard_options".into()))
        }
    }
}

fn lower_window_frame_bound(bound: &WindowFrameBound) -> Result<FrameBound, ProbeSkipReason> {
    match bound {
        WindowFrameBound::CurrentRow => Ok(FrameBound::CurrentRow),
        WindowFrameBound::Preceding(None) => Ok(FrameBound::UnboundedPreceding),
        WindowFrameBound::Following(None) => Ok(FrameBound::UnboundedFollowing),
        WindowFrameBound::Preceding(Some(e)) => Ok(FrameBound::Preceding(extract_nonneg_u64(e)?)),
        WindowFrameBound::Following(Some(e)) => Ok(FrameBound::Following(extract_nonneg_u64(e)?)),
    }
}

fn extract_nonneg_u64(expr: &SqlExpr) -> Result<u64, ProbeSkipReason> {
    let SqlExpr::Value(v) = unwrap_nested(expr) else {
        return Err(ProbeSkipReason::UnsupportedSql("window_frame_bound".into()));
    };
    let SqlValue::Number(raw, _) = &v.value else {
        return Err(ProbeSkipReason::UnsupportedSql("window_frame_bound".into()));
    };
    raw.parse::<u64>()
        .map_err(|_| ProbeSkipReason::UnsupportedSql("window_frame_bound".into()))
}

fn lower_window_spec(
    over: &WindowType,
    ctx: &mut LowerCtx<'_>,
) -> Result<WindowSpec, ProbeSkipReason> {
    let WindowType::WindowSpec(ws) = over else {
        return Err(ProbeSkipReason::UnsupportedSql("named_window".into()));
    };
    if ws.window_name.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("named_window".into()));
    }
    let partition_by = ws
        .partition_by
        .iter()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .collect::<Result<Vec<_>, _>>()?;
    let order_by = ws
        .order_by
        .iter()
        .map(|ob| lower_order_by_expr(ob, ctx))
        .collect::<Result<Vec<OrderBy>, _>>()?;
    let frame = ws
        .window_frame
        .as_ref()
        .map(|wf| {
            let units = match wf.units {
                WindowFrameUnits::Rows => FrameUnits::Rows,
                WindowFrameUnits::Range => FrameUnits::Range,
                WindowFrameUnits::Groups => FrameUnits::Groups,
            };
            let start = lower_window_frame_bound(&wf.start_bound)?;
            let end = wf
                .end_bound
                .as_ref()
                .map(lower_window_frame_bound)
                .transpose()?;
            Ok(WindowFrame { units, start, end })
        })
        .transpose()?;
    Ok(WindowSpec {
        partition_by,
        order_by,
        frame,
    })
}

fn lower_function(func: &ast::Function, ctx: &mut LowerCtx<'_>) -> Result<Expr, ProbeSkipReason> {
    if !matches!(func.parameters, FunctionArguments::None) {
        return Err(ProbeSkipReason::UnsupportedSql("parametric_func".into()));
    }
    if func.null_treatment.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("null_treatment".into()));
    }
    let (schema, leaf) = object_name_to_pair(&func.name)?;
    let full_name = match schema {
        Some(s) => format!("{s}.{leaf}"),
        None => leaf.clone(),
    };
    let func_name = FuncName::parse(&full_name)
        .map_err(|_| ProbeSkipReason::UnsupportedSql("func_name".into()))?;
    let (args, distinct, order_by) = lower_func_arguments(&leaf, &func.args, ctx)?;
    let within_group = func
        .within_group
        .iter()
        .map(|ob| lower_order_by_expr(ob, ctx))
        .collect::<Result<Vec<_>, _>>()?;
    let filter = func
        .filter
        .as_deref()
        .map(|f| lower_expr(f, StrLiteralTypeCtx::Unconstrained, ctx).map(Box::new))
        .transpose()?;
    let over = func
        .over
        .as_ref()
        .map(|ov| lower_window_spec(ov, ctx))
        .transpose()?;
    Ok(Expr::Func(Box::new(FuncExpr {
        name: func_name,
        args,
        distinct,
        order_by,
        within_group,
        filter,
        over,
    })))
}

fn lower_func_arguments(
    leaf_name: &str,
    args: &FunctionArguments,
    ctx: &mut LowerCtx<'_>,
) -> Result<(Vec<Expr>, bool, Vec<OrderBy>), ProbeSkipReason> {
    match args {
        FunctionArguments::None => Ok((Vec::new(), false, Vec::new())),
        FunctionArguments::Subquery(_) => {
            Err(ProbeSkipReason::UnsupportedSql("func_subquery_arg".into()))
        }
        FunctionArguments::List(list) => {
            let distinct = matches!(list.duplicate_treatment, Some(DuplicateTreatment::Distinct));
            let is_coalesce_or_nullif = matches!(leaf_name, "coalesce" | "nullif");
            let has_typed_arg = is_coalesce_or_nullif
                && list.args.iter().any(|a| {
                    matches!(a, FunctionArg::Unnamed(FunctionArgExpr::Expr(e)) if !is_untyped_literal_expr(e))
                });
            let arg_str_ctx = if has_typed_arg {
                StrLiteralTypeCtx::Constrained
            } else {
                StrLiteralTypeCtx::Unconstrained
            };
            let lowered_args = list
                .args
                .iter()
                .map(|a| lower_func_arg(a, arg_str_ctx, ctx))
                .collect::<Result<Vec<_>, _>>()?;
            let mut order_by = Vec::new();
            for clause in &list.clauses {
                match clause {
                    FunctionArgumentClause::OrderBy(obs) => {
                        for ob in obs {
                            order_by.push(lower_order_by_expr(ob, ctx)?);
                        }
                    }
                    _ => {
                        return Err(ProbeSkipReason::UnsupportedSql("func_arg_clause".into()));
                    }
                }
            }
            Ok((lowered_args, distinct, order_by))
        }
    }
}
