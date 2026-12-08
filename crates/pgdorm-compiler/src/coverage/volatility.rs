//! Side-effect and volatility safety gate for structural SQL coverage probes.

use crate::ast::{
    DeleteStmt, Expr, GroupByItem, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue,
    JoinClause, JoinCondition, MergeAction, MergeReturningItem, MergeSource, MergeStmt, MergeValue,
    OnConflict, OnConflictAction, OrderBy, ReturningItem, RowLockWait, SelectItem, SelectStmt,
    UpdateStmt, UpdateValue,
};
use crate::compose::{LateralJsonbStmt, QueryAst, SetOpStmt, WithStmt};
use crate::coverage::types::{ProbeSkipReason, SchemaNullability};

/// Curated, strictly sorted allow-list of side-effect-free PostgreSQL built-in functions
/// (`IMMUTABLE` or transaction-snapshot `STABLE`, including read-only `pg_catalog` inspectors).
///
/// Side-effecting or non-deterministic functions (`random`, `nextval`, `setval`, `currval`,
/// `uuidv4`, `uuidv7`, `gen_random_uuid`, `clock_timestamp`, `set_config`, `pg_notify`,
/// `pg_advisory_*`, `pg_try_advisory_*`, `pg_terminate_backend`, `pg_cancel_backend`, `pg_sleep`)
/// are deliberately excluded so they are marked `unprobeable`.
const SAFE_BUILTIN_FUNCS: &[&str] = &[
    "abbrev",
    "abs",
    "acos",
    "acosh",
    "age",
    "array_agg",
    "array_append",
    "array_cat",
    "array_dims",
    "array_fill",
    "array_length",
    "array_lower",
    "array_ndims",
    "array_position",
    "array_positions",
    "array_prepend",
    "array_remove",
    "array_replace",
    "array_to_json",
    "array_to_string",
    "array_to_tsvector",
    "array_upper",
    "ascii",
    "asin",
    "asinh",
    "atan",
    "atan2",
    "atanh",
    "avg",
    "bit_and",
    "bit_length",
    "bit_or",
    "bit_xor",
    "bool_and",
    "bool_or",
    "broadcast",
    "btrim",
    "cardinality",
    "cbrt",
    "ceil",
    "ceiling",
    "char_length",
    "character_length",
    "chr",
    "coalesce",
    "col_description",
    "concat",
    "concat_ws",
    "convert_from",
    "convert_to",
    "corr",
    "cos",
    "cosh",
    "count",
    "covar_pop",
    "covar_samp",
    "cume_dist",
    "current_database",
    "current_date",
    "current_schema",
    "current_schemas",
    "current_setting",
    "current_time",
    "current_timestamp",
    "current_user",
    "date_add",
    "date_bin",
    "date_part",
    "date_subtract",
    "date_trunc",
    "datemultirange",
    "daterange",
    "decode",
    "degrees",
    "dense_rank",
    "div",
    "encode",
    "every",
    "exp",
    "extract",
    "factorial",
    "family",
    "first_value",
    "floor",
    "format",
    "format_type",
    "gcd",
    "greatest",
    "grouping",
    "host",
    "hostmask",
    "inet_merge",
    "inet_same_family",
    "initcap",
    "int4multirange",
    "int4range",
    "int8multirange",
    "int8range",
    "isempty",
    "isfinite",
    "isnan",
    "json_agg",
    "json_array_elements",
    "json_array_elements_text",
    "json_array_length",
    "json_build_array",
    "json_build_object",
    "json_each",
    "json_each_text",
    "json_extract_path",
    "json_extract_path_text",
    "json_object",
    "json_object_agg",
    "json_object_keys",
    "json_populate_record",
    "json_strip_nulls",
    "json_to_record",
    "json_typeof",
    "jsonb_agg",
    "jsonb_array_elements",
    "jsonb_array_elements_text",
    "jsonb_array_length",
    "jsonb_build_array",
    "jsonb_build_object",
    "jsonb_each",
    "jsonb_each_text",
    "jsonb_extract_path",
    "jsonb_extract_path_text",
    "jsonb_insert",
    "jsonb_object",
    "jsonb_object_agg",
    "jsonb_object_keys",
    "jsonb_path_exists",
    "jsonb_path_match",
    "jsonb_path_query",
    "jsonb_path_query_array",
    "jsonb_path_query_first",
    "jsonb_populate_record",
    "jsonb_pretty",
    "jsonb_set",
    "jsonb_set_lax",
    "jsonb_strip_nulls",
    "jsonb_to_record",
    "jsonb_typeof",
    "justify_days",
    "justify_hours",
    "justify_interval",
    "lag",
    "last_value",
    "lcm",
    "lead",
    "least",
    "left",
    "length",
    "ln",
    "localtime",
    "localtimestamp",
    "log",
    "log10",
    "lower",
    "lower_inc",
    "lower_inf",
    "lpad",
    "ltrim",
    "macaddr8_set7bit",
    "make_date",
    "make_interval",
    "make_time",
    "make_timestamp",
    "make_timestamptz",
    "masklen",
    "max",
    "md5",
    "merge_action",
    "min",
    "min_scale",
    "mod",
    "mode",
    "multirange",
    "netmask",
    "network",
    "normalize",
    "now",
    "nth_value",
    "ntile",
    "nullif",
    "num_nonnulls",
    "num_nulls",
    "nummultirange",
    "numnode",
    "numrange",
    "obj_description",
    "octet_length",
    "overlaps",
    "overlay",
    "percent_rank",
    "percentile_cont",
    "percentile_disc",
    "pg_client_encoding",
    "pg_get_constraintdef",
    "pg_get_expr",
    "pg_get_function_identity_arguments",
    "pg_get_function_result",
    "pg_get_functiondef",
    "pg_get_indexdef",
    "pg_get_partkeydef",
    "pg_get_serial_sequence",
    "pg_get_triggerdef",
    "pg_get_userbyid",
    "pg_get_viewdef",
    "pg_typeof",
    "phraseto_tsquery",
    "pi",
    "plainto_tsquery",
    "position",
    "pow",
    "power",
    "querytree",
    "quote_ident",
    "quote_literal",
    "quote_nullable",
    "radians",
    "range_merge",
    "rank",
    "regexp_count",
    "regexp_instr",
    "regexp_like",
    "regexp_match",
    "regexp_matches",
    "regexp_replace",
    "regexp_split_to_array",
    "regexp_split_to_table",
    "regexp_substr",
    "regr_avgx",
    "regr_avgy",
    "regr_count",
    "regr_intercept",
    "regr_r2",
    "regr_slope",
    "regr_sxx",
    "regr_sxy",
    "regr_syy",
    "repeat",
    "replace",
    "reverse",
    "right",
    "round",
    "row_number",
    "row_to_json",
    "rpad",
    "rtrim",
    "scale",
    "set_masklen",
    "setweight",
    "sha224",
    "sha256",
    "sha384",
    "sha512",
    "shobj_description",
    "sign",
    "sin",
    "sinh",
    "split_part",
    "sqrt",
    "starts_with",
    "stddev",
    "stddev_pop",
    "stddev_samp",
    "string_agg",
    "string_to_array",
    "strip",
    "strpos",
    "substr",
    "substring",
    "sum",
    "tan",
    "tanh",
    "timezone",
    "to_char",
    "to_date",
    "to_hex",
    "to_json",
    "to_jsonb",
    "to_number",
    "to_regclass",
    "to_regtype",
    "to_timestamp",
    "to_tsquery",
    "to_tsvector",
    "transaction_timestamp",
    "translate",
    "trim",
    "trim_array",
    "trim_scale",
    "trunc",
    "ts_headline",
    "ts_rank",
    "ts_rank_cd",
    "tsmultirange",
    "tsrange",
    "tstzmultirange",
    "tstzrange",
    "tsvector_to_array",
    "unnest",
    "upper",
    "upper_inc",
    "upper_inf",
    "uuid_extract_timestamp",
    "uuid_extract_version",
    "var_pop",
    "var_samp",
    "variance",
    "version",
    "websearch_to_tsquery",
    "width_bucket",
];

