//! Compile typed `Expr` ASTs to canonical, unqualified PostgreSQL DDL SQL literals.

use std::fmt::Write;

use pgdorm_ir::{
    civil_from_pg_days, format_inet_addr, push_quoted_ident, IrError, PgRange, PgType,
    RangeSubType, Value,
};

use crate::ast::{
    Expr, FromSource, GroupByItem, JoinClause, JoinCondition, OrderBy, SelectItem, SelectStmt,
};
use crate::compose::QueryAst;
use crate::writer::SqlWriter;

/// Compile a pure scalar/predicate `Expr` into canonical unqualified SQL for DDL contexts
/// (`CHECK`, `CREATE INDEX ... WHERE`, `GENERATED ALWAYS AS`).
pub fn compile_ddl_expr(expr: &Expr) -> Result<String, IrError> {
    let mut w = SqlWriter::new_ddl_expr(true);
    w.write_expr(expr, 0, false);
    w.take_inline_result()
}

/// Compile an RLS policy predicate `Expr` (`USING` / `WITH CHECK`) into canonical SQL,
/// permitting correlated `EXISTS`, `IN (SELECT ...)`, and scalar subqueries with inline literals.
pub fn compile_policy_expr(expr: &Expr) -> Result<String, IrError> {
    let mut w = SqlWriter::new_ddl_expr(false);
    w.write_expr(expr, 0, false);
    w.take_inline_result()
}

/// Format a table qualifier (`table` or `schema.table`) with identifier quoting.
pub(crate) fn push_table_qualifier(out: &mut String, table: &str) {
    if let Some((schema, rel)) = table.split_once('.') {
        if !schema.is_empty() && !rel.is_empty() && !rel.contains('.') {
            push_quoted_ident(out, schema);
            out.push('.');
            push_quoted_ident(out, rel);
            return;
        }
    }
    push_quoted_ident(out, table);
}

pub(crate) fn ddl_err(reason: impl Into<String>) -> IrError {
    IrError::InvalidDdlExpression {
        reason: reason.into(),
    }
}

pub(crate) fn write_sql_str(s: &str, out: &mut String) -> Result<(), IrError> {
    if s.contains('\0') {
        return Err(ddl_err(
            "NUL bytes are not valid in PostgreSQL SQL string literals",
        ));
    }
    out.push('\'');
    for ch in s.chars() {
        if ch == '\'' {
            out.push_str("''");
        } else {
            out.push(ch);
        }
    }
    out.push('\'');
    Ok(())
}

pub(crate) fn write_ddl_array(
    elem_type: &PgType,
    items: &[Value],
    out: &mut String,
) -> Result<(), IrError> {
    out.push_str("ARRAY[");
    for (idx, item) in items.iter().enumerate() {
        if idx > 0 {
            out.push_str(", ");
        }
        write_ddl_value(item, Some(elem_type), out)?;
    }
    out.push_str("]::");
    out.push_str(&elem_type.sql_name());
    out.push_str("[]");
    Ok(())
}

pub(crate) fn write_ddl_value(
    val: &Value,
    pg_type: Option<&PgType>,
    out: &mut String,
) -> Result<(), IrError> {
    let mut ibuf = itoa::Buffer::new();
    match val {
        Value::Null => out.push_str("NULL"),
        Value::Bool(b) => out.push_str(if *b { "TRUE" } else { "FALSE" }),
        Value::Int2(n) => out.push_str(ibuf.format(*n)),
        Value::Int4(n) => out.push_str(ibuf.format(*n)),
        Value::Int8(n) => out.push_str(ibuf.format(*n)),
        Value::Float4(f) => write_float(f64::from(*f), "real", out),
        Value::Float8(f) => write_float(*f, "double precision", out),
        Value::Numeric(n) => write_numeric(&n.to_string(), out),
        Value::Text(s) => {
            write_sql_str(s, out)?;
            if let Some(PgType::Custom(ct)) = pg_type {
                out.push_str("::");
                out.push_str(ct);
            }
        }
        Value::Uuid(u) => {
            let _ = write!(out, "'{u}'::uuid");
        }
        Value::Json(s) => {
            write_sql_str(s, out)?;
            out.push_str("::json");
        }
        Value::Jsonb(s) => {
            write_sql_str(s, out)?;
            out.push_str("::jsonb");
        }
        Value::Bytea(bytes) => {
            out.push_str("'\\x");
            for b in bytes {
                let _ = write!(out, "{b:02x}");
            }
            out.push_str("'::bytea");
        }
        Value::Array(elem_ty, items) => return write_ddl_array(elem_ty, items, out),
        Value::Record(_) => return Err(ddl_err("RECORD values are not valid in DDL expressions")),
        _ => return write_ddl_extended_value(val, out),
    }
    Ok(())
}

