//! Pure-Rust PostgreSQL wire SQL parser and constant-shape normalizer.
//!
//! Lowers raw PostgreSQL wire SQL strings observed passively on the loopback wire
//! into `QueryAst` + constant-shape `$1..$N` parameters for `compile_coverage_probe`.

mod classify;
mod dml;
mod expr;
mod literals;
mod query;
pub mod split;
mod types;

use pgdorm_ir::{PgType, Value};
use sqlparser::dialect::PostgreSqlDialect;
use sqlparser::parser::Parser;

use pgdorm_compiler::ast::{
    Expr, FromTable, GroupByItem, JoinCondition, MergeAction, MergeSource, MergeValue, OnConflict,
    OnConflictAction, OrderBy, ReturningItem, SelectItem, SelectStmt, UpdateValue,
};
use pgdorm_compiler::compose::{compile_wire_query_ast, CteDef, QueryAst};
use pgdorm_compiler::coverage::ProbeSkipReason;

pub use split::{split_sql_statements, SqlSlice};

/// Transaction boundary statement observed on the PostgreSQL wire.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TxControlKind {
    Begin,
    Commit,
    Rollback,
    Savepoint,
    ReleaseSavepoint,
    RollbackToSavepoint,
}

/// Non-query, non-DDL utility statement observed on the PostgreSQL wire.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum UtilityKind {
    Set,
    Reset,
    Show,
    /// `DISCARD ALL` (non-transactional; clears prepared statements, portals, temp state, and search_path).
    DiscardAll,
    /// `DISCARD PLANS | SEQUENCES | TEMP`.
    DiscardOther,
    /// `DEALLOCATE ALL` (clears all per-connection prepared statements).
    DeallocateAll,
    /// `DEALLOCATE [PREPARE] <name>`.
    DeallocateNamed(String),
    LockTable,
    Analyze,
    /// Non-transactional (`VACUUM` cannot run inside a transaction block).
    Vacuum,
    Explain,
    Prepare,
    Execute,
    Call,
    DoBlock,
    ListenNotify,
    Other,
}

/// One lowered, constant-shape PostgreSQL query or DML statement ready for `compile_coverage_probe`.
#[derive(Debug, Clone)]
pub struct LoweredWireQuery {
    /// Lowered `QueryAst` (constant-shape: inline literals hoisted, literal `IN` -> `EqAny`/`NeAll`,
    /// multi-row literal `VALUES` -> `UnnestTable`/`InsertMany`, non-LATERAL derived tables -> CTEs).
    pub ast: QueryAst,
    /// Canonical SQL re-emitted via `SqlWriter` (value-invariant across literal values & `IN` lengths).
    pub canonical_sql: String,
    /// Deterministic SipHash-2-4 shape hash matching `CompiledQuery::shape_hash`.
    pub shape_hash: u64,
    /// Parameter types in canonical `$1..$N` order (`PgType::Unknown` = OID 0 text-inferred).
    pub param_types: Vec<PgType>,
    /// Hoisted literal bind values (`Value::Null` at `ParamSlot` indices).
    pub params: Vec<Value>,
    /// `Some("$k")` (1-based client bind index) for Extended Query client placeholders; `None` for hoisted literals.
    pub param_slots: Vec<Option<String>>,
    /// `true` iff every physical table reference targets `pg_catalog` or `information_schema`
    /// (and at least one table is referenced).
    pub is_pg_catalog_only: bool,
    /// Deduplicated physical `(schema, table)` references (excluding CTE names) for attribution/filtering.
    pub referenced_tables: Vec<(Option<String>, String)>,
    /// If the top-level `SELECT` / `SetOp` used `LIMIT $k` (1-based client bind slot), records `Some(k)`.
    pub limit_slot: Option<usize>,
    /// If the top-level `SELECT` used `OFFSET $k` (1-based client bind slot), records `Some(k)`.
    pub offset_slot: Option<usize>,
}

impl LoweredWireQuery {
    /// Materialize dynamic `LIMIT $k` / `OFFSET $k` values from a client Extended Query `Bind` frame
    /// onto a cloned `QueryAst` before passing to `compile_coverage_probe`.
    pub fn with_bound_limits(&self, limit: Option<i64>, offset: Option<i64>) -> QueryAst {
        let mut ast = self.ast.clone();
        let eff_limit = self.limit_slot.and(limit);
        let eff_offset = self.offset_slot.and(offset);
        if eff_limit.is_some() || eff_offset.is_some() {
            apply_limits_to_ast(&mut ast, eff_limit, eff_offset);
        }
        ast
    }
}

