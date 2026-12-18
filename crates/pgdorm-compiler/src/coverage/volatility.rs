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
use crate::coverage::types::ProbeSkipReason;

fn check_func_safety(raw_name: &str) -> Result<(), ProbeSkipReason> {
    if let Some(meta) = lookup_builtin(raw_name) {
        if meta.kind == BuiltinKind::SetReturning {
            return Err(ProbeSkipReason::SetReturningExpr(raw_name.to_owned()));
        }
        return Ok(());
    }
    Err(ProbeSkipReason::VolatileFunction(raw_name.to_owned()))
}

/// Verify that `ast` can be safely shadow-probed without side effects or non-deterministic divergence.
pub fn check_probe_safety(ast: &QueryAst) -> Result<(), ProbeSkipReason> {
    match ast {
        QueryAst::Select(s) => check_select(s),
        QueryAst::SetOp(s) => check_set_op(s),
        QueryAst::With(s) => check_with(s),
        QueryAst::Insert(s) => check_insert(s),
        QueryAst::InsertMany(s) => check_insert_many(s),
        QueryAst::InsertFromSelect(s) => check_insert_from_select(s),
        QueryAst::Update(s) => check_update(s),
        QueryAst::Delete(s) => check_delete(s),
        QueryAst::Merge(s) => check_merge(s),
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

fn check_with(stmt: &WithStmt) -> Result<(), ProbeSkipReason> {
    for cte in &stmt.ctes {
        if is_dml_ast(&cte.base) {
            return Err(ProbeSkipReason::WritableCte);
        }
        check_probe_safety(&cte.base)?;
        if let Some((_, step)) = &cte.recursive_step {
            if is_dml_ast(step) {
                return Err(ProbeSkipReason::WritableCte);
            }
            check_probe_safety(step)?;
        }
    }
    check_probe_safety(&stmt.main)
}

fn check_set_op(stmt: &SetOpStmt) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.left)?;
    check_probe_safety(&stmt.right)?;
    check_order_bys(&stmt.order_by)
}

fn check_select(stmt: &SelectStmt) -> Result<(), ProbeSkipReason> {
    if stmt
        .for_lock
        .as_ref()
        .is_some_and(|l| l.wait == RowLockWait::SkipLocked)
    {
        return Err(ProbeSkipReason::SkipLocked);
    }
    if let Some(FromSource::Function { func, .. }) = &stmt.from_source {
        if lookup_builtin(func.name.as_str()).is_none() {
            return Err(ProbeSkipReason::VolatileFunction(
                func.name.as_str().to_owned(),
            ));
        }
        check_exprs(&func.args)?;
        check_order_bys(&func.order_by)?;
        check_order_bys(&func.within_group)?;
        check_opt_expr(func.filter.as_deref())?;
        if let Some(win) = &func.over {
            check_exprs(&win.partition_by)?;
            check_order_bys(&win.order_by)?;
        }
    }
    for item in &stmt.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Expr { expr, .. } => check_expr(expr)?,
            SelectItem::Distinct(exprs) => check_exprs(exprs)?,
        }
    }
    for join in &stmt.joins {
        check_join(join)?;
    }
    check_opt_expr(stmt.filter.as_ref())?;
    for gb in &stmt.group_by {
        match gb {
            GroupByItem::Expr(e) => check_expr(e)?,
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => check_exprs(es)?,
            GroupByItem::GroupingSets(sets) => {
                for set in sets {
                    check_exprs(set)?;
                }
            }
        }
    }
    check_opt_expr(stmt.having.as_ref())?;
    check_order_bys(&stmt.order_by)
}

fn check_join(join: &JoinClause) -> Result<(), ProbeSkipReason> {
    if let JoinCondition::OnExpr(e) = &join.condition {
        check_expr(e)?;
    }
    check_opt_expr(join.extra_filter.as_ref())?;
    if let Some(sub) = &join.lateral_subquery {
        check_probe_safety(sub)?;
    }
    Ok(())
}

fn check_insert(stmt: &InsertStmt) -> Result<(), ProbeSkipReason> {
    for val in &stmt.values {
        match val {
            InsertValue::Currval { .. } => {
                return Err(ProbeSkipReason::VolatileFunction("currval".to_owned()));
            }
            InsertValue::Expr(e) => check_expr(e)?,
            InsertValue::Param(_, _) | InsertValue::ParamSlot(_, _) => {}
        }
    }
    check_on_conflict(stmt.on_conflict.as_ref())?;
    check_returning(&stmt.returning)
}

fn check_insert_many(stmt: &InsertManyStmt) -> Result<(), ProbeSkipReason> {
    check_insert_many_defaults(stmt)?;
    check_on_conflict(stmt.on_conflict.as_ref())?;
    check_returning(&stmt.returning)
}