fn write_float(f: f64, ty: &str, out: &mut String) {
    if f.is_nan() {
        let _ = write!(out, "'NaN'::{ty}");
    } else if f.is_infinite() {
        let sign = if f.is_sign_negative() { "-" } else { "" };
        let _ = write!(out, "'{sign}Infinity'::{ty}");
    } else {
        let _ = write!(out, "{f}");
    }
}

fn write_numeric(s: &str, out: &mut String) {
    if matches!(s, "NaN" | "Infinity" | "-Infinity") {
        let _ = write!(out, "'{s}'::numeric");
    } else {
        out.push_str(s);
    }
}

fn write_pg_date_body(d: i32, out: &mut String) {
    if d == i32::MAX {
        out.push_str("infinity");
    } else if d == i32::MIN {
        out.push_str("-infinity");
    } else {
        let (y, m, day) = civil_from_pg_days(d);
        let _ = write!(out, "{y:04}-{m:02}-{day:02}");
    }
}

fn write_pg_ts_body(us: i64, tz: bool, out: &mut String) {
    if us == i64::MAX {
        out.push_str("infinity");
    } else if us == i64::MIN {
        out.push_str("-infinity");
    } else {
        let days = us.div_euclid(86_400_000_000) as i32;
        let rem = us.rem_euclid(86_400_000_000);
        let (y, m, day) = civil_from_pg_days(days);
        let _ = write!(out, "{y:04}-{m:02}-{day:02} ");
        write_time_micros(rem, out);
        if tz {
            out.push_str("+00");
        }
    }
}

fn write_ddl_extended_value(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::DateDays(d) => {
            out.push('\'');
            write_pg_date_body(*d, out);
            out.push_str("'::date");
        }
        Value::TimeMicros(us) => {
            out.push('\'');
            write_time_micros(*us, out);
            out.push_str("'::time");
        }
        Value::TimestampMicros(us) | Value::TimestamptzMicros(us) => {
            let is_tz = matches!(val, Value::TimestamptzMicros(_));
            out.push('\'');
            write_pg_ts_body(*us, is_tz, out);
            out.push_str(if is_tz {
                "'::timestamptz"
            } else {
                "'::timestamp"
            });
        }
        Value::Interval {
            micros,
            days,
            months,
        } => {
            if (*months, *days, *micros) == (i32::MAX, i32::MAX, i64::MAX) {
                out.push_str("'infinity'::interval");
            } else if (*months, *days, *micros) == (i32::MIN, i32::MIN, i64::MIN) {
                out.push_str("'-infinity'::interval");
            } else {
                let _ = write!(out, "'{months} mon {days} day {micros} us'::interval");
            }
        }
        Value::Inet { family, bits, addr } | Value::Cidr { family, bits, addr } => {
            let pg_type = if matches!(val, Value::Cidr { .. }) {
                "cidr"
            } else {
                "inet"
            };
            let formatted = format_inet_addr(*family, *bits, addr, true)
                .ok_or_else(|| ddl_err("invalid INET/CIDR address family or length"))?;
            let _ = write!(out, "'{formatted}'::{pg_type}");
        }
        Value::Range(sub, r) => write_range(*sub, r, out)?,
        Value::Oid8(v) => {
            if *v > i64::MAX as u64 {
                let _ = write!(out, "'{v}'::oid8");
            } else {
                let _ = write!(out, "{v}::oid8");
            }
        }
        Value::Xid8(v) => {
            let _ = write!(out, "'{v}'::xid8");
        }
        Value::PgLsn(v) => {
            let _ = write!(out, "'{}'::pg_lsn", pgdorm_ir::value::format_pg_lsn(*v));
        }
        Value::Tid(block, offset) => {
            let _ = write!(out, "'({block},{offset})'::tid");
        }
        _ => unreachable!("handled in write_ddl_value"),
    }
    Ok(())
}

