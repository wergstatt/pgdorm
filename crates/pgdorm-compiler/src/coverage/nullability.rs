//! Static 3-valued nullability analysis (`expr_can_be_null`) for pruning impossible `unknown` branches.

use std::collections::{HashMap, HashSet};

use crate::ast::{BinOp, Expr, GroupByItem, JoinKind, SelectStmt};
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
    /// Columns made nullable by `ROLLUP` / `CUBE` / `GROUPING SETS` in post-`GROUP BY` stages.
    pub nullable_group_cols: HashSet<String>,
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
            nullable_group_cols: HashSet::new(),
        }
    }

    pub fn from_select(stmt: &SelectStmt, schema: &'a SchemaNullability) -> Self {
        Self::from_select_joins(stmt, stmt.joins.len(), schema)
    }

    pub fn from_select_joins(
        stmt: &SelectStmt,
        join_count: usize,
        schema: &'a SchemaNullability,
    ) -> Self {
        let mut env = Self {
            schema,
            alias_to_table: HashMap::new(),
            default_table: None,
            default_rel: None,
            nullable_relations: HashSet::new(),
            nullable_group_cols: HashSet::new(),
        };
        let mut seen_relations: Vec<String> = Vec::new();
        if !stmt.table.is_empty() && stmt.unnest_from.is_none() {
            let entry = (stmt.schema.clone(), stmt.table.clone());
            let base_rel = stmt
                .table_alias
                .as_deref()
                .unwrap_or(&stmt.table)
                .to_owned();
            env.alias_to_table.insert(base_rel.clone(), entry.clone());
            seen_relations.push(base_rel.clone());
            env.default_rel = Some(base_rel);
            env.default_table = Some(entry);
        }
        for j in stmt.joins.iter().take(join_count) {
            let rel_name = j.alias.as_deref().unwrap_or(&j.table).to_owned();
            if j.lateral_subquery.is_none() && j.unnest.is_none() && !j.table.is_empty() {
                let entry = (j.schema.clone(), j.table.clone());
                env.alias_to_table.insert(rel_name.clone(), entry);
            }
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

    pub fn with_grouping_nulls(&self, group_by: &[GroupByItem]) -> Self {
        let mut next = Self {
            schema: self.schema,
            alias_to_table: self.alias_to_table.clone(),
            default_table: self.default_table.clone(),
            default_rel: self.default_rel.clone(),
            nullable_relations: self.nullable_relations.clone(),
            nullable_group_cols: self.nullable_group_cols.clone(),
        };
        let mut always_present: HashSet<String> = HashSet::new();
        let mut maybe_null: HashSet<String> = HashSet::new();
        for item in group_by {
            match item {
                GroupByItem::Expr(e) => {
                    collect_col_names(std::slice::from_ref(e), &mut always_present);
                }
                GroupByItem::Rollup(es) | GroupByItem::Cube(es) => {
                    collect_col_names(es, &mut maybe_null);
                }
                GroupByItem::GroupingSets(sets) => {
                    collect_grouping_set_nulls(sets, &mut always_present, &mut maybe_null);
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

    pub fn is_column_nullable(&self, table: Option<&str>, name: &str) -> bool {
        if self.nullable_group_cols.contains(name) {
            return true;
        }
        match table {
            Some(t) => {
                if self.nullable_relations.contains(t) {
                    return true;
                }
                match self.alias_to_table.get(t) {
                    Some((sch, phys)) => !self.schema.is_col_not_null(sch.as_deref(), phys, name),
                    None => !self.schema.is_col_not_null(None, t, name),
                }
            }
            None => match &self.default_table {
                Some((sch, phys)) => {
                    let rel = self.default_rel.as_deref().unwrap_or(phys.as_str());
                    if self.nullable_relations.contains(rel) {
                        return true;
                    }
                    !self.schema.is_col_not_null(sch.as_deref(), phys, name)
                }
                None => true,
            },
        }
    }
}

fn collect_grouping_set_nulls(
    sets: &[Vec<Expr>],
    always_present: &mut HashSet<String>,
    maybe_null: &mut HashSet<String>,
) {
    if sets.is_empty() {
        return;
    }
    let per_set: Vec<HashSet<String>> = sets
        .iter()
        .map(|set| {
            let mut cols = HashSet::new();
            collect_col_names(set, &mut cols);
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

fn collect_col_names(exprs: &[Expr], out: &mut HashSet<String>) {
    for e in exprs {
        if let Expr::Column { name, .. } = e {
            out.insert(name.clone());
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
        | Expr::TableRow(_) => false,

        Expr::Column { table, name } => env.is_column_nullable(table.as_deref(), name),
        Expr::Excluded(name) => env.is_column_nullable(None, name),

        Expr::Binary { left, op, right } => match op {
            BinOp::IsDistinctFrom | BinOp::IsNotDistinctFrom => false,
            BinOp::JsonGet | BinOp::JsonText | BinOp::JsonPath | BinOp::JsonPathText => true,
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

        Expr::Case { whens, else_expr } => {
            else_expr
                .as_deref()
                .is_none_or(|el| expr_can_be_null(el, env))
                || whens.iter().any(|(_, res)| expr_can_be_null(res, env))
        }

        Expr::InSubquery { .. } | Expr::ScalarSubquery(_) => true,

        Expr::AtTimeZone { expr, tz } => expr_can_be_null(expr, env) || expr_can_be_null(tz, env),

        Expr::Collate { expr, .. }
        | Expr::Not(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. } => expr_can_be_null(expr, env),

        Expr::Tuple(items) => items.iter().any(|e| expr_can_be_null(e, env)),

        Expr::Func(f) => func_can_be_null(f.name.as_str(), &f.args, env),
    }
}

fn func_can_be_null(raw_name: &str, args: &[Expr], env: &NullabilityEnv<'_>) -> bool {
    let lower = raw_name.to_ascii_lowercase();
    let base = lower.strip_prefix("pg_catalog.").unwrap_or(&lower);
    match base {
        // Always non-null built-ins.
        "count"
        | "row_number"
        | "rank"
        | "dense_rank"
        | "ntile"
        | "cume_dist"
        | "percent_rank"
        | "grouping"
        | "now"
        | "current_date"
        | "current_timestamp"
        | "transaction_timestamp"
        | "current_database"
        | "current_user"
        | "num_nulls"
        | "num_nonnulls"
        | "concat" => false,

        // `concat_ws(sep, ...)` returns NULL iff the separator argument can be NULL.
        "concat_ws" => args.first().is_none_or(|sep| expr_can_be_null(sep, env)),

        // COALESCE is non-null iff any argument is provably non-null.
        "coalesce" => args.iter().all(|a| expr_can_be_null(a, env)),

        // Functions that can return NULL even on non-null inputs.
        "nullif"
        | "sum"
        | "avg"
        | "min"
        | "max"
        | "bool_and"
        | "bool_or"
        | "every"
        | "bit_and"
        | "bit_or"
        | "bit_xor"
        | "array_agg"
        | "string_agg"
        | "json_agg"
        | "jsonb_agg"
        | "json_object_agg"
        | "jsonb_object_agg"
        | "lag"
        | "lead"
        | "first_value"
        | "last_value"
        | "nth_value"
        | "stddev"
        | "stddev_pop"
        | "stddev_samp"
        | "variance"
        | "var_pop"
        | "var_samp"
        | "percentile_cont"
        | "percentile_disc"
        | "mode"
        | "to_regclass"
        | "to_regtype"
        | "obj_description"
        | "col_description"
        | "shobj_description"
        | "pg_get_expr"
        | "pg_get_serial_sequence"
        | "regexp_match"
        | "regexp_substr"
        | "array_position"
        | "json_extract_path"
        | "jsonb_extract_path"
        | "json_extract_path_text"
        | "jsonb_extract_path_text"
        | "jsonb_path_query_first" => true,

        // Strict scalar built-ins: nullable iff any argument is nullable.
        _ => args.iter().any(|a| expr_can_be_null(a, env)),
    }
}