fn apply_limits_to_ast(ast: &mut QueryAst, limit: Option<i64>, offset: Option<i64>) {
    match ast {
        QueryAst::Select(sel) => {
            if limit.is_some() {
                sel.limit = limit;
            }
            if offset.is_some() {
                sel.offset = offset;
            }
        }
        QueryAst::SetOp(set_op) => {
            if limit.is_some() {
                set_op.limit = limit;
            }
        }
        QueryAst::With(with) => apply_limits_to_ast(&mut with.main, limit, offset),
        _ => {}
    }
}

/// Classification payload for one parsed PostgreSQL wire statement.
#[derive(Debug, Clone)]
pub enum WireStmtKind {
    /// Standard `SELECT` / `SetOp` / `WITH` / `INSERT` / `UPDATE` / `DELETE` / `MERGE`.
    Query(Box<LoweredWireQuery>),
    /// `COPY (<query>) TO STDOUT (...)` — inner `<query>` lowered for post-CopyOut shadow probing.
    CopyOutQuery(Box<LoweredWireQuery>),
    /// `COPY <table> FROM STDIN` or `COPY` to/from file/program (pass through without probing).
    CopyPassthrough { is_from_stdin: bool },
    /// Transaction control (`BEGIN`, `COMMIT`, `ROLLBACK`, `SAVEPOINT`, `RELEASE`, `ROLLBACK TO`).
    TxControl(TxControlKind),
    /// Schema-mutating DDL (`CREATE`/`ALTER`/`DROP`, `TRUNCATE`, `GRANT`/`REVOKE`, `COMMENT`).
    Ddl {
        verb: &'static str,
        /// `true` for `CREATE/DROP DATABASE`, `CREATE/DROP TABLESPACE`, `CREATE/DROP INDEX CONCURRENTLY`,
        /// `REINDEX ... CONCURRENTLY` (statements PG forbids inside a transaction block).
        non_transactional: bool,
    },
    /// Session/transaction utility (`SET [LOCAL]`, `RESET`, `SHOW`, `DISCARD`, `DEALLOCATE`, `LOCK`, ...).
    Utility {
        kind: UtilityKind,
        /// `true` for `SET [LOCAL] search_path`, `RESET search_path`, `RESET ALL`, `DISCARD ALL`.
        affects_search_path: bool,
    },
    /// A query/DML statement that could not be parsed or faithfully lowered (honest skip reason).
    Skipped { reason: ProbeSkipReason },
}

/// One top-level PostgreSQL wire statement, aligned 1-to-1 with PG `CommandComplete`.
#[derive(Debug, Clone)]
pub struct WireStmt {
    pub raw_sql: String,
    pub op_tag: Option<String>,
    pub kind: WireStmtKind,
}

impl WireStmt {
    /// Returns `true` if PostgreSQL forbids executing this statement inside an explicit `BEGIN` block
    /// (`VACUUM`, `DISCARD ALL`, `CREATE/DROP DATABASE`, `CREATE/DROP TABLESPACE`, `CONCURRENTLY` DDL).
    pub fn is_non_transactional(&self) -> bool {
        matches!(
            self.kind,
            WireStmtKind::Ddl {
                non_transactional: true,
                ..
            } | WireStmtKind::Utility {
                kind: UtilityKind::Vacuum | UtilityKind::DiscardAll,
                ..
            }
        )
    }
}

pub(crate) struct LowerCtx<'a> {
    pub(crate) client_param_oids: &'a [u32],
    pub(crate) hoisted_ctes: Vec<CteDef>,
    pub(crate) next_sub_id: usize,
    pub(crate) in_subquery_depth: usize,
    pub(crate) cte_names: Vec<String>,
    pub(crate) limit_slot: Option<usize>,
    pub(crate) offset_slot: Option<usize>,
    pub(crate) in_on_conflict_update: bool,
}

