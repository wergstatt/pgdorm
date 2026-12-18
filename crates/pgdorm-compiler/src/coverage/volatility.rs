//! Side-effect and volatility safety gate for structural SQL coverage probes.

use std::collections::HashSet;

use crate::ast::{
    DeleteStmt, Expr, FromSource, GroupByItem, InsertFromSelectStmt, InsertManyStmt, InsertStmt,
    InsertValue, JoinClause, JoinCondition, MergeAction, MergeReturningItem, MergeSource,
    MergeStmt, MergeValue, OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLockWait,
    SelectItem, SelectStmt, UpdateStmt, UpdateValue,
};
use crate::compose::{QueryAst, SetOpStmt, WithStmt};
use crate::coverage::builtins::{lookup_builtin, BuiltinKind};
use crate::coverage::types::{ProbeSkipReason, SchemaNullability};

fn check_func_safety(raw_name: &str, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let Some(meta) = lookup_builtin(raw_name) {
        if meta.kind == BuiltinKind::SetReturning {
            return Err(ProbeSkipReason::SetReturningExpr(raw_name.to_owned()));
        }
        return Ok(());
    }
    if let Some(kind) = schema.lookup_safe_function(raw_name) {
        if kind == BuiltinKind::SetReturning {
            return Err(ProbeSkipReason::SetReturningExpr(raw_name.to_owned()));
        }
        return Ok(());
    }
    Err(ProbeSkipReason::VolatileFunction(raw_name.to_owned()))
}

/// Verify that `ast` can be safely shadow-probed without side effects or non-deterministic divergence.
pub fn check_probe_safety(ast: &QueryAst) -> Result<(), ProbeSkipReason> {
    check_probe_safety_with_schema(ast, &SchemaNullability::default())
}

/// Verify probe safety using built-in metadata plus dynamically discovered `schema.safe_functions`.
pub fn check_probe_safety_with_schema(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    match ast {
        QueryAst::Select(s) => check_select(s, schema),
        QueryAst::SetOp(s) => check_set_op(s, schema),
        QueryAst::With(s) => check_with(s, schema),
        QueryAst::Insert(s) => check_insert(s, schema),
        QueryAst::InsertMany(s) => check_insert_many(s, schema),
        QueryAst::InsertFromSelect(s) => check_insert_from_select(s, schema),
        QueryAst::Update(s) => check_update(s, schema),
        QueryAst::Delete(s) => check_delete(s, schema),
        QueryAst::Merge(s) => check_merge(s, schema),
    }
}

fn is_dml_ast(ast: &QueryAst) -> bool {
    matches!(
        ast,
        QueryAst::Insert(_)
            | QueryAst::InsertMany(_)
            | QueryAst::InsertFromSelect(_)
            | QueryAst::Update(_)
            | QueryAst::Delete(_)
            | QueryAst::Merge(_)
    )
}

fn check_with(stmt: &WithStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for cte in &stmt.ctes {
        if is_dml_ast(&cte.base) {
            return Err(ProbeSkipReason::WritableCte);
        }
        check_probe_safety_with_schema(&cte.base, schema)?;
        if let Some((_, step)) = &cte.recursive_step {
            if is_dml_ast(step) {
                return Err(ProbeSkipReason::WritableCte);
            }
            check_probe_safety_with_schema(step, schema)?;
        }
    }
    check_probe_safety_with_schema(&stmt.main, schema)
}

