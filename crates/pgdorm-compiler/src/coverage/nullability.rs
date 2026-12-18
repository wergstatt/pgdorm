//! Static 3-valued nullability analysis (`expr_can_be_null`) for pruning impossible `unknown` branches.

use std::collections::{HashMap, HashSet};

use crate::ast::{BinOp, Expr, FromSource, GroupByItem, JoinClause, JoinKind, SelectStmt};
use crate::coverage::builtins::{lookup_builtin, NullabilityRule};
use crate::coverage::types::SchemaNullability;

/// Query-scoped nullability context derived strictly from AST structure and `SchemaNullability`.
///
/// Value-invariant by construction: NEVER inspects runtime `Value::Null` on `Expr::Param`.
pub struct NullabilityEnv<'a> {
    pub schema: &'a SchemaNullability,
    /// Table alias or bare table name -> `(optional_schema, physical_table_name)`.
    pub alias_to_table: HashMap<String, (Option<String>, String)>,
    /// Unqualified column fallback relation.
    pub default_table: Option<(Option<String>, String)>,
    /// Exposed relation name (alias or bare table) for `default_table`.
    pub default_rel: Option<String>,
    /// Relations on the nullable side of an outer join (`LEFT` / `RIGHT` / `FULL`).
    pub nullable_relations: HashSet<String>,
    /// Non-physical relations (CTEs, `LATERAL` subqueries, `UNNEST` sources) whose alias
    /// must never fall back to a same-named physical table in `SchemaNullability`.
    pub shadowed_relations: HashSet<String>,
    /// CTE relation alias -> underlying CTE name for looking up projected CTE NOT NULL columns.
    pub cte_aliases: HashMap<String, String>,
    /// Columns made nullable by `ROLLUP` / `CUBE` / `GROUPING SETS` in post-`GROUP BY` stages,
    /// keyed by `(normalized_table_qualifier, column_name)`.
    pub nullable_group_cols: HashSet<(Option<String>, String)>,
    /// Non-column `GROUP BY` expressions that are atomic in post-`GROUP BY` stages.
    pub group_by_exprs: Vec<Expr>,
}

impl<'a> NullabilityEnv<'a> {
    pub fn for_table(
        schema: &'a SchemaNullability,
        table_schema: Option<&str>,
        table: &str,
        alias: Option<&str>,
    ) -> Self {
        let mut alias_to_table = HashMap::new();
        let entry = (table_schema.map(str::to_owned), table.to_owned());
        alias_to_table.insert(table.to_owned(), entry.clone());
        if let Some(a) = alias {
            alias_to_table.insert(a.to_owned(), entry.clone());
        }
        Self {
            schema,
            alias_to_table,
            default_table: Some(entry),
            default_rel: Some(alias.unwrap_or(table).to_owned()),
            nullable_relations: HashSet::new(),
            shadowed_relations: HashSet::new(),
            cte_aliases: HashMap::new(),
            nullable_group_cols: HashSet::new(),
            group_by_exprs: Vec::new(),
        }
    }

    pub fn from_select(stmt: &SelectStmt, schema: &'a SchemaNullability) -> Self {
        Self::from_select_with_ctes(stmt, schema, &[])
    }

    pub fn from_select_with_ctes(
        stmt: &SelectStmt,
        schema: &'a SchemaNullability,
        cte_names: &[String],
    ) -> Self {
        Self::from_select_joins_with_ctes(stmt, stmt.joins.len(), schema, cte_names)
    }

    pub fn from_select_joins(
        stmt: &SelectStmt,
        join_count: usize,
        schema: &'a SchemaNullability,
    ) -> Self {
        Self::from_select_joins_with_ctes(stmt, join_count, schema, &[])
    }