pub(crate) fn is_probe_safe_func(raw_name: &str, schema: &SchemaNullability) -> bool {
    let lower = raw_name.to_ascii_lowercase();
    let base = lower.strip_prefix("pg_catalog.").unwrap_or(&lower);
    if SAFE_BUILTIN_FUNCS.binary_search(&base).is_ok() {
        return true;
    }
    schema.is_user_safe_func(&lower)
}

/// Verify that `ast` can be safely shadow-probed without side effects or non-deterministic divergence.
pub fn check_probe_safety(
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
        QueryAst::LateralJsonb(s) => check_lateral_jsonb(s, schema),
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
        check_probe_safety(&cte.base, schema)?;
        if let Some((_, step)) = &cte.recursive_step {
            if is_dml_ast(step) {
                return Err(ProbeSkipReason::WritableCte);
            }
            check_probe_safety(step, schema)?;
        }
    }
    check_probe_safety(&stmt.main, schema)
}

fn check_set_op(stmt: &SetOpStmt, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.left, schema)?;
    check_probe_safety(&stmt.right, schema)?;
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
    check_opt_expr(stmt.qualify.as_ref(), schema)?;
    check_order_bys(&stmt.order_by, schema)
}

fn check_join(join: &JoinClause, schema: &SchemaNullability) -> Result<(), ProbeSkipReason> {
    if let JoinCondition::OnExpr(e) = &join.condition {
        check_expr(e, schema)?;
    }
    check_opt_expr(join.extra_filter.as_ref(), schema)?;
    if let Some(sub) = &join.lateral_subquery {
        check_probe_safety(sub, schema)?;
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
    check_on_conflict(stmt.on_conflict.as_ref(), schema)?;
    check_returning(&stmt.returning, schema)
}

fn check_insert_from_select(
    stmt: &InsertFromSelectStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_probe_safety(&stmt.source, schema)?;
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

fn check_lateral_jsonb(
    stmt: &LateralJsonbStmt,
    schema: &SchemaNullability,
) -> Result<(), ProbeSkipReason> {
    check_opt_expr(stmt.parent_filter.as_ref(), schema)?;
    check_opt_expr(stmt.child_filter.as_ref(), schema)?;
    check_order_bys(&stmt.child_order_by, schema)?;
    check_order_bys(&stmt.order_by, schema)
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
            if !is_probe_safe_func(f.name.as_str(), schema) {
                return Err(ProbeSkipReason::VolatileFunction(
                    f.name.as_str().to_owned(),
                ));
            }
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
        Expr::EqAny { expr, .. }
        | Expr::EqAnySlot { expr, .. }
        | Expr::NeAll { expr, .. }
        | Expr::IsBool { expr, .. }
        | Expr::Collate { expr, .. }
        | Expr::IsNull(expr)
        | Expr::IsNotNull(expr)
        | Expr::Not(expr)
        | Expr::Cast { expr, .. }
        | Expr::Extract { source: expr, .. } => check_expr(expr, schema),
        Expr::Tuple(items) => check_exprs(items, schema),
        Expr::Column { .. }
        | Expr::Param { .. }
        | Expr::ParamSlot { .. }
        | Expr::Star
        | Expr::Excluded(_)
        | Expr::TableRow(_) => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::SAFE_BUILTIN_FUNCS;

    #[test]
    fn safe_builtin_funcs_is_strictly_sorted() {
        for pair in SAFE_BUILTIN_FUNCS.windows(2) {
            assert!(
                pair[0] < pair[1],
                "SAFE_BUILTIN_FUNCS out of order: {:?} >= {:?}",
                pair[0],
                pair[1]
            );
        }
    }
}