fn write_time_micros(us: i64, out: &mut String) {
    let total_secs = us / 1_000_000;
    let frac = us % 1_000_000;
    let (h, m, s) = (total_secs / 3600, (total_secs / 60) % 60, total_secs % 60);
    let _ = write!(out, "{h:02}:{m:02}:{s:02}");
    if frac != 0 {
        let _ = write!(out, ".{frac:06}");
    }
}

fn write_range(sub: RangeSubType, r: &PgRange, out: &mut String) -> Result<(), IrError> {
    let ty = sub.sql_name().to_lowercase();
    if r.empty {
        let _ = write!(out, "'empty'::{ty}");
        return Ok(());
    }
    let mut inner = String::new();
    inner.push(if r.lower_inc { '[' } else { '(' });
    if let Some(lo) = &r.lower {
        write_range_bound(lo, &mut inner)?;
    }
    inner.push(',');
    if let Some(hi) = &r.upper {
        write_range_bound(hi, &mut inner)?;
    }
    inner.push(if r.upper_inc { ']' } else { ')' });
    write_sql_str(&inner, out)?;
    out.push_str("::");
    out.push_str(&ty);
    Ok(())
}

fn write_range_bound(val: &Value, out: &mut String) -> Result<(), IrError> {
    match val {
        Value::Int4(n) => {
            let _ = write!(out, "{n}");
        }
        Value::Int8(n) => {
            let _ = write!(out, "{n}");
        }
        Value::DateDays(d) => write_pg_date_body(*d, out),
        Value::TimestampMicros(us) => write_pg_ts_body(*us, false, out),
        Value::TimestamptzMicros(us) => write_pg_ts_body(*us, true, out),
        Value::Numeric(n) => {
            let _ = write!(out, "{n}");
        }
        _ => return Err(ddl_err("unsupported range bound value in DDL expression")),
    }
    Ok(())
}

/// Metadata extracted from each table referenced inside a subquery of an RLS policy expression.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PolicySubqueryRef {
    pub schema: Option<String>,
    pub table: String,
    pub filtered_cols: Vec<String>,
    pub is_correlated: bool,
}

/// Inspect every subquery inside a policy `Expr`, returning referenced `(schema, table, filtered_cols, is_correlated)`.
pub fn collect_policy_subqueries(expr: &Expr) -> Vec<PolicySubqueryRef> {
    let mut out = Vec::new();
    walk_expr_for_subqueries(expr, &mut out);
    out
}

fn push_unique_str(out: &mut Vec<String>, val: &str) {
    if !out.iter().any(|existing| existing == val) {
        out.push(val.to_owned());
    }
}

fn matches_table_qual(qual: &str, schema: Option<&str>, table: &str, alias: Option<&str>) -> bool {
    if qual == table || alias == Some(qual) {
        return true;
    }
    schema.is_some_and(|s| qual.split_once('.') == Some((s, table)))
}