    pub fn from_select_joins_with_ctes(
        stmt: &SelectStmt,
        join_count: usize,
        schema: &'a SchemaNullability,
        cte_names: &[String],
    ) -> Self {
        let mut env = Self {
            schema,
            alias_to_table: HashMap::new(),
            default_table: None,
            default_rel: None,
            nullable_relations: HashSet::new(),
            shadowed_relations: HashSet::new(),
            cte_aliases: HashMap::new(),
            nullable_group_cols: HashSet::new(),
            group_by_exprs: Vec::new(),
        };
        let mut seen_relations: Vec<String> = Vec::new();
        if let Some(u) = &stmt.unnest_from {
            env.shadowed_relations.insert(u.alias.clone());
            seen_relations.push(u.alias.clone());
            env.default_rel = Some(u.alias.clone());
        } else if let Some(FromSource::Function { alias, .. }) = &stmt.from_source {
            env.shadowed_relations.insert(alias.clone());
            seen_relations.push(alias.clone());
            env.default_rel = Some(alias.clone());
        } else if !stmt.table.is_empty() {
            let base_rel = stmt
                .table_alias
                .as_deref()
                .unwrap_or(&stmt.table)
                .to_owned();
            if stmt.is_cte_ref || is_cte_relation(stmt.schema.as_deref(), &stmt.table, cte_names) {
                env.shadowed_relations.insert(base_rel.clone());
                env.cte_aliases.insert(base_rel.clone(), stmt.table.clone());
            } else {
                let entry = (stmt.schema.clone(), stmt.table.clone());
                env.alias_to_table.insert(base_rel.clone(), entry.clone());
                env.default_table = Some(entry);
            }
            seen_relations.push(base_rel.clone());
            env.default_rel = Some(base_rel);
        }
        for j in stmt.joins.iter().take(join_count) {
            let rel_name = env.register_join_target(j, cte_names);
            match j.kind {
                JoinKind::Left => {
                    env.nullable_relations.insert(rel_name.clone());
                }
                JoinKind::Right => {
                    for prev in &seen_relations {
                        env.nullable_relations.insert(prev.clone());
                    }
                }
                JoinKind::Full => {
                    for prev in &seen_relations {
                        env.nullable_relations.insert(prev.clone());
                    }
                    env.nullable_relations.insert(rel_name.clone());
                }
                JoinKind::Inner | JoinKind::Cross => {}
            }
            seen_relations.push(rel_name);
        }
        env
    }

    pub fn register_join_target(&mut self, j: &JoinClause, cte_names: &[String]) -> String {
        let rel_name = if let Some(u) = &j.unnest {
            j.alias.as_deref().unwrap_or(&u.alias).to_owned()
        } else {
            j.alias.as_deref().unwrap_or(&j.table).to_owned()
        };
        if j.lateral_subquery.is_some() || j.unnest.is_some() {
            self.shadowed_relations.insert(rel_name.clone());
        } else if is_cte_relation(j.schema.as_deref(), &j.table, cte_names) {
            self.shadowed_relations.insert(rel_name.clone());
            self.cte_aliases.insert(rel_name.clone(), j.table.clone());
        } else if !j.table.is_empty() {
            let entry = (j.schema.clone(), j.table.clone());
            self.alias_to_table.insert(rel_name.clone(), entry);
        }
        rel_name
    }