fn check_set_op(stmt: &SetOpStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    check_probe_safety_with_schema(&stmt.left, schema)?;
    check_probe_safety_with_schema(&stmt.right, schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_select(stmt: &SelectStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if stmt
        .for_lock
        .as_ref()
        .is_some_and(|l| l.wait == RowLockWait::SkipLocked)
    {
        return Err(ProbeSkipReason::SkipLocked);
    }
    if let Some(FromSource::Function { func, .. }) = &stmt.from_source {
        if lookup_builtin(func.name.as_str()).is_none()
            && schema.lookup_safe_function(func.name.as_str()).is_none()
        {
            return Err(ProbeSkipReason::VolatileFunction(
                func.name.as_str().to_owned(),
            ));
        }
        check_exprs(&func.args, schema)?;
        check_order_bys(&func.order_by, schema)?;
        check_order_bys(&func.within_group, schema)?;
        check_opt_expr(func.filter.as_deref(), schema)?;
        if let Some(win) = &func.over {
            check_exprs(&win.partition_by, schema)?;
            check_order_bys(&win.order_by, schema)?;
        }
    }
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Expr { expr, .. } => check_expr(expr, schema)?,
            SelectItem::Distinct(exprs) => check_exprs(exprs, schema)?,
        }
    }
    for join in &stmt.joins {
        check_join(join, schema)?;
    }
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    for gb in &stmt.group_by {
        match gb {
            GroupByItem::Expr(e) => check_expr(e, schema)?,
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => check_exprs(es, schema)?,
            GroupByItem::GroupingSets(sets) => {
                for set in sets {
                    check_exprs(set, schema)?;
                }
            }
        }
    }
    check_opt_expr(stmt.having.as_ref(), schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_join(join: &JoinClause, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let JoinCondition::OnExpr(e) = &join.condition {
        check_expr(e, schema)?;
    }
    check_opt_expr(join.extra_filter.as_ref(), schema)?;
    if let Some(sub) = &join.lateral_subquery {
        check_probe_safety_with_schema(sub, schema)?;
    }
    Ok(())
}

fn check_insert(stmt: &InsertStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for val in &stmt.values {
        match val {
            InsertValue::Currval { .. } => {
                return Err(ProbeSkipReason::VolatileFunction("currval".to_owned()));
            }
            InsertValue::Expr(e) => check_expr(e, schema)?,
            InsertValue::Param(_, _) | InsertValue::ParamSlot(_, _) => {}
        }
    }
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_insert_many(
    stmt: &InsertManyStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_insert_many_defaults(stmt, schema)?;
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_insert_many_defaults(
    stmt: &InsertManyStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    let mut omitted_server_cols: HashSet<&str> = HashSet::new();
    for (col_idx, def_opt) in stmt.column_defaults.iter().enumerate() {
        let Some((provided, def_sql)) = def_opt else {
            continue;
        };
        if let Some(sql) = def_sql {
            for callee in extract_sql_default_callees(sql) {
                check_func_safety(&callee, schema)?;
            }
        } else if provided.iter().any(|&p| !p) {
            if let Some(col_name) = stmt.columns.get(col_idx) {
                omitted_server_cols.insert(col_name.as_str());
            }
        }
    }
    if !omitted_server_cols.is_empty() {
        check_omitted_server_default_refs(stmt, &omitted_server_cols)?;
    }
    Ok(())
}

fn check_omitted_server_default_refs(
    stmt: &InsertManyStmt,
    omitted_cols: &HashSet<&str>,
) -> Result<(), ProbeSkipReason> {
    if let Some(oc) = &stmt.on_conflict {
        for tc in &oc.target_columns {
            if omitted_cols.contains(tc.as_str()) {
                return Err(ProbeSkipReason::UnsupportedSql(format!(
                    "insert_many_server_default:{tc}"
                )));
            }
        }
        if let OnConflictAction::DoUpdate { sets, where_clause } = &oc.action {
            for (_, val) in sets {
                if let UpdateValue::Expr(e) = val {
                    if let Some(col) = expr_refs_excluded_col(e, omitted_cols) {
                        return Err(ProbeSkipReason::UnsupportedSql(format!(
                            "insert_many_server_default:{col}"
                        )));
                    }
                }
            }
            if let Some(wc) = where_clause.as_deref() {
                if let Some(col) = expr_refs_excluded_col(wc, omitted_cols) {
                    return Err(ProbeSkipReason::UnsupportedSql(format!(
                        "insert_many_server_default:{col}"
                    )));
                }
            }
        }
    }
    for item in &stmt.returning {
        if let ReturningItem::Expr { expr, .. } = item {
            if let Some(col) = expr_refs_target_col(expr, &stmt.table, omitted_cols) {
                return Err(ProbeSkipReason::UnsupportedSql(format!(
                    "insert_many_server_default:{col}"
                )));
            }
        }
    }
    Ok(())
}

fn expr_refs_excluded_col<'a>(expr: &'a Expr, cols: &HashSet<&str>) -> Option<&'a str> {
    expr_find_col(expr, &|e| match e {
        Expr::Excluded(name) if cols.contains(name.as_str()) => Some(name.as_str()),
        _ => None,
    })
}

fn expr_refs_target_col<'a>(
    expr: &'a Expr,
    target_table: &str,
    cols: &HashSet<&str>,
) -> Option<&'a str> {
    expr_find_col(expr, &|e| match e {
        Expr::Column { table, name }
            if table.as_deref().is_none_or(|t| t == target_table)
                && cols.contains(name.as_str()) =>
        {
            Some(name.as_str())
        }
        _ => None,
    })
}