fn check_insert_many_defaults(stmt: &InsertManyStmt) -> Result<(), ProbeSkipReason> {
    let mut omitted_server_cols: HashSet<&str> = HashSet::new();
    for (col_idx, def_opt) in stmt.column_defaults.iter().enumerate() {
        let Some((provided, def_sql)) = def_opt else {
            continue;
        };
        if let Some(sql) = def_sql {
            for callee in extract_sql_default_callees(sql) {
                check_func_safety(&callee)?;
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
        Expr::InList { expr, list, .. } => expr_find_col(expr, pred)
            .or_else(|| list.iter().find_map(|e| expr_find_col(e, pred))),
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

fn check_insert_from_select(stmt: &InsertFromSelectStmt) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.source)?;
    check_on_conflict(stmt.on_conflict.as_ref())?;
    check_returning(&stmt.returning)
}

fn check_update(stmt: &UpdateStmt) -> Result<(), ProbeSkipReason> {
    for (_, val) in &stmt.sets {
        if let UpdateValue::Expr(e) = val {
            check_expr(e)?;
        }
    }
    check_opt_expr(stmt.filter.as_ref())?;
    check_returning(&stmt.returning)
}

fn check_delete(stmt: &DeleteStmt) -> Result<(), ProbeSkipReason> {
    check_opt_expr(stmt.filter.as_ref())?;
    check_returning(&stmt.returning)
}

fn check_merge(stmt: &MergeStmt) -> Result<(), ProbeSkipReason> {
    if let MergeSource::Select(sub) = &stmt.source {
        check_select(sub)?;
    }
    check_opt_expr(stmt.target_filter.as_ref())?;
    for clause in &stmt.clauses {
        check_opt_expr(clause.condition.as_ref())?;
        match &clause.action {
            MergeAction::Update { sets } => check_merge_vals(sets)?,
            MergeAction::Insert { columns } => check_merge_vals(columns)?,
            MergeAction::Delete | MergeAction::DoNothing => {}
        }
    }
    for ret in &stmt.returning {
        if let MergeReturningItem::Expr { expr, .. } = ret {
            check_expr(expr)?;
        }
    }
    Ok(())
}

fn check_merge_vals(items: &[(String, MergeValue)]) -> Result<(), ProbeSkipReason> {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            check_expr(e)?;
        }
    }
    Ok(())
}

fn check_on_conflict(oc: Option<&OnConflict>) -> Result<(), ProbeSkipReason> {
    let Some(oc) = oc else {
        return Ok(());
    };
    if let OnConflictAction::DoUpdate { sets, where_clause } = &oc.action {
        for (_, val) in sets {
            if let UpdateValue::Expr(e) = val {
                check_expr(e)?;
            }
        }
        check_opt_expr(where_clause.as_deref())?;
    }
    Ok(())
}

fn check_returning(items: &[ReturningItem]) -> Result<(), ProbeSkipReason> {
    for item in items {
        if let ReturningItem::Expr { expr, .. } = item {
            check_expr(expr)?;
        }
    }
    Ok(())
}

fn check_order_bys(items: &[OrderBy]) -> Result<(), ProbeSkipReason> {
    for ob in items {
        check_opt_expr(ob.expr.as_ref())?;
    }
    Ok(())
}

fn check_opt_expr(expr: Option<&Expr>) -> Result<(), ProbeSkipReason> {
    if let Some(e) = expr {
        check_expr(e)?;
    }
    Ok(())
}

fn check_exprs(exprs: &[Expr]) -> Result<(), ProbeSkipReason> {
    for e in exprs {
        check_expr(e)?;
    }
    Ok(())
}

fn check_expr(expr: &Expr) -> Result<(), ProbeSkipReason> {
    match expr {
        Expr::Func(f) => {
            check_func_safety(f.name.as_str())?;
            check_exprs(&f.args)?;
            check_order_bys(&f.order_by)?;
            check_order_bys(&f.within_group)?;
            check_opt_expr(f.filter.as_deref())?;
            if let Some(win) = &f.over {
                check_exprs(&win.partition_by)?;
                check_order_bys(&win.order_by)?;
            }
            Ok(())
        }
        Expr::Binary { left, right, .. } => {
            check_expr(left)?;
            check_expr(right)
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            check_expr(expr)?;
            check_expr(low)?;
            check_expr(high)
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            check_expr(expr)?;
            check_expr(pattern)?;
            check_expr(escape)
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                check_expr(c)?;
                check_expr(r)?;
            }
            check_opt_expr(else_expr.as_deref())
        }
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => check_select(subquery),
        Expr::InSubquery { expr, subquery, .. } => {
            check_expr(expr)?;
            check_select(subquery)
        }
        Expr::AtTimeZone { expr, tz } => {
            check_expr(expr)?;
            check_expr(tz)
        }
        Expr::InList { expr, list, .. } => {
            check_expr(expr)?;
            check_exprs(list)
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
        | Expr::Annotated { expr, .. } => check_expr(expr),
        Expr::Tuple(items) => check_exprs(items),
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