    pub fn with_grouping_nulls(&self, group_by: &[GroupByItem]) -> Self {
        let mut next = Self {
            schema: self.schema,
            alias_to_table: self.alias_to_table.clone(),
            default_table: self.default_table.clone(),
            default_rel: self.default_rel.clone(),
            nullable_relations: self.nullable_relations.clone(),
            shadowed_relations: self.shadowed_relations.clone(),
            cte_aliases: self.cte_aliases.clone(),
            nullable_group_cols: self.nullable_group_cols.clone(),
            group_by_exprs: self.group_by_exprs.clone(),
        };
        let default_rel = self.default_rel.as_deref();
        let mut always_present: HashSet<(Option<String>, String)> = HashSet::new();
        let mut maybe_null: HashSet<(Option<String>, String)> = HashSet::new();
        for item in group_by {
            match item {
                GroupByItem::Expr(e) => {
                    collect_col_keys(std::slice::from_ref(e), default_rel, &mut always_present);
                    collect_non_col_exprs(std::slice::from_ref(e), &mut next.group_by_exprs);
                }
                GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
                    collect_col_keys(es, default_rel, &mut maybe_null);
                    collect_non_col_exprs(es, &mut next.group_by_exprs);
                }
                GroupByItem::GroupingSets(sets) => {
                    collect_grouping_set_nulls(
                        sets,
                        default_rel,
                        &mut always_present,
                        &mut maybe_null,
                    );
                    for set in sets {
                        collect_non_col_exprs(set, &mut next.group_by_exprs);
                    }
                }
            }
        }
        for col in maybe_null {
            if !always_present.contains(&col) {
                next.nullable_group_cols.insert(col);
            }
        }
        next
    }

    pub fn with_outer_scope(mut self, outer: &NullabilityEnv<'_>) -> Self {
        let mut inner_own: HashSet<String> = self.alias_to_table.keys().cloned().collect();
        inner_own.extend(self.shadowed_relations.iter().cloned());
        for (alias, entry) in &outer.alias_to_table {
            if !inner_own.contains(alias) {
                self.alias_to_table.insert(alias.clone(), entry.clone());
            }
        }
        for rel in &outer.shadowed_relations {
            if !inner_own.contains(rel) {
                self.shadowed_relations.insert(rel.clone());
            }
        }
        for (alias, cte_name) in &outer.cte_aliases {
            if !inner_own.contains(alias) {
                self.cte_aliases.insert(alias.clone(), cte_name.clone());
            }
        }
        for rel in &outer.nullable_relations {
            if !inner_own.contains(rel) {
                self.nullable_relations.insert(rel.clone());
            }
        }
        for (rel, col) in &outer.nullable_group_cols {
            if rel.as_deref().is_some_and(|r| !inner_own.contains(r)) {
                self.nullable_group_cols.insert((rel.clone(), col.clone()));
            }
        }
        self
    }

    pub fn is_group_by_expr(&self, expr: &Expr) -> bool {
        let peeled = expr.peel();
        self.group_by_exprs.iter().any(|ge| ge.peel() == peeled)
    }

    pub fn is_column_nullable(&self, table: Option<&str>, name: &str) -> bool {
        let group_key = (
            table
                .map(str::to_owned)
                .or_else(|| self.default_rel.clone()),
            name.to_owned(),
        );
        if self.nullable_group_cols.contains(&group_key) {
            return true;
        }
        let is_pg_sys_col = matches!(name, "ctid" | "xmin" | "xmax" | "tableoid");
        match table {
            Some(t) => {
                if self.nullable_relations.contains(t) {
                    return true;
                }
                if let Some(cte_name) = self.cte_aliases.get(t) {
                    return !self.schema.is_cte_col_not_null(cte_name, name);
                }
                if self.shadowed_relations.contains(t) {
                    return true;
                }
                if is_pg_sys_col {
                    return false;
                }
                match self.alias_to_table.get(t) {
                    Some((sch, phys)) => !self.schema.is_col_not_null(sch.as_deref(), phys, name),
                    None => !self.schema.is_col_not_null(None, t, name),
                }
            }
            None => {
                if let Some(rel) = self.default_rel.as_deref() {
                    if self.nullable_relations.contains(rel) {
                        return true;
                    }
                    if let Some(cte_name) = self.cte_aliases.get(rel) {
                        return !self.schema.is_cte_col_not_null(cte_name, name);
                    }
                }
                match &self.default_table {
                    Some((sch, phys)) => {
                        if is_pg_sys_col {
                            return false;
                        }
                        !self.schema.is_col_not_null(sch.as_deref(), phys, name)
                    }
                    None => true,
                }
            }
        }
    }

    pub fn is_column_range(&self, table: Option<&str>, name: &str) -> bool {
        match table {
            Some(t) if self.shadowed_relations.contains(t) => false,
            Some(t) => match self.alias_to_table.get(t) {
                Some((sch, phys)) => self.schema.is_col_range(sch.as_deref(), phys, name),
                None => self.schema.is_col_range(None, t, name),
            },
            None => self
                .default_table
                .as_ref()
                .is_some_and(|(sch, phys)| self.schema.is_col_range(sch.as_deref(), phys, name)),
        }
    }
}

fn collect_non_col_exprs(exprs: &[Expr], out: &mut Vec<Expr>) {
    for e in exprs {
        let peeled = e.peel();
        if !matches!(peeled, Expr::Column { .. }) && !out.iter().any(|p| p.peel() == peeled) {
            out.push(peeled.clone());
        }
    }
}

fn collect_grouping_set_nulls(
    sets: &[Vec<Expr>],
    default_rel: Option<&str>,
    always_present: &mut HashSet<(Option<String>, String)>,
    maybe_null: &mut HashSet<(Option<String>, String)>,
) {
    if sets.is_empty() {
        return;
    }
    let per_set: Vec<HashSet<(Option<String>, String)>> = sets
        .iter()
        .map(|set| {
            let mut cols = HashSet::new();
            collect_col_keys(set, default_rel, &mut cols);
            cols
        })
        .collect();
    let mut all_cols = HashSet::new();
    for cols in &per_set {
        all_cols.extend(cols.iter().cloned());
    }
    for col in all_cols {
        if per_set.iter().all(|s| s.contains(&col)) {
            always_present.insert(col);
        } else {
            maybe_null.insert(col);
        }
    }
}

fn collect_col_keys(
    exprs: &[Expr],
    default_rel: Option<&str>,
    out: &mut HashSet<(Option<String>, String)>,
) {
    for e in exprs {
        if let Expr::Column { table, name } = e.peel() {
            let norm_table = table.as_deref().or(default_rel).map(str::to_owned);
            out.insert((norm_table, name.clone()));
        }
    }
}