impl<'a> LowerCtx<'a> {
    pub(crate) fn new(client_param_oids: &'a [u32]) -> Self {
        Self {
            client_param_oids,
            hoisted_ctes: Vec::new(),
            next_sub_id: 0,
            in_subquery_depth: 0,
            cte_names: Vec::new(),
            limit_slot: None,
            offset_slot: None,
            in_on_conflict_update: false,
        }
    }
}

/// Split and lower a raw PostgreSQL wire SQL string (`'Q'` Simple Query or `'P'` Parse).
///
/// `client_param_oids` supplies the 0-indexed OIDs from an Extended Query `Parse` message
/// (pass `&[]` for Simple Query `'Q'`). Never panics on malformed or exotic SQL.
pub fn parse_wire_sql(raw_sql: &str, client_param_oids: &[u32]) -> Vec<WireStmt> {
    let dialect = PostgreSqlDialect {};
    let slices = split_sql_statements(raw_sql);
    let mut out = Vec::with_capacity(slices.len());
    for slice in slices {
        let kind = match Parser::parse_sql(&dialect, slice.sql) {
            Ok(stmts) if stmts.len() == 1 => classify::classify_statement(
                &stmts[0],
                slice.sql,
                slice.op_tag.as_deref(),
                client_param_oids,
            ),
            Ok(_) => WireStmtKind::Skipped {
                reason: ProbeSkipReason::ParseError("unexpected statement count".into()),
            },
            Err(err) => classify::classify_parse_fallback(slice.sql, err.to_string()),
        };
        out.push(WireStmt {
            raw_sql: slice.sql.to_owned(),
            op_tag: slice.op_tag,
            kind,
        });
    }
    out
}

pub(crate) fn finalize_lowered_query(
    ast: QueryAst,
    op_tag: Option<&str>,
    limit_slot: Option<usize>,
    offset_slot: Option<usize>,
) -> LoweredWireQuery {
    let compiled = compile_wire_query_ast(&ast, op_tag);
    let mut referenced_tables = Vec::new();
    let mut active_ctes = Vec::new();
    collect_ast_tables(&ast, &mut active_ctes, &mut referenced_tables);
    let is_pg_catalog_only =
        !referenced_tables.is_empty() && referenced_tables.iter().all(is_catalog_table);
    LoweredWireQuery {
        ast,
        canonical_sql: compiled.sql,
        shape_hash: compiled.shape_hash,
        param_types: compiled.param_types,
        params: compiled.params,
        param_slots: compiled.param_slots,
        is_pg_catalog_only,
        referenced_tables,
        limit_slot,
        offset_slot,
    }
}

fn is_catalog_table((schema, table): &(Option<String>, String)) -> bool {
    match schema.as_deref() {
        Some("pg_catalog" | "information_schema") => true,
        None => table.starts_with("pg_"),
        Some(_) => false,
    }
}

fn push_phys_table(
    schema: &Option<String>,
    table: &str,
    is_cte_ref: bool,
    active_ctes: &[String],
    out: &mut Vec<(Option<String>, String)>,
) {
    if table.is_empty() || is_cte_ref {
        return;
    }
    if schema.is_none() && active_ctes.iter().any(|c| c == table) {
        return;
    }
    let key = (schema.clone(), table.to_owned());
    if !out.contains(&key) {
        out.push(key);
    }
}

fn collect_from_tables(
    tables: &[FromTable],
    active_ctes: &[String],
    out: &mut Vec<(Option<String>, String)>,
) {
    for t in tables {
        push_phys_table(&t.schema, &t.table, t.is_cte_ref, active_ctes, out);
    }
}