fn collect_local_qualifiers(stmt: &SelectStmt) -> Vec<String> {
    let mut quals = Vec::new();
    if !stmt.table.is_empty() {
        quals.push(stmt.table.clone());
        if let Some(s) = &stmt.schema {
            quals.push(format!("{s}.{}", stmt.table));
        }
    }
    if let Some(a) = &stmt.table_alias {
        quals.push(a.clone());
    }
    if let Some(u) = &stmt.unnest_from {
        quals.push(u.alias.clone());
    }
    if let Some(FromSource::Function { alias, .. }) = &stmt.from_source {
        quals.push(alias.clone());
    }
    for j in &stmt.joins {
        if !j.table.is_empty() {
            quals.push(j.table.clone());
            if let Some(s) = j.schema.as_deref().or(stmt.schema.as_deref()) {
                quals.push(format!("{s}.{}", j.table));
            }
        }
        if let Some(a) = &j.alias {
            quals.push(a.clone());
        }
        if let Some(u) = &j.unnest {
            quals.push(u.alias.clone());
        }
    }
    quals
}

fn collect_shallow_cols(expr: &Expr, out: &mut Vec<(Option<String>, String)>) {
    struct ColCollector<'a>(&'a mut Vec<(Option<String>, String)>);
    impl crate::visit::AstVisitor for ColCollector<'_> {
        type Break = ();
        fn visit_expr(&mut self, expr: &Expr) -> crate::visit::WalkAction {
            if let Expr::Column { table, name } = expr {
                self.0.push((table.clone(), name.clone()));
            }
            crate::visit::WalkAction::Continue
        }
        fn visit_order_by(&mut self, ob: &OrderBy) -> std::ops::ControlFlow<()> {
            if let Some(e) = &ob.expr {
                let _ = crate::visit::walk_expr(e, self);
            } else if !ob.column.is_empty() {
                self.0.push((ob.table.clone(), ob.column.clone()));
            }
            std::ops::ControlFlow::Continue(())
        }
    }
    let _ = crate::visit::walk_expr(expr, &mut ColCollector(out));
}

fn collect_order_shallow_cols(orders: &[OrderBy], out: &mut Vec<(Option<String>, String)>) {
    for ob in orders {
        if let Some(e) = &ob.expr {
            collect_shallow_cols(e, out);
        } else if !ob.column.is_empty() {
            out.push((ob.table.clone(), ob.column.clone()));
        }
    }
}

fn collect_join_filter_cols(
    j: &JoinClause,
    primary_qual: Option<&str>,
    out: &mut Vec<(Option<String>, String)>,
) {
    match &j.condition {
        JoinCondition::Using(cols) => {
            for c in cols {
                if let Some(pq) = primary_qual {
                    out.push((Some(pq.to_owned()), c.clone()));
                }
                if !j.table.is_empty() {
                    out.push((
                        Some(j.alias.as_deref().unwrap_or(&j.table).to_owned()),
                        c.clone(),
                    ));
                }
            }
        }
        JoinCondition::On(pairs) => {
            for (lt, lc, rt, rc) in pairs {
                out.push((Some(lt.clone()), lc.clone()));
                out.push((Some(rt.clone()), rc.clone()));
            }
        }
        JoinCondition::OnExpr(e) => collect_shallow_cols(e, out),
        JoinCondition::None => {}
    }
    if let Some(extra) = &j.extra_filter {
        collect_shallow_cols(extra, out);
    }
}

fn is_subquery_correlated(stmt: &SelectStmt, local_quals: &[String]) -> bool {
    let mut cols = Vec::new();
    let primary_qual = (!stmt.table.is_empty())
        .then(|| stmt.table_alias.as_deref().unwrap_or(stmt.table.as_str()));
    for item in &stmt.items {
        match item {
            SelectItem::Column(c) => cols.push((c.table.clone(), c.name.clone())),
            SelectItem::Expr { expr, .. } => collect_shallow_cols(expr, &mut cols),
            SelectItem::Distinct(es) => es.iter().for_each(|e| collect_shallow_cols(e, &mut cols)),
        }
    }
    for j in &stmt.joins {
        collect_join_filter_cols(j, primary_qual, &mut cols);
    }
    if let Some(flt) = &stmt.filter {
        collect_shallow_cols(flt, &mut cols);
    }
    if let Some(hav) = &stmt.having {
        collect_shallow_cols(hav, &mut cols);
    }
    for gb in &stmt.group_by {
        match gb {
            GroupByItem::Expr(e) => collect_shallow_cols(e, &mut cols),
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
                es.iter().for_each(|e| collect_shallow_cols(e, &mut cols));
            }
            GroupByItem::GroupingSets(sets) => {
                sets.iter()
                    .flatten()
                    .for_each(|e| collect_shallow_cols(e, &mut cols));
            }
        }
    }
    collect_order_shallow_cols(&stmt.order_by, &mut cols);
    cols.iter()
        .filter_map(|(t, _)| t.as_deref())
        .any(|q| !local_quals.iter().any(|lq| lq == q))
}