fn expr_find_col<'a>(
    expr: &'a Expr,
    pred: &impl Fn(&'a Expr) -> Option<&'a str>,
) -> Option<&'a str> {
    if let Some(hit) = pred(expr) {
        return Some(hit);
    }
    match expr {
        Expr::Binary { left, right, .. }
        | Expr::AtTimeZone {
            expr: left,
            tz: right,
        } => expr_find_col(left, pred).or_else(|| expr_find_col(right, pred)),
        Expr::Between {
            expr, low, high, ..
        }
        | Expr::LikeEscape {
            expr,
            pattern: low,
            escape: high,
            ..
        } => expr_find_col(expr, pred)
            .or_else(|| expr_find_col(low, pred))
            .or_else(|| expr_find_col(high, pred)),
        Expr::Case { whens, else_expr } => whens
            .iter()
            .find_map(|(c, r)| expr_find_col(c, pred).or_else(|| expr_find_col(r, pred)))
            .or_else(|| else_expr.as_deref().and_then(|e| expr_find_col(e, pred))),
        Expr::Func(f) => f
            .args
            .iter()
            .find_map(|a| expr_find_col(a, pred))
            .or_else(|| f.filter.as_deref().and_then(|e| expr_find_col(e, pred))),
        Expr::InList { expr, list, .. } => {
            expr_find_col(expr, pred).or_else(|| list.iter().find_map(|e| expr_find_col(e, pred)))
        }
        Expr::EqAny { expr, .. }
        | Expr::EqAnySlot { expr, .. }
        | Expr::NeAll { expr, .. }
        | Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. }
        | Expr::InSubquery { expr, .. }
        | Expr::Annotated { expr, .. } => expr_find_col(expr, pred),
        Expr::Tuple(items) => items.iter().find_map(|e| expr_find_col(e, pred)),
        _ => None,
    }
}