fn collect_ast_tables(
    ast: &QueryAst,
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    match ast {
        QueryAst::Select(sel) => collect_select_tables(sel, active_ctes, out),
        QueryAst::SetOp(so) => {
            collect_ast_tables(&so.left, active_ctes, out);
            collect_ast_tables(&so.right, active_ctes, out);
        }
        QueryAst::With(with) => {
            let prev = active_ctes.len();
            for cte in &with.ctes {
                if cte.recursive {
                    active_ctes.push(cte.name.clone());
                }
                collect_ast_tables(&cte.base, active_ctes, out);
                if let Some((_, step)) = &cte.recursive_step {
                    collect_ast_tables(step, active_ctes, out);
                }
                if !cte.recursive {
                    active_ctes.push(cte.name.clone());
                }
            }
            collect_ast_tables(&with.main, active_ctes, out);
            active_ctes.truncate(prev);
        }
        QueryAst::Insert(ins) => {
            push_phys_table(&ins.schema, &ins.table, false, active_ctes, out);
            for v in &ins.values {
                if let pgdorm_compiler::ast::InsertValue::Expr(e) = v {
                    collect_expr_tables(e, active_ctes, out);
                }
            }
            collect_on_conflict_tables(ins.on_conflict.as_ref(), active_ctes, out);
            collect_returning_tables(&ins.returning, active_ctes, out);
        }
        QueryAst::InsertMany(ins) => {
            push_phys_table(&ins.schema, &ins.table, false, active_ctes, out);
            collect_on_conflict_tables(ins.on_conflict.as_ref(), active_ctes, out);
            collect_returning_tables(&ins.returning, active_ctes, out);
        }
        QueryAst::InsertFromSelect(ins) => {
            push_phys_table(&ins.schema, &ins.table, false, active_ctes, out);
            collect_ast_tables(&ins.source, active_ctes, out);
            collect_on_conflict_tables(ins.on_conflict.as_ref(), active_ctes, out);
            collect_returning_tables(&ins.returning, active_ctes, out);
        }
        QueryAst::Update(upd) => {
            push_phys_table(&upd.schema, &upd.table, false, active_ctes, out);
            collect_from_tables(&upd.from, active_ctes, out);
            for (_, v) in &upd.sets {
                if let UpdateValue::Expr(e) = v {
                    collect_expr_tables(e, active_ctes, out);
                }
            }
            if let Some(f) = &upd.filter {
                collect_expr_tables(f, active_ctes, out);
            }
            collect_returning_tables(&upd.returning, active_ctes, out);
        }
        QueryAst::Delete(del) => {
            push_phys_table(&del.schema, &del.table, false, active_ctes, out);
            collect_from_tables(&del.using, active_ctes, out);
            if let Some(f) = &del.filter {
                collect_expr_tables(f, active_ctes, out);
            }
            collect_returning_tables(&del.returning, active_ctes, out);
        }
        QueryAst::Merge(m) => collect_merge_tables(m, active_ctes, out),
        QueryAst::LateralJsonb(lat) => {
            push_phys_table(
                &lat.parent_schema,
                &lat.parent_table,
                false,
                active_ctes,
                out,
            );
            push_phys_table(&lat.child_schema, &lat.child_table, false, active_ctes, out);
        }
    }
}

fn collect_merge_tables(
    m: &pgdorm_compiler::ast::MergeStmt,
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    push_phys_table(&m.target_schema, &m.target_table, false, active_ctes, out);
    match &m.source {
        MergeSource::Table { schema, table, .. } => {
            push_phys_table(schema, table, false, active_ctes, out);
        }
        MergeSource::Select(sel) => collect_select_tables(sel, active_ctes, out),
        MergeSource::Unnest { .. } => {}
    }
    if let Some(tf) = &m.target_filter {
        collect_expr_tables(tf, active_ctes, out);
    }
    for clause in &m.clauses {
        if let Some(cond) = &clause.condition {
            collect_expr_tables(cond, active_ctes, out);
        }
        let vals = match &clause.action {
            MergeAction::Update { sets } => sets.as_slice(),
            MergeAction::Insert { columns } => columns.as_slice(),
            MergeAction::Delete | MergeAction::DoNothing => &[],
        };
        for (_, mv) in vals {
            if let MergeValue::Expr(e) = mv {
                collect_expr_tables(e, active_ctes, out);
            }
        }
    }
}