fn collect_filtered_cols_for_table(
    stmt: &SelectStmt,
    schema: Option<&str>,
    table: &str,
    alias: Option<&str>,
    allow_unqualified: bool,
) -> Vec<String> {
    let mut raw = Vec::new();
    if let Some(flt) = &stmt.filter {
        collect_shallow_cols(flt, &mut raw);
    }
    let primary_qual = (!stmt.table.is_empty())
        .then(|| stmt.table_alias.as_deref().unwrap_or(stmt.table.as_str()));
    for j in &stmt.joins {
        collect_join_filter_cols(j, primary_qual, &mut raw);
    }
    let mut cols = Vec::new();
    for (qual, name) in raw {
        let matched = match qual.as_deref() {
            Some(q) => matches_table_qual(q, schema, table, alias),
            None => allow_unqualified,
        };
        if matched {
            push_unique_str(&mut cols, &name);
        }
    }
    cols
}

fn walk_select_subqueries(stmt: &SelectStmt, out: &mut Vec<PolicySubqueryRef>) {
    let local_quals = collect_local_qualifiers(stmt);
    let is_correlated = is_subquery_correlated(stmt, &local_quals);

    if !stmt.table.is_empty()
        && !stmt.is_cte_ref
        && stmt.unnest_from.is_none()
        && stmt.from_source.is_none()
    {
        let filtered_cols = collect_filtered_cols_for_table(
            stmt,
            stmt.schema.as_deref(),
            &stmt.table,
            stmt.table_alias.as_deref(),
            stmt.joins.is_empty(),
        );
        out.push(PolicySubqueryRef {
            schema: stmt.schema.clone(),
            table: stmt.table.clone(),
            filtered_cols,
            is_correlated,
        });
    }
    for j in &stmt.joins {
        if j.lateral_subquery.is_none() && j.unnest.is_none() && !j.table.is_empty() {
            let j_schema = j.schema.clone().or_else(|| stmt.schema.clone());
            let filtered_cols = collect_filtered_cols_for_table(
                stmt,
                j_schema.as_deref(),
                &j.table,
                j.alias.as_deref(),
                false,
            );
            out.push(PolicySubqueryRef {
                schema: j_schema,
                table: j.table.clone(),
                filtered_cols,
                is_correlated,
            });
        }
    }
    walk_select_child_exprs(stmt, out);
}

fn walk_select_child_exprs(stmt: &SelectStmt, out: &mut Vec<PolicySubqueryRef>) {
    for item in &stmt.items {
        match item {
            SelectItem::Expr { expr, .. } => walk_expr_for_subqueries(expr, out),
            SelectItem::Distinct(es) => {
                es.iter().for_each(|e| walk_expr_for_subqueries(e, out));
            }
            SelectItem::Column(_) => {}
        }
    }
    for j in &stmt.joins {
        if let JoinCondition::OnExpr(e) = &j.condition {
            walk_expr_for_subqueries(e, out);
        }
        if let Some(extra) = &j.extra_filter {
            walk_expr_for_subqueries(extra, out);
        }
        if let Some(lat) = j.lateral_subquery.as_deref() {
            walk_query_ast_subqueries(lat, out);
        }
    }
    if let Some(flt) = &stmt.filter {
        walk_expr_for_subqueries(flt, out);
    }
    if let Some(hav) = &stmt.having {
        walk_expr_for_subqueries(hav, out);
    }
    for gb in &stmt.group_by {
        match gb {
            GroupByItem::Expr(e) => walk_expr_for_subqueries(e, out),
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
                es.iter().for_each(|e| walk_expr_for_subqueries(e, out));
            }
            GroupByItem::GroupingSets(sets) => {
                sets.iter()
                    .flatten()
                    .for_each(|e| walk_expr_for_subqueries(e, out));
            }
        }
    }
    for ob in &stmt.order_by {
        if let Some(e) = &ob.expr {
            walk_expr_for_subqueries(e, out);
        }
    }
}

