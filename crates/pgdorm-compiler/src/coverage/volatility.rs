//! Side-effect and volatility safety gate for structural SQL coverage probes.

use std::collections::HashSet;
use std::ops::ControlFlow;

use crate::ast::{
    Expr, FromSource, InsertManyStmt, InsertValue, OnConflictAction, ReturningItem, RowLockWait,
    SelectStmt, UpdateValue,
};
use crate::compose::QueryAst;
use crate::coverage::builtins::{lookup_builtin, BuiltinKind};
use crate::coverage::types::{ProbeSkipReason, SchemaNullability};
use crate::visit::{
    walk_expr, walk_exprs, walk_opt_expr, walk_order_bys, walk_query, walk_select_clauses,
    AstVisitor, WalkAction,
};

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

struct SafetyChecker<'a>(&'a SchemaNullability);

impl AstVisitor for SafetyChecker<'_> {
    type Break = ProbeSkipReason;

    fn visit_query(&mut self, ast: &QueryAst) -> WalkAction<ProbeSkipReason> {
        match ast {
            QueryAst::With(stmt) => {
                for cte in &stmt.ctes {
                    if is_dml_ast(&cte.base) {
                        return WalkAction::Break(ProbeSkipReason::WritableCte);
                    }
                    if let Some((_, step)) = &cte.recursive_step {
                        if is_dml_ast(step) {
                            return WalkAction::Break(ProbeSkipReason::WritableCte);
                        }
                    }
                }
            }
            QueryAst::Insert(stmt) => {
                for val in &stmt.values {
                    if matches!(val, InsertValue::Currval { .. }) {
                        return WalkAction::Break(ProbeSkipReason::VolatileFunction(
                            "currval".to_owned(),
                        ));
                    }
                }
            }
            QueryAst::InsertMany(stmt) => {
                if let Err(err) = check_insert_many_defaults(stmt, self.0) {
                    return WalkAction::Break(err);
                }
            }
            _ => {}
        }
        WalkAction::Continue
    }

    fn visit_select(&mut self, stmt: &SelectStmt) -> WalkAction<ProbeSkipReason> {
        if stmt
            .for_lock
            .as_ref()
            .is_some_and(|l| l.wait == RowLockWait::SkipLocked)
        {
            return WalkAction::Break(ProbeSkipReason::SkipLocked);
        }
        let Some(FromSource::Function { func, .. }) = &stmt.from_source else {
            return WalkAction::Continue;
        };
        if lookup_builtin(func.name.as_str()).is_none()
            && self.0.lookup_safe_function(func.name.as_str()).is_none()
        {
            return WalkAction::Break(ProbeSkipReason::VolatileFunction(
                func.name.as_str().to_owned(),
            ));
        }
        // `FROM func(...)` permits set-returning functions, so check args/clauses without `check_func_safety`.
        let res = (|| -> ControlFlow<ProbeSkipReason> {
            walk_exprs(&func.args, self)?;
            walk_opt_expr(func.filter.as_deref(), self)?;
            walk_order_bys(&func.order_by, self)?;
            walk_order_bys(&func.within_group, self)?;
            if let Some(win) = &func.over {
                walk_exprs(&win.partition_by, self)?;
                walk_order_bys(&win.order_by, self)?;
            }
            walk_select_clauses(stmt, self)
        })();
        match res {
            ControlFlow::Continue(()) => WalkAction::Skip,
            ControlFlow::Break(err) => WalkAction::Break(err),
        }
    }

    fn visit_subquery(&mut self, _sub: &SelectStmt) -> WalkAction<ProbeSkipReason> {
        WalkAction::Continue
    }

    fn visit_func_name(&mut self, name: &str) -> ControlFlow<ProbeSkipReason> {
        match check_func_safety(name, self.0) {
            Ok(()) => ControlFlow::Continue(()),
            Err(err) => ControlFlow::Break(err),
        }
    }

    fn visit_expr(&mut self, expr: &Expr) -> WalkAction<ProbeSkipReason> {
        if matches!(expr, Expr::Currval { .. }) {
            WalkAction::Break(ProbeSkipReason::VolatileFunction("currval".to_owned()))
        } else {
            WalkAction::Continue
        }
    }
}

/// Verify probe safety using built-in metadata plus dynamically discovered `schema.safe_functions`.
pub fn check_probe_safety_with_schema(
    ast: &QueryAst,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    match walk_query(ast, &mut SafetyChecker(schema)) {
        ControlFlow::Continue(()) => Ok(()),
        ControlFlow::Break(err) => Err(err),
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
            | QueryAst::Truncate(_)
    )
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

fn expr_refs_excluded_col(expr: &Expr, cols: &HashSet<&str>) -> Option<String> {
    expr_find_col(expr, |e| match e {
        Expr::Excluded(name) if cols.contains(name.as_str()) => Some(name.clone()),
        _ => None,
    })
}

fn expr_refs_target_col(expr: &Expr, target_table: &str, cols: &HashSet<&str>) -> Option<String> {
    expr_find_col(expr, |e| match e {
        Expr::Column { table, name }
            if table.as_deref().is_none_or(|t| t == target_table)
                && cols.contains(name.as_str()) =>
        {
            Some(name.clone())
        }
        _ => None,
    })
}

fn expr_find_col(expr: &Expr, pred: impl Fn(&Expr) -> Option<String>) -> Option<String> {
    struct ColFinder<F>(F);
    impl<F: Fn(&Expr) -> Option<String>> AstVisitor for ColFinder<F> {
        type Break = String;
        fn visit_expr(&mut self, expr: &Expr) -> WalkAction<String> {
            match (self.0)(expr) {
                Some(hit) => WalkAction::Break(hit),
                None => WalkAction::Continue,
            }
        }
        fn visit_subquery(&mut self, _sub: &SelectStmt) -> WalkAction<String> {
            WalkAction::Continue
        }
    }
    match walk_expr(expr, &mut ColFinder(pred)) {
        ControlFlow::Break(hit) => Some(hit),
        ControlFlow::Continue(()) => None,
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::TruncateStmt;
    use crate::compose::{CteDef, WithStmt};

    #[test]
    fn truncate_cte_rejected_as_writable_cte_and_standalone_is_noop() {
        let trunc = QueryAst::Truncate(Box::new(TruncateStmt {
            schema: Some("pg_temp".into()),
            table: "stage_items".into(),
            tag: None,
        }));
        assert!(check_probe_safety(&trunc).is_ok());

        let with_trunc = QueryAst::With(Box::new(WithStmt {
            ctes: vec![CteDef {
                name: "cleared".into(),
                columns: Vec::new(),
                recursive: false,
                materialized: None,
                base: trunc,
                recursive_step: None,
                search: None,
                cycle: None,
            }],
            main: QueryAst::Select(Box::new(SelectStmt {
                schema: Some("pg_temp".into()),
                table: "cleared".into(),
                table_alias: None,
                is_cte_ref: true,
                unnest_from: None,
                from_source: None,
                items: Vec::new(),
                joins: Vec::new(),
                filter: None,
                group_by: Vec::new(),
                having: None,
                order_by: Vec::new(),
                limit: None,
                offset: None,
                for_lock: None,
                tag: None,
            })),
            tag: None,
        }));
        assert_eq!(
            check_probe_safety(&with_trunc),
            Err(ProbeSkipReason::WritableCte)
        );
    }
}