fn collect_select_tables(
    sel: &SelectStmt,
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    if sel.unnest_from.is_none() {
        push_phys_table(&sel.schema, &sel.table, sel.is_cte_ref, active_ctes, out);
    }
    for j in &sel.joins {
        if let Some(lat) = &j.lateral_subquery {
            collect_ast_tables(lat, active_ctes, out);
        } else if j.unnest.is_none() {
            push_phys_table(&j.schema, &j.table, false, active_ctes, out);
        }
        if let JoinCondition::OnExpr(e) = &j.condition {
            collect_expr_tables(e, active_ctes, out);
        }
        if let Some(ef) = &j.extra_filter {
            collect_expr_tables(ef, active_ctes, out);
        }
    }
    for item in &sel.items {
        match item {
            SelectItem::Column(_) => {}
            SelectItem::Expr { expr, .. } => collect_expr_tables(expr, active_ctes, out),
            SelectItem::Distinct(es) => {
                for e in es {
                    collect_expr_tables(e, active_ctes, out);
                }
            }
        }
    }
    for e in [&sel.filter, &sel.having, &sel.qualify]
        .into_iter()
        .flatten()
    {
        collect_expr_tables(e, active_ctes, out);
    }
    for gb in &sel.group_by {
        match gb {
            GroupByItem::Expr(e) => collect_expr_tables(e, active_ctes, out),
            GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
                for e in es {
                    collect_expr_tables(e, active_ctes, out);
                }
            }
            GroupByItem::GroupingSets(sets) => {
                for s in sets {
                    for e in s {
                        collect_expr_tables(e, active_ctes, out);
                    }
                }
            }
        }
    }
    collect_order_by_tables(&sel.order_by, active_ctes, out);
}

fn collect_on_conflict_tables(
    oc: Option<&OnConflict>,
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    if let Some(OnConflict {
        action: OnConflictAction::DoUpdate { sets, where_clause },
        ..
    }) = oc
    {
        for (_, v) in sets {
            if let UpdateValue::Expr(e) = v {
                collect_expr_tables(e, active_ctes, out);
            }
        }
        if let Some(w) = where_clause {
            collect_expr_tables(w, active_ctes, out);
        }
    }
}

fn collect_returning_tables(
    items: &[ReturningItem],
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    for item in items {
        if let ReturningItem::Expr { expr, .. } = item {
            collect_expr_tables(expr, active_ctes, out);
        }
    }
}

fn collect_order_by_tables(
    items: &[OrderBy],
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    for ob in items {
        if let Some(e) = &ob.expr {
            collect_expr_tables(e, active_ctes, out);
        }
    }
}

fn collect_expr_tables(
    expr: &Expr,
    active_ctes: &mut Vec<String>,
    out: &mut Vec<(Option<String>, String)>,
) {
    match expr {
        Expr::Exists { subquery, .. } | Expr::ScalarSubquery(subquery) => {
            collect_select_tables(subquery, active_ctes, out);
        }
        Expr::InSubquery { expr, subquery, .. } => {
            collect_expr_tables(expr, active_ctes, out);
            collect_select_tables(subquery, active_ctes, out);
        }
        Expr::Binary { left, right, .. } => {
            collect_expr_tables(left, active_ctes, out);
            collect_expr_tables(right, active_ctes, out);
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            collect_expr_tables(expr, active_ctes, out);
            collect_expr_tables(low, active_ctes, out);
            collect_expr_tables(high, active_ctes, out);
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            collect_expr_tables(expr, active_ctes, out);
            collect_expr_tables(pattern, active_ctes, out);
            collect_expr_tables(escape, active_ctes, out);
        }
        Expr::Case { whens, else_expr } => {
            for (c, r) in whens {
                collect_expr_tables(c, active_ctes, out);
                collect_expr_tables(r, active_ctes, out);
            }
            if let Some(el) = else_expr {
                collect_expr_tables(el, active_ctes, out);
            }
        }
        Expr::InList { expr, list, .. } => {
            collect_expr_tables(expr, active_ctes, out);
            for item in list {
                collect_expr_tables(item, active_ctes, out);
            }
        }
        Expr::Func(f) => {
            for a in &f.args {
                collect_expr_tables(a, active_ctes, out);
            }
            if let Some(fl) = &f.filter {
                collect_expr_tables(fl, active_ctes, out);
            }
            if let Some(win) = &f.over {
                for p in &win.partition_by {
                    collect_expr_tables(p, active_ctes, out);
                }
                collect_order_by_tables(&win.order_by, active_ctes, out);
            }
        }
        Expr::AtTimeZone { expr, tz } => {
            collect_expr_tables(expr, active_ctes, out);
            collect_expr_tables(tz, active_ctes, out);
        }
        Expr::Tuple(items) => {
            for item in items {
                collect_expr_tables(item, active_ctes, out);
            }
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
        | Expr::Extract { source: expr, .. } => collect_expr_tables(expr, active_ctes, out),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Null
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::Excluded(_)
        | Expr::TableRow(_) => {}
    }
}