fn strip_sql_literals_and_comments(sql: &str) -> String {
    let bytes = sql.as_bytes();
    let mut out = String::with_capacity(sql.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'\'' {
            out.push(' ');
            i += 1;
            while i < bytes.len() {
                if bytes[i] == b'\'' {
                    i += 1;
                    if i < bytes.len() && bytes[i] == b'\'' {
                        i += 1;
                        continue;
                    }
                    break;
                }
                i += 1;
            }
            continue;
        }
        if bytes[i] == b'-' && bytes.get(i + 1) == Some(&b'-') {
            out.push(' ');
            i += 2;
            while i < bytes.len() && bytes[i] != b'\n' {
                i += 1;
            }
            continue;
        }
        if bytes[i] == b'/' && bytes.get(i + 1) == Some(&b'*') {
            out.push(' ');
            i += 2;
            while i + 1 < bytes.len() && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                i += 1;
            }
            i = (i + 2).min(bytes.len());
            continue;
        }
        let ch = sql[i..].chars().next().unwrap_or(' ');
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn is_sql_default_keyword(upper: &str) -> bool {
    matches!(
        upper,
        "CAST"
            | "ARRAY"
            | "CASE"
            | "COALESCE"
            | "NULLIF"
            | "EXTRACT"
            | "ROW"
            | "VALUES"
            | "EXISTS"
            | "IN"
            | "NOT"
            | "AND"
            | "OR"
            | "WHEN"
            | "THEN"
            | "ELSE"
            | "ANY"
            | "ALL"
            | "SOME"
            | "INTERVAL"
            | "TIME"
            | "TIMESTAMP"
            | "CHARACTER"
            | "VARYING"
            | "DOUBLE"
            | "PRECISION"
            | "BIT"
            | "TRIM"
            | "SUBSTRING"
            | "POSITION"
            | "OVERLAY"
            | "TREAT"
    )
}

pub(crate) fn extract_sql_default_callees(sql: &str) -> Vec<String> {
    let cleaned = strip_sql_literals_and_comments(sql);
    let bytes = cleaned.as_bytes();
    let mut callees = Vec::new();
    let mut prev_was_type_intro = false;
    let mut i = 0;
    while i < bytes.len() {
        let b = bytes[i];
        if b.is_ascii_whitespace() {
            i += 1;
            continue;
        }
        if b == b':' && bytes.get(i + 1) == Some(&b':') {
            prev_was_type_intro = true;
            i += 2;
            continue;
        }
        if b.is_ascii_alphabetic() || b == b'_' {
            let start = i;
            while i < bytes.len()
                && (bytes[i].is_ascii_alphanumeric() || matches!(bytes[i], b'_' | b'$' | b'.'))
            {
                i += 1;
            }
            let ident = cleaned[start..i].trim_matches('.');
            let mut look = i;
            while look < bytes.len() && bytes[look].is_ascii_whitespace() {
                look += 1;
            }
            let followed_by_lparen = bytes.get(look) == Some(&b'(');
            let upper = ident.to_ascii_uppercase();
            if followed_by_lparen && !prev_was_type_intro && !is_sql_default_keyword(&upper) {
                callees.push(ident.to_ascii_lowercase());
            }
            prev_was_type_intro = upper == "AS";
            continue;
        }
        prev_was_type_intro = false;
        i += 1;
    }
    callees
}

fn check_insert_from_select(
    stmt: &InsertFromSelectStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_probe_safety_with_schema(&stmt.source, schema)?;
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_update(stmt: &UpdateStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for (_, val) in &stmt.sets {
        if let UpdateValue::Expr(e) = val {
            check_expr(e, schema)?;
        }
    }
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_delete(stmt: &DeleteStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    check_opt_expr(stmt.filter.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_merge(stmt: &MergeStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let MergeSource::Select(sub) = &stmt.source {
        check_select(sub, schema)?;
    }
    check_opt_expr(stmt.target_filter.as_ref(), schema)?;
    for clause in &stmt.clauses {
        check_opt_expr(clause.condition.as_ref(), schema)?;
        match &clause.action {
            MergeAction::Update { sets } => check_merge_vals(sets, schema)?,
            MergeAction::Insert { columns } => check_merge_vals(columns, schema)?,
            MergeAction::Delete | MergeAction::DoNothing => {}
        }
    }
    for ret in &stmt.returning {
        if let MergeReturningItem::Expr { expr, .. } = ret {
            check_expr(expr, schema)?;
        }
    }
    Ok(())
}

fn check_merge_vals(
    items: &[(String, MergeValue)],
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            check_expr(e, schema)?;
        }
    }
    Ok(())
}

fn check_on_conflict(
    oc: Option<&OnConflict>,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    let Some(oc) = oc else {
        return Ok(());
    };
    if let OnConflictAction::DoUpdate { sets, where_clause } = &oc.action {
        for (_, val) in sets {
            if let UpdateValue::Expr(e) = val {
                check_expr(e, schema)?;
            }
        }
        check_opt_expr(where_clause.as_deref(), schema)?;
    }
    Ok(())
}

fn check_returning(
    items: &[ReturningItem],
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    for item in items {
        if let ReturningItem::Expr { expr, .. } = item {
            check_expr(expr, schema)?;
        }
    }
    Ok(())
}

fn check_order_bys(items: &[OrderBy], schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for ob in items {
        check_opt_expr(ob.expr.as_ref(), schema)?;
    }
    Ok(())
}

fn check_opt_expr(expr: Option<&Expr>, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let Some(e) = expr {
        check_expr(e, schema)?;
    }
    Ok(())
}

fn check_exprs(exprs: &[Expr], schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    for e in exprs {
        check_expr(e, schema)?;
    }
    Ok(())
}

fn check_expr(expr: &Expr, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    match expr {
        Expr::Func(f) => {
            check_func_safety(f.name.as_str(), schema)?;
            check_exprs(&f.args, schema)?;
            check_order_bys(&f.order_by, schema)?;
            check_order_bys(&f.within_group, schema)?;
            check_opt_expr(f.filter.as_deref(), schema)?;
            if let Some(win) = &f.over {
                check_exprs(&win.partition_by, schema)?;
                check_order_bys(&win.order_by, schema)?;
            }
            Ok(())
        }
        Expr::Binary { left, right, .. } => {
            check_expr(left, schema)?;
            check_expr(right, schema)
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            check_expr(expr, schema)?;
            check_expr(low, schema)?;
            check_expr(high, schema)
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            check_expr(expr, schema)?;
            check_expr(pattern, schema)?;
            check_expr(escape, schema)
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                check_expr(c, schema)?;
                check_expr(r, schema)?;
            }
            check_opt_expr(else_expr.as_deref(), schema)
        }
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            check_select(subquery, schema)
        }
        Expr::InSubquery { expr, subquery, .. } => {
            check_expr(expr, schema)?;
            check_select(subquery, schema)
        }
        Expr::AtTimeZone { expr, tz } => {
            check_expr(expr, schema)?;
            check_expr(tz, schema)
        }
        Expr::InList { expr, list, .. } => {
            check_expr(expr, schema)?;
            check_exprs(list, schema)
        }
        Expr::EqAny { expr, .. }
        | Expr::EqAnySlot { expr, .. }
        | Expr::NeAll { expr, .. }
        | Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. }
        | Expr::Annotated { expr, .. } => check_expr(expr, schema),
        Expr::Tuple(items) => check_exprs(items, schema),
        Expr::Currval { .. } => Err(ProbeSkipReason::VolatileFunction("currval".to_owned())),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_) => Ok(()),
    }
}