fn walk_query_ast_subqueries(ast: &QueryAst, out: &mut Vec<PolicySubqueryRef>) {
    match ast {
        QueryAst::Select(sel) => walk_select_subqueries(sel, out),
        QueryAst::SetOp(op) => {
            walk_query_ast_subqueries(&op.left, out);
            walk_query_ast_subqueries(&op.right, out);
        }
        QueryAst::With(w) => {
            for cte in &w.ctes {
                walk_query_ast_subqueries(&cte.base, out);
                if let Some((_, step)) = &cte.recursive_step {
                    walk_query_ast_subqueries(step, out);
                }
            }
            walk_query_ast_subqueries(&w.main, out);
        }
        _ => {}
    }
}

fn walk_expr_for_subqueries(expr: &Expr, out: &mut Vec<PolicySubqueryRef>) {
    struct SubqueryWalker<'a>(&'a mut Vec<PolicySubqueryRef>);
    impl crate::visit::AstVisitor for SubqueryWalker<'_> {
        type Break = ();
        fn visit_subquery(&mut self, sub: &SelectStmt) -> crate::visit::WalkAction {
            walk_select_subqueries(sub, self.0);
            crate::visit::WalkAction::Skip
        }
        fn visit_select(&mut self, sub: &SelectStmt) -> crate::visit::WalkAction {
            walk_select_subqueries(sub, self.0);
            crate::visit::WalkAction::Skip
        }
    }
    let _ = crate::visit::walk_expr(expr, &mut SubqueryWalker(out));
}

#[cfg(test)]
mod tests {
    use super::compile_ddl_expr;
    use crate::ast::Expr;
    use pgdorm_ir::{PgType, Value};

    #[test]
    fn formats_oid8_xid8_pg_lsn_and_tid_ddl_literals() {
        let small_oid8 = Expr::Param {
            value: Value::Oid8(42),
            pg_type: PgType::Oid8,
        };
        assert_eq!(
            compile_ddl_expr(&small_oid8).ok().as_deref(),
            Some("42::oid8")
        );

        let big_oid8 = Expr::Param {
            value: Value::Oid8(u64::MAX),
            pg_type: PgType::Oid8,
        };
        assert_eq!(
            compile_ddl_expr(&big_oid8).ok().as_deref(),
            Some("'18446744073709551615'::oid8")
        );

        let xid8 = Expr::Param {
            value: Value::Xid8(u64::MAX),
            pg_type: PgType::Xid8,
        };
        assert_eq!(
            compile_ddl_expr(&xid8).ok().as_deref(),
            Some("'18446744073709551615'::xid8")
        );

        let lsn = Expr::Param {
            value: Value::PgLsn(0x0000_0016_016B_3748),
            pg_type: PgType::PgLsn,
        };
        assert_eq!(
            compile_ddl_expr(&lsn).ok().as_deref(),
            Some("'16/16B3748'::pg_lsn")
        );

        let tid = Expr::Param {
            value: Value::Tid(12, 3),
            pg_type: PgType::Tid,
        };
        assert_eq!(
            compile_ddl_expr(&tid).ok().as_deref(),
            Some("'(12,3)'::tid")
        );
    }
}