/// Returns `true` if `expr` can statically evaluate to SQL `NULL` (requiring an `unknown` outcome).
///
/// Strictly value-invariant: `Param` and `ParamSlot` always return `false`.
pub fn expr_can_be_null(expr: &Expr, env: &NullabilityEnv<'_>) -> bool {
    match expr {
        // Always 2-valued predicates (never NULL).
        Expr::IsNull(_)
        | Expr::IsNotNull(_)
        | Expr::IsBool { .. }
        | Expr::Exists { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Star
        | Expr::QualifiedStar(_)
        | Expr::TableRow(_)
        | Expr::Currval { .. } => false,

        Expr::Null => true,

        Expr::Column { table, name } => env.is_column_nullable(table.as_deref(), name),
        Expr::Excluded(name) => env.is_column_nullable(None, name),

        Expr::Binary { left, op, right } => match op {
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => false,
            BinOp::JsonGet | BinOp::JsonGetText => true,
            _ => expr_can_be_null(left, env) || expr_can_be_null(right, env),
        },

        Expr::EqAny { expr, .. } | Expr::EqAnySlot { expr, .. } | Expr::NeAll { expr, .. } => {
            expr_can_be_null(expr, env)
        }

        Expr::Between {
            expr, low, high, ..
        } => {
            expr_can_be_null(expr, env) || expr_can_be_null(low, env) || expr_can_be_null(high, env)
        }

        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            expr_can_be_null(expr, env)
                || expr_can_be_null(pattern, env)
                || expr_can_be_null(escape, env)
        }

        Expr::Case { whens, else_expr } => {
            else_expr
                .as_deref()
                .is_none_or(|el| expr_can_be_null(el, env))
                || whens.iter().any(|(_, res)| expr_can_be_null(res, env))
        }

        Expr::InSubquery { .. } | Expr::ScalarSubquery(_) => true,

        Expr::AtTimeZone { expr, tz } => expr_can_be_null(expr, env) || expr_can_be_null(tz, env),

        Expr::InList { expr, list, .. } => {
            expr_can_be_null(expr, env) || list.iter().any(|e| expr_can_be_null(e, env))
        }

        Expr::Collate { expr, .. }
        | Expr::Not(expr)
        | Expr::UnaryMinus(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. }
        | Expr::Annotated { expr, .. } => expr_can_be_null(expr, env),

        Expr::Tuple(items) => items.iter().any(|e| expr_can_be_null(e, env)),

        Expr::Func(f) => func_can_be_null(f.name.as_str(), &f.args, env),
    }
}

fn func_can_be_null(raw_name: &str, args: &[Expr], env: &NullabilityEnv<'_>) -> bool {
    if let Some(meta) = lookup_builtin(raw_name) {
        if matches!(meta.name, "lower" | "upper") && args.len() == 1 && is_range_expr(&args[0], env)
        {
            return true;
        }
        return match meta.nullability {
            NullabilityRule::NeverNull => false,
            NullabilityRule::AlwaysCanBeNull => true,
            NullabilityRule::AllArgsNullable => args.iter().all(|a| expr_can_be_null(a, env)),
            NullabilityRule::FirstArgNullable => {
                args.first().is_none_or(|a| expr_can_be_null(a, env))
            }
            NullabilityRule::Strict => args.iter().any(|a| expr_can_be_null(a, env)),
        };
    }
    // Unknown functions default to strict arg nullability (rejected by volatility.rs anyway).
    args.iter().any(|a| expr_can_be_null(a, env))
}

pub fn is_cte_relation(schema: Option<&str>, table: &str, cte_names: &[String]) -> bool {
    schema.is_none() && cte_names.iter().any(|c| c == table)
}

fn is_range_pg_type(pg_type: &pgdorm_ir::PgType) -> bool {
    match pg_type {
        pgdorm_ir::PgType::Range(_) => true,
        pgdorm_ir::PgType::Custom(name) => {
            let lower = name.to_ascii_lowercase();
            let base = lower.rsplit('.').next().unwrap_or(&lower);
            matches!(
                base,
                "int4multirange"
                    | "int8multirange"
                    | "nummultirange"
                    | "datemultirange"
                    | "tsmultirange"
                    | "tstzmultirange"
            )
        }
        _ => false,
    }
}

fn is_range_expr(expr: &Expr, env: &NullabilityEnv<'_>) -> bool {
    match expr.peel() {
        Expr::Column { table, name } => env.is_column_range(table.as_deref(), name),
        Expr::Excluded(name) => env.is_column_range(None, name),
        Expr::Cast { pg_type, .. }
        | Expr::Param { pg_type, .. }
        | Expr::ParamSlot { pg_type, .. } => is_range_pg_type(pg_type),
        Expr::Func(f) => {
            let lower = f.name.as_str().to_ascii_lowercase();
            let base = lower.strip_prefix("pg_catalog.").unwrap_or(&lower);
            matches!(
                base,
                "int4range"
                    | "int8range"
                    | "numrange"
                    | "daterange"
                    | "tsrange"
                    | "tstzrange"
                    | "int4multirange"
                    | "int8multirange"
                    | "nummultirange"
                    | "datemultirange"
                    | "tsmultirange"
                    | "tstzmultirange"
                    | "multirange"
                    | "range_merge"
            )
        }
        _ => false,
    }
}
