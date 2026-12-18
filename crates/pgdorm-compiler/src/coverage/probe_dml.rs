//! Pre-mutation shadow probes for `UPDATE`, `DELETE`, `INSERT [ON CONFLICT]`, and `MERGE`.

use std::collections::HashMap;

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    DeleteStmt, DmlOrigin, Expr, ExprOrigin, InsertFromSelectStmt, InsertManyStmt, InsertStmt,
    InsertValue, MergeAction, MergeClause, MergeMatchKind, MergeReturningItem, MergeSource,
    MergeStmt, MergeValue, OnConflict, OnConflictAction, ReturningItem, UpdateStmt, UpdateValue,
};
use crate::compose::write_query_ast;
use crate::coverage::extract::{
    expr_has_origin, extract_clause_branches, extract_expr_branches, extract_pred_tree,
    is_compound_logic, render_expr_fragment, rewrite_excluded_in_expr,
    rewrite_probe_bool_post_image, strip_annotated_origin, BranchCatalog, CorrelatedSubquery,
    ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::{expr_can_be_null, is_cte_relation, NullabilityEnv};
use crate::coverage::probe_select::{
    compile_correlated_laterals, strip_locks_in_ast, CustomCte, CustomFrom, ProbePlan, ProbeStage,
};
use crate::coverage::types::{ResultDerivedRule, SchemaNullability, SqlBranchKind};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_insert_value, write_merge_source};
use crate::writer::SqlWriter;

fn register_from_tables(
    env: &mut NullabilityEnv<'_>,
    tables: &[crate::ast::FromTable],
    active_ctes: &[String],
) {
    for ft in tables {
        if ft.is_cte_ref || is_cte_relation(ft.schema.as_deref(), &ft.table, active_ctes) {
            let rel = ft.alias.as_deref().unwrap_or(&ft.table).to_owned();
            env.shadowed_relations.insert(rel.clone());
            env.cte_aliases.insert(rel, ft.table.clone());
        } else {
            let entry = (ft.schema.clone(), ft.table.clone());
            env.alias_to_table.insert(ft.table.clone(), entry.clone());
            if let Some(a) = &ft.alias {
                env.alias_to_table.insert(a.clone(), entry);
            }
        }
    }
}

/// Collect `DmlMatch` + `WHERE`/`SET`/`RETURNING` probes for `UPDATE`.
pub(crate) fn collect_update_probe(
    stmt: &UpdateStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let is_opt_lock = stmt.origin == Some(DmlOrigin::OptimisticLockUpdate)
        || stmt
            .filter
            .as_ref()
            .is_some_and(|e| expr_has_origin(e, &|o| matches!(o, ExprOrigin::OptimisticLock)));
    let is_shortcut_pk = stmt.origin == Some(DmlOrigin::ShortcutUpdateByPk);
    if is_opt_lock {
        push_optimistic_lock_branches(catalog, &stmt.table);
    } else if is_shortcut_pk {
        catalog.with_provenance(Some("shortcut_update_by_pk".to_owned()), None, |catalog| {
            push_dml_match_branches(catalog, &stmt.table, "UPDATE");
        });
    } else {
        push_dml_match_branches(catalog, &stmt.table, "UPDATE");
    }
    let qualify = !stmt.from.is_empty() || stmt.table_alias.is_some();
    let mut env = NullabilityEnv::for_table(
        schema,
        stmt.schema.as_deref(),
        &stmt.table,
        stmt.table_alias.as_deref(),
    );
    register_from_tables(&mut env, &stmt.from, &plan.active_ctes);
    let mut stage = StageProbes::default();
    let where_guard: Vec<ProbeBool> = stmt
        .filter
        .as_ref()
        .map(|f| vec![ProbeBool::IsTrue(f.clone())])
        .unwrap_or_default();
    let effective_filter = stmt.filter.as_ref().and_then(|f| {
        if is_opt_lock {
            strip_annotated_origin(f, &|o| {
                matches!(o, ExprOrigin::OptimisticLock | ExprOrigin::ShortcutPkMatch)
            })
        } else if is_shortcut_pk {
            strip_annotated_origin(f, &|o| matches!(o, ExprOrigin::ShortcutPkMatch))
        } else {
            Some(f.clone())
        }
    });
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: &mut stage,
        };
        if let Some(filter) = &effective_filter {
            extract_clause_branches(
                filter,
                (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
                &[],
                &mut ctx,
            );
        }
        for (_, val) in &stmt.sets {
            if let UpdateValue::Expr(e) = val {
                extract_expr_branches(e, &where_guard, &mut ctx);
            }
        }
    }
    let post_map = build_update_post_map(&stmt.sets, None);
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env: &env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        extract_returning_exprs(&stmt.returning, &[], &mut rctx);
    }
    let target_ref = stmt.table_alias.as_deref().unwrap_or(stmt.table.as_str());
    append_transformed_stage(&mut stage, ret_stage, |pb| {
        let rewritten = rewrite_probe_bool_post_image(&pb, &[target_ref], &post_map, None);
        ProbeBool::guarded(&where_guard, rewritten)
    });
    let laterals = compile_correlated_laterals(stage.correlated, &env, schema, catalog, plan);
    if !stage.probes.is_empty() || !stage.gates.is_empty() || !laterals.is_empty() {
        let stage_idx = plan.push_stage(
            ProbeStage::DmlFilter {
                schema: stmt.schema.clone(),
                table: stmt.table.clone(),
                table_alias: stmt.table_alias.clone(),
                extra_tables: stmt.from.clone(),
                probes: stage.probes,
                laterals,
                qualify,
            },
            stage.gates,
        );
        plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
    } else if !stage.subqueries.is_empty() {
        for (sub, _) in stage.subqueries {
            crate::coverage::probe_select::collect_select_probe(&sub, schema, catalog, plan);
        }
    }
}

/// Collect `DmlMatch` + `WHERE`/`RETURNING` probes for `DELETE`.
pub(crate) fn collect_delete_probe(
    stmt: &DeleteStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    push_dml_match_branches(catalog, &stmt.table, "DELETE");
    let qualify = !stmt.using.is_empty() || stmt.table_alias.is_some();
    let mut env = NullabilityEnv::for_table(
        schema,
        stmt.schema.as_deref(),
        &stmt.table,
        stmt.table_alias.as_deref(),
    );
    register_from_tables(&mut env, &stmt.using, &plan.active_ctes);
    let mut stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            skip_agg_internals: false,
            catalog,
            stage: &mut stage,
        };
        if let Some(filter) = &stmt.filter {
            extract_clause_branches(
                filter,
                (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
                &[],
                &mut ctx,
            );
        }
        let where_guard: Vec<ProbeBool> = stmt
            .filter
            .as_ref()
            .map(|f| vec![ProbeBool::IsTrue(f.clone())])
            .unwrap_or_default();
        extract_returning_exprs(&stmt.returning, &where_guard, &mut ctx);
    }
    let laterals = compile_correlated_laterals(stage.correlated, &env, schema, catalog, plan);
    if !stage.probes.is_empty() || !stage.gates.is_empty() || !laterals.is_empty() {
        let stage_idx = plan.push_stage(
            ProbeStage::DmlFilter {
                schema: stmt.schema.clone(),
                table: stmt.table.clone(),
                table_alias: stmt.table_alias.clone(),
                extra_tables: stmt.using.clone(),
                probes: stage.probes,
                laterals,
                qualify,
            },
            stage.gates,
        );
        plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
    } else if !stage.subqueries.is_empty() {
        for (sub, _) in stage.subqueries {
            crate::coverage::probe_select::collect_select_probe(&sub, schema, catalog, plan);
        }
    }
}

fn push_optimistic_lock_branches(catalog: &mut BranchCatalog, table: &str) {
    let frag = format!("UPDATE {table} (optimistic lock)");
    catalog.with_provenance(Some("optimistic_lock".to_owned()), None, |catalog| {
        let decision_id = catalog.next_decision_id();
        catalog.push_result_derived(
            (decision_id, SqlBranchKind::OptimisticLock),
            "matched",
            frag.clone(),
            format!("optimistic lock UPDATE on `{table}` matched (1 row updated)"),
            |branch_index| ResultDerivedRule::DmlNonZero { branch_index },
        );
        catalog.push_result_derived(
            (decision_id, SqlBranchKind::OptimisticLock),
            "conflict",
            frag,
            format!("optimistic lock UPDATE on `{table}` conflicted (0 rows updated)"),
            |branch_index| ResultDerivedRule::DmlZero { branch_index },
        );
    });
}

fn push_dml_match_branches(catalog: &mut BranchCatalog, table: &str, verb: &str) {
    let decision_id = catalog.next_decision_id();
    let frag = format!("{verb} {table}");
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::DmlMatch),
        "non_zero_rows",
        frag.clone(),
        format!("{verb} on `{table}` affected >= 1 row"),
        |branch_index| ResultDerivedRule::DmlNonZero { branch_index },
    );
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::DmlMatch),
        "zero_rows",
        frag,
        format!("{verb} on `{table}` affected 0 rows"),
        |branch_index| ResultDerivedRule::DmlZero { branch_index },
    );
}

fn extract_returning_exprs(
    items: &[ReturningItem],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for item in items {
        if let ReturningItem::Expr { expr, .. } = item {
            extract_expr_branches(expr, guards, ctx);
        }
    }
}

fn build_update_post_map(
    sets: &[(String, UpdateValue)],
    excluded_alias: Option<&str>,
) -> HashMap<String, Expr> {
    let mut map = HashMap::with_capacity(sets.len());
    for (col, val) in sets {
        let expr = match val {
            UpdateValue::Param(v, ty) => Expr::Param {
                value: v.clone(),
                pg_type: ty.clone(),
            },
            UpdateValue::Expr(e) => match excluded_alias {
                Some(alias) => rewrite_excluded_in_expr(e, alias),
                None => e.clone(),
            },
        };
        map.insert(col.clone(), expr);
    }
    map
}

fn append_transformed_stage(
    dst: &mut StageProbes,
    src: StageProbes,
    transform: impl Fn(ProbeBool) -> ProbeBool,
) {
    for (idx, pb) in src.probes {
        dst.probes.push((idx, transform(pb)));
    }
    let gate_offset = dst.gates.len();
    for g in src.gates {
        dst.gates.push(transform(g));
    }
    for (sub, slot) in src.subqueries {
        dst.subqueries.push((sub, slot.map(|s| s + gate_offset)));
    }
    for corr in src.correlated {
        dst.correlated.push(CorrelatedSubquery {
            ast: corr.ast,
            guards: corr.guards.into_iter().map(&transform).collect(),
        });
    }
}

fn expr_target_cols_available(
    expr: &Expr,
    target_table: &str,
    has_col: &impl Fn(&str) -> bool,
) -> bool {
    match expr {
        Expr::Column { table, name } => {
            if table.as_deref().is_none_or(|t| t == target_table) {
                has_col(name)
            } else {
                true
            }
        }
        Expr::Binary { left, right, .. } => {
            expr_target_cols_available(left, target_table, has_col)
                && expr_target_cols_available(right, target_table, has_col)
        }
        Expr::Between {
            expr, low, high, ..
        } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(low, target_table, has_col)
                && expr_target_cols_available(high, target_table, has_col)
        }
        Expr::LikeEscape {
            expr,
            pattern,
            escape,
            ..
        } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(pattern, target_table, has_col)
                && expr_target_cols_available(escape, target_table, has_col)
        }
        Expr::Case { whens, else_expr } => {
            whens.iter().all(|(c, r)| {
                expr_target_cols_available(c, target_table, has_col)
                    && expr_target_cols_available(r, target_table, has_col)
            }) && else_expr
                .as_deref()
                .is_none_or(|e| expr_target_cols_available(e, target_table, has_col))
        }
        Expr::Func(f) => f
            .args
            .iter()
            .all(|a| expr_target_cols_available(a, target_table, has_col)),
        Expr::AtTimeZone { expr, tz } => {
            expr_target_cols_available(expr, target_table, has_col)
                && expr_target_cols_available(tz, target_table, has_col)
        }
        Expr::InList { expr, list, .. } => {
            expr_target_cols_available(expr, target_table, has_col)
                && list
                    .iter()
                    .all(|e| expr_target_cols_available(e, target_table, has_col))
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
        | Expr::Annotated { expr, .. } => {
            expr_target_cols_available(expr, target_table, has_col)
        }
        Expr::Tuple(items) => items
            .iter()
            .all(|e| expr_target_cols_available(e, target_table, has_col)),
        _ => true,
    }
}

/// Collect `INSERT` value expression, `RETURNING`, and `ON CONFLICT` probes.
pub(crate) fn collect_insert_probe(
    stmt: &InsertStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, Some("s"));
    let mut val_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify: false,
            skip_agg_internals: false,
            catalog,
            stage: &mut val_stage,
        };
        for v in &stmt.values {
            if let InsertValue::Expr(e) = v {
                extract_expr_branches(e, &[], &mut ctx);
            }
        }
    }
    let is_targetless_oc = stmt
        .on_conflict
        .as_ref()
        .is_some_and(|oc| oc.target_columns.is_empty());
    if stmt.on_conflict.is_none() || is_targetless_oc {
        append_insert_single_returning(stmt, &env, is_targetless_oc, catalog, &mut val_stage);
    }
    if !val_stage.is_empty() {
        let stage_idx = plan.push_stage(
            ProbeStage::DirectBools {
                probes: val_stage.probes,
            },
            val_stage.gates,
        );
        plan.collect_deferred_subqueries(val_stage.subqueries, stage_idx, schema, catalog);
    }
    let Some(oc) = &stmt.on_conflict else {
        return None;
    };
    if oc.target_columns.is_empty() {
        push_targetless_on_conflict(catalog, &stmt.table);
        return Some(1);
    }
    if stmt.columns.is_empty() {
        return None;
    }
    let idx = plan.stages.len();
    let src_cte = format!("_cov_isrc_{idx}");
    let mut ctes = vec![CustomCte::InsertSingle {
        name: src_cte.clone(),
        columns: stmt.columns.clone(),
        values: stmt.values.clone(),
    }];
    let (nnd_cte, target_match_col) = prepare_conflict_nulls_check(
        idx,
        stmt.schema.as_deref(),
        &stmt.table,
        &oc.target_columns,
        schema,
        &mut ctes,
    );
    let is_conflict = ProbeBool::ColNotNull(Some(stmt.table.clone()), target_match_col);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            inserted_cols: &stmt.columns,
            returning: &stmt.returning,
            oc,
            ctes,
            src_cte,
            nnd_cte,
            is_conflict,
        },
        (&env, schema),
        catalog,
        plan,
    );
    None
}

fn append_insert_single_returning(
    stmt: &InsertStmt,
    env: &NullabilityEnv<'_>,
    gate_on_rows_affected: bool,
    catalog: &mut BranchCatalog,
    val_stage: &mut StageProbes,
) {
    let col_map = build_insert_value_map(&stmt.columns, &stmt.values);
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: false,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for item in &stmt.returning {
            if let ReturningItem::Expr { expr, .. } = item {
                if expr_target_cols_available(expr, &stmt.table, &|c| col_map.contains_key(c)) {
                    extract_expr_branches(expr, &[], &mut rctx);
                }
            }
        }
    }
    if gate_on_rows_affected {
        for &(branch_index, _) in &ret_stage.probes {
            catalog
                .result_derived
                .push(ResultDerivedRule::GateOnRowsAffected { branch_index });
        }
    }
    append_transformed_stage(val_stage, ret_stage, |pb| {
        rewrite_probe_bool_post_image(&pb, &[stmt.table.as_str()], &col_map, None)
    });
}

fn build_insert_value_map(columns: &[String], values: &[InsertValue]) -> HashMap<String, Expr> {
    let mut map = HashMap::with_capacity(columns.len());
    for (col, val) in columns.iter().zip(values.iter()) {
        match val {
            InsertValue::Param(v, ty) => {
                map.insert(
                    col.clone(),
                    Expr::Param {
                        value: v.clone(),
                        pg_type: ty.clone(),
                    },
                );
            }
            InsertValue::ParamSlot(name, ty) => {
                map.insert(
                    col.clone(),
                    Expr::ParamSlot {
                        name: name.clone(),
                        pg_type: ty.clone(),
                    },
                );
            }
            InsertValue::Expr(e) => {
                map.insert(col.clone(), e.clone());
            }
            InsertValue::Currval { .. } => {}
        }
    }
    map
}

/// Collect `INSERT MANY` `ON CONFLICT` and `RETURNING` probes.
pub(crate) fn collect_insert_many_probe(
    stmt: &InsertManyStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    let row_count = stmt.column_arrays.first().map_or(0, Vec::len) as u64;
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, Some("s"));
    let Some(oc) = &stmt.on_conflict else {
        if !stmt.columns.is_empty() && has_returning_exprs(&stmt.returning) {
            let idx = plan.stages.len();
            let src_cte = format!("_cov_msrc_{idx}");
            collect_plain_insert_cte_returning(
                PlainInsertReturningSpec {
                    table: &stmt.table,
                    schema_name: stmt.schema.clone(),
                    columns: &stmt.columns,
                    returning: &stmt.returning,
                    src_cte_def: CustomCte::InsertMany {
                        name: src_cte.clone(),
                        stmt: stmt.clone(),
                    },
                    src_cte_name: src_cte,
                    gate_on_rows_affected: false,
                },
                (&env, schema),
                catalog,
                plan,
            );
        }
        return None;
    };
    if oc.target_columns.is_empty() {
        push_targetless_on_conflict(catalog, &stmt.table);
        if !stmt.columns.is_empty() && has_returning_exprs(&stmt.returning) {
            let idx = plan.stages.len();
            let src_cte = format!("_cov_msrc_{idx}");
            collect_plain_insert_cte_returning(
                PlainInsertReturningSpec {
                    table: &stmt.table,
                    schema_name: stmt.schema.clone(),
                    columns: &stmt.columns,
                    returning: &stmt.returning,
                    src_cte_def: CustomCte::InsertMany {
                        name: src_cte.clone(),
                        stmt: stmt.clone(),
                    },
                    src_cte_name: src_cte,
                    gate_on_rows_affected: true,
                },
                (&env, schema),
                catalog,
                plan,
            );
        }
        return Some(row_count);
    }
    if stmt.columns.is_empty() {
        return None;
    }
    let idx = plan.stages.len();
    let src_cte = format!("_cov_msrc_{idx}");
    let dup_cte = format!("_cov_mdup_{idx}");
    let mut ctes = vec![CustomCte::InsertMany {
        name: src_cte.clone(),
        stmt: stmt.clone(),
    }];
    let (nnd_cte, target_match_col) = prepare_conflict_nulls_check(
        idx,
        stmt.schema.as_deref(),
        &stmt.table,
        &oc.target_columns,
        schema,
        &mut ctes,
    );
    ctes.push(CustomCte::DupDetect {
        name: dup_cte.clone(),
        src_name: src_cte,
        target_columns: oc.target_columns.clone(),
        nnd_cte: nnd_cte.clone(),
    });
    let is_conflict = ProbeBool::Or(vec![
        ProbeBool::ColNotNull(Some(stmt.table.clone()), target_match_col),
        ProbeBool::IsTrue(Expr::Column {
            table: Some("s".to_owned()),
            name: "_cov_dup".to_owned(),
        }),
    ]);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            inserted_cols: &stmt.columns,
            returning: &stmt.returning,
            oc,
            ctes,
            src_cte: dup_cte,
            nnd_cte,
            is_conflict,
        },
        (&env, schema),
        catalog,
        plan,
    );
    None
}

/// Collect `INSERT ... SELECT [ON CONFLICT]` probes (including inner source query probes).
pub(crate) fn collect_insert_from_select_probe(
    stmt: &InsertFromSelectStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    crate::coverage::collect_ast_probe(&stmt.source, schema, catalog, plan);
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, Some("s"));
    let Some(oc) = &stmt.on_conflict else {
        if !stmt.columns.is_empty() && has_returning_exprs(&stmt.returning) {
            let idx = plan.stages.len();
            let src_cte = format!("_cov_ssrc_{idx}");
            collect_plain_insert_cte_returning(
                PlainInsertReturningSpec {
                    table: &stmt.table,
                    schema_name: stmt.schema.clone(),
                    columns: &stmt.columns,
                    returning: &stmt.returning,
                    src_cte_def: CustomCte::InsertFromSelect {
                        name: src_cte.clone(),
                        columns: stmt.columns.clone(),
                        source: stmt.source.clone(),
                    },
                    src_cte_name: src_cte,
                    gate_on_rows_affected: false,
                },
                (&env, schema),
                catalog,
                plan,
            );
        }
        return;
    };
    if oc.target_columns.is_empty() {
        push_targetless_on_conflict(catalog, &stmt.table);
        plan.attempted_count_source = Some(stmt.source.clone());
        if !stmt.columns.is_empty() && has_returning_exprs(&stmt.returning) {
            let idx = plan.stages.len();
            let src_cte = format!("_cov_ssrc_{idx}");
            collect_plain_insert_cte_returning(
                PlainInsertReturningSpec {
                    table: &stmt.table,
                    schema_name: stmt.schema.clone(),
                    columns: &stmt.columns,
                    returning: &stmt.returning,
                    src_cte_def: CustomCte::InsertFromSelect {
                        name: src_cte.clone(),
                        columns: stmt.columns.clone(),
                        source: stmt.source.clone(),
                    },
                    src_cte_name: src_cte,
                    gate_on_rows_affected: true,
                },
                (&env, schema),
                catalog,
                plan,
            );
        }
        return;
    }
    let idx = plan.stages.len();
    let src_cte = format!("_cov_ssrc_{idx}");
    let dup_cte = format!("_cov_sdup_{idx}");
    let mut ctes = vec![CustomCte::InsertFromSelect {
        name: src_cte.clone(),
        columns: stmt.columns.clone(),
        source: stmt.source.clone(),
    }];
    let (nnd_cte, target_match_col) = prepare_conflict_nulls_check(
        idx,
        stmt.schema.as_deref(),
        &stmt.table,
        &oc.target_columns,
        schema,
        &mut ctes,
    );
    ctes.push(CustomCte::DupDetect {
        name: dup_cte.clone(),
        src_name: src_cte,
        target_columns: oc.target_columns.clone(),
        nnd_cte: nnd_cte.clone(),
    });
    let is_conflict = ProbeBool::Or(vec![
        ProbeBool::ColNotNull(Some(stmt.table.clone()), target_match_col),
        ProbeBool::IsTrue(Expr::Column {
            table: Some("s".to_owned()),
            name: "_cov_dup".to_owned(),
        }),
    ]);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            inserted_cols: &stmt.columns,
            returning: &stmt.returning,
            oc,
            ctes,
            src_cte: dup_cte,
            nnd_cte,
            is_conflict,
        },
        (&env, schema),
        catalog,
        plan,
    );
}

fn has_returning_exprs(items: &[ReturningItem]) -> bool {
    items
        .iter()
        .any(|it| matches!(it, ReturningItem::Expr { .. }))
}

struct PlainInsertReturningSpec<'a> {
    table: &'a str,
    schema_name: Option<String>,
    columns: &'a [String],
    returning: &'a [ReturningItem],
    src_cte_def: CustomCte,
    src_cte_name: String,
    gate_on_rows_affected: bool,
}

fn collect_plain_insert_cte_returning(
    spec: PlainInsertReturningSpec<'_>,
    env_schema: (&NullabilityEnv<'_>, &SchemaNullability),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let (env, schema) = env_schema;
    let src_map = build_source_alias_map(spec.columns, "s");
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for item in spec.returning {
            if let ReturningItem::Expr { expr, .. } = item {
                if expr_target_cols_available(expr, spec.table, &|c| src_map.contains_key(c)) {
                    extract_expr_branches(expr, &[], &mut rctx);
                }
            }
        }
    }
    if ret_stage.is_empty() {
        return;
    }
    if spec.gate_on_rows_affected {
        for &(branch_index, _) in &ret_stage.probes {
            catalog
                .result_derived
                .push(ResultDerivedRule::GateOnRowsAffected { branch_index });
        }
    }
    let mut stage = StageProbes::default();
    append_transformed_stage(&mut stage, ret_stage, |pb| {
        rewrite_probe_bool_post_image(&pb, &[spec.table], &src_map, None)
    });
    let laterals = compile_correlated_laterals(stage.correlated, env, schema, catalog, plan);
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: vec![spec.src_cte_def],
            from_sql: CustomFrom::CteAlias {
                cte: spec.src_cte_name,
                alias: "s".to_owned(),
            },
            probes: stage.probes,
            laterals,
            qualify: true,
            table_aliases: Vec::new(),
            default_schema: spec.schema_name,
        },
        stage.gates,
    );
    plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
}

fn build_source_alias_map(columns: &[String], alias: &str) -> HashMap<String, Expr> {
    columns
        .iter()
        .map(|c| {
            (
                c.clone(),
                Expr::Column {
                    table: Some(alias.to_owned()),
                    name: c.clone(),
                },
            )
        })
        .collect()
}

fn prepare_conflict_nulls_check(
    idx: usize,
    schema_name: Option<&str>,
    table: &str,
    target_columns: &[String],
    schema: &SchemaNullability,
    ctes: &mut Vec<CustomCte>,
) -> (Option<String>, String) {
    let any_nullable = target_columns
        .iter()
        .any(|c| !schema.is_col_not_null(schema_name, table, c));
    if any_nullable {
        let nnd_cte = format!("_cov_nnd_{idx}");
        ctes.push(CustomCte::NullsNotDistinctCheck {
            name: nnd_cte.clone(),
            schema: schema_name.map(str::to_owned),
            table: table.to_owned(),
            target_columns: target_columns.to_vec(),
        });
        let match_col = schema
            .first_not_null_col(schema_name, table)
            .unwrap_or("ctid")
            .to_owned();
        (Some(nnd_cte), match_col)
    } else {
        (None, target_columns[0].clone())
    }
}

struct OnConflictStageSpec<'a> {
    schema_name: Option<String>,
    table: &'a str,
    inserted_cols: &'a [String],
    returning: &'a [ReturningItem],
    oc: &'a OnConflict,
    ctes: Vec<CustomCte>,
    src_cte: String,
    nnd_cte: Option<String>,
    is_conflict: ProbeBool,
}

fn push_targetless_on_conflict(catalog: &mut BranchCatalog, table: &str) {
    let decision_id = catalog.next_decision_id();
    let frag = format!("ON CONFLICT DO NOTHING ({table})");
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "inserted",
        frag.clone(),
        format!("INSERT INTO `{table}` inserted >= 1 row"),
        |branch_index| ResultDerivedRule::OnConflictInserted { branch_index },
    );
    catalog.push_result_derived(
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "conflicted",
        frag,
        format!("INSERT INTO `{table}` skipped >= 1 conflicting row"),
        |branch_index| ResultDerivedRule::OnConflictSkipped { branch_index },
    );
}

fn push_targeted_on_conflict_stage(
    spec: OnConflictStageSpec<'_>,
    env_schema: (&NullabilityEnv<'_>, &SchemaNullability),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let (env, schema) = env_schema;
    let mut stage = StageProbes::default();
    let decision_id = catalog.next_decision_id();
    let cols_desc = spec.oc.target_columns.join(", ");
    let frag = format!("ON CONFLICT ({cols_desc})");
    let not_conflict = ProbeBool::Not(Box::new(spec.is_conflict.clone()));
    catalog.push_sql(
        &mut stage.probes,
        (decision_id, SqlBranchKind::OnConflictOutcome),
        "inserted",
        frag.clone(),
        format!("ON CONFLICT ({cols_desc}) took INSERT path"),
        not_conflict.clone(),
    );
    extract_on_conflict_action_probes(
        &spec.oc.action,
        (decision_id, &cols_desc, &frag),
        &spec.is_conflict,
        env,
        catalog,
        &mut stage,
    );
    append_on_conflict_returning_probes(&spec, &not_conflict, env, catalog, &mut stage);
    let on_pairs = spec
        .oc
        .target_columns
        .iter()
        .map(|c| (c.clone(), c.clone()))
        .collect();
    let laterals = compile_correlated_laterals(stage.correlated, env, schema, catalog, plan);
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: spec.ctes,
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte: spec.src_cte,
                target_schema: spec.schema_name.clone(),
                target_table: spec.table.to_owned(),
                target_alias: spec.table.to_owned(),
                on_pairs,
                on_never: false,
                target_filter: None,
                nnd_cte: spec.nnd_cte,
                full_outer: false,
            },
            probes: stage.probes,
            laterals,
            qualify: true,
            table_aliases: Vec::new(),
            default_schema: spec.schema_name,
        },
        stage.gates,
    );
    plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
}

fn append_on_conflict_returning_probes(
    spec: &OnConflictStageSpec<'_>,
    not_conflict: &ProbeBool,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    if !has_returning_exprs(spec.returning) {
        return;
    }
    let src_map = build_source_alias_map(spec.inserted_cols, "s");
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for item in spec.returning {
            if let ReturningItem::Expr { expr, .. } = item {
                if expr_target_cols_available(expr, spec.table, &|c| src_map.contains_key(c)) {
                    extract_expr_branches(expr, &[], &mut rctx);
                }
            }
        }
    }
    if ret_stage.is_empty() {
        return;
    }
    let upd_info = match &spec.oc.action {
        OnConflictAction::DoUpdate { sets, where_clause } => {
            let mut guards = vec![spec.is_conflict.clone()];
            if let Some(wc) = where_clause {
                guards.push(ProbeBool::IsTrue(rewrite_excluded_in_expr(wc, "s")));
            }
            Some((guards, build_update_post_map(sets, Some("s"))))
        }
        OnConflictAction::DoSelect { .. } => Some((vec![spec.is_conflict.clone()], HashMap::new())),
        OnConflictAction::DoNothing => None,
    };
    append_transformed_stage(stage, ret_stage, |pb| {
        let ins_pb = ProbeBool::guarded(
            std::slice::from_ref(not_conflict),
            rewrite_probe_bool_post_image(&pb, &[spec.table], &src_map, None),
        );
        match &upd_info {
            Some((guards, post_map)) => {
                let upd_pb = ProbeBool::guarded(
                    guards,
                    rewrite_probe_bool_post_image(&pb, &[spec.table], post_map, None),
                );
                ProbeBool::Or(vec![ins_pb, upd_pb])
            }
            None => ins_pb,
        }
    });
}

fn extract_on_conflict_action_probes(
    action: &OnConflictAction,
    meta: (u32, &str, &str),
    is_conflict: &ProbeBool,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let (decision_id, cols_desc, frag) = meta;
    match action {
        OnConflictAction::DoUpdate {
            sets,
            where_clause: Some(wc),
        } => {
            let rewritten_wc = rewrite_excluded_in_expr(wc, "s");
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflict_updated",
                frag,
                format!("ON CONFLICT ({cols_desc}) DO UPDATE WHERE matched"),
                ProbeBool::guarded(
                    std::slice::from_ref(is_conflict),
                    ProbeBool::IsTrue(rewritten_wc.clone()),
                ),
            );
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflict_skipped",
                frag,
                format!("ON CONFLICT ({cols_desc}) DO UPDATE WHERE filtered out"),
                ProbeBool::guarded(
                    std::slice::from_ref(is_conflict),
                    ProbeBool::IsNotTrue(rewritten_wc.clone()),
                ),
            );
            let mut ctx = ExtractCtx {
                env,
                qualify: true,
                skip_agg_internals: false,
                catalog,
                stage,
            };
            // `conflict_updated`/`conflict_skipped` already serve as the clause decision; only
            // decompose compound/`BETWEEN` predicates or emit a single-atom nullable `unknown`.
            if is_compound_logic(&rewritten_wc) || matches!(rewritten_wc, Expr::Between { .. }) {
                extract_pred_tree(
                    &rewritten_wc,
                    SqlBranchKind::WherePredicate,
                    std::slice::from_ref(is_conflict),
                    &mut ctx,
                );
            } else {
                if expr_can_be_null(&rewritten_wc, env) {
                    let unk_decision_id = ctx.catalog.next_decision_id();
                    let wc_frag = render_expr_fragment(&rewritten_wc, ctx.qualify);
                    ctx.catalog.push_sql(
                        &mut ctx.stage.probes,
                        (unk_decision_id, SqlBranchKind::WherePredicate),
                        "unknown",
                        wc_frag.clone(),
                        format!("predicate `{wc_frag}` is UNKNOWN (NULL)"),
                        ProbeBool::guarded(
                            std::slice::from_ref(is_conflict),
                            ProbeBool::IsNull(rewritten_wc.clone()),
                        ),
                    );
                }
                extract_expr_branches(&rewritten_wc, std::slice::from_ref(is_conflict), &mut ctx);
            }
            let set_guards = vec![is_conflict.clone(), ProbeBool::IsTrue(rewritten_wc)];
            extract_conflict_set_exprs(sets, &set_guards, &mut ctx);
        }
        OnConflictAction::DoUpdate {
            sets,
            where_clause: None,
        } => {
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflicted",
                frag,
                format!("ON CONFLICT ({cols_desc}) hit conflict path"),
                is_conflict.clone(),
            );
            let mut ctx = ExtractCtx {
                env,
                qualify: true,
                skip_agg_internals: false,
                catalog,
                stage,
            };
            extract_conflict_set_exprs(sets, std::slice::from_ref(is_conflict), &mut ctx);
        }
        OnConflictAction::DoNothing | OnConflictAction::DoSelect { .. } => {
            catalog.push_sql(
                &mut stage.probes,
                (decision_id, SqlBranchKind::OnConflictOutcome),
                "conflicted",
                frag,
                format!("ON CONFLICT ({cols_desc}) hit conflict path"),
                is_conflict.clone(),
            );
        }
    }
}

fn extract_conflict_set_exprs(
    sets: &[(String, UpdateValue)],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for (_, val) in sets {
        if let UpdateValue::Expr(e) = val {
            let rewritten = rewrite_excluded_in_expr(e, "s");
            extract_expr_branches(&rewritten, guards, ctx);
        }
    }
}

struct MergeMatchPreds {
    is_matched: ProbeBool,
    not_matched_by_target: ProbeBool,
    not_matched_by_source: ProbeBool,
    has_not_matched_by_source: bool,
}

struct MergeBucketState {
    guards: Vec<ProbeBool>,
    had_clause: bool,
    has_unconditional: bool,
}

impl MergeBucketState {
    fn new(initial: ProbeBool) -> Self {
        Self {
            guards: vec![initial],
            had_clause: false,
            has_unconditional: false,
        }
    }
}

type MergeReturningArm = (Vec<ProbeBool>, &'static str, HashMap<String, Expr>);

fn build_merge_match_preds(stmt: &MergeStmt, schema: &SchemaNullability) -> MergeMatchPreds {
    let has_not_matched_by_source = stmt
        .clauses
        .iter()
        .any(|c| c.kind == MergeMatchKind::NotMatchedBySource);
    let target_nn = schema
        .first_not_null_col(stmt.target_schema.as_deref(), &stmt.target_table)
        .map(str::to_owned);
    if has_not_matched_by_source {
        let t_col = target_nn.unwrap_or_else(|| "ctid".to_owned());
        let s_present = ProbeBool::ColNotNull(Some("s".to_owned()), "_cov_sp".to_owned());
        let s_absent = ProbeBool::ColNull(Some("s".to_owned()), "_cov_sp".to_owned());
        let t_present = ProbeBool::ColNotNull(Some("t".to_owned()), t_col.clone());
        let t_absent = ProbeBool::ColNull(Some("t".to_owned()), t_col);
        MergeMatchPreds {
            is_matched: ProbeBool::And(vec![s_present.clone(), t_present.clone()]),
            not_matched_by_target: ProbeBool::And(vec![s_present, t_absent]),
            not_matched_by_source: ProbeBool::And(vec![s_absent, t_present]),
            has_not_matched_by_source: true,
        }
    } else {
        let match_col = stmt
            .on
            .first()
            .map(|(tc, _)| tc.clone())
            .or(target_nn)
            .unwrap_or_else(|| "ctid".to_owned());
        let is_matched = ProbeBool::ColNotNull(Some("t".to_owned()), match_col);
        let not_matched = ProbeBool::Not(Box::new(is_matched.clone()));
        MergeMatchPreds {
            is_matched,
            not_matched_by_target: not_matched,
            not_matched_by_source: ProbeBool::Not(Box::new(ProbeBool::True)),
            has_not_matched_by_source: false,
        }
    }
}

/// Collect `MERGE` arm (`MergeArm`) and expression probes on the pre-mutation snapshot.
pub(crate) fn collect_merge_probe(
    stmt: &MergeStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    if let MergeSource::Select(sub) = &stmt.source {
        crate::coverage::probe_select::collect_select_probe(sub, schema, catalog, plan);
    }
    let mut env = NullabilityEnv::for_table(
        schema,
        stmt.target_schema.as_deref(),
        &stmt.target_table,
        Some("t"),
    );
    let mut table_aliases = vec![(stmt.target_table.clone(), "t")];
    register_merge_source_env(stmt, &mut env, &mut table_aliases);
    let preds = build_merge_match_preds(stmt, schema);
    let tf_match_col = stmt
        .on
        .first()
        .map(|(tc, _)| tc.clone())
        .or_else(|| {
            schema
                .first_not_null_col(stmt.target_schema.as_deref(), &stmt.target_table)
                .map(str::to_owned)
        })
        .unwrap_or_else(|| "ctid".to_owned());
    let tf_matched = ProbeBool::ColNotNull(Some("t".to_owned()), tf_match_col);

    let src_cte = format!("_cov_mgsrc_{}", plan.stages.len());
    let emitted_src_cte = push_merge_target_filter_stage(
        stmt,
        (&src_cte, &tf_matched, preds.has_not_matched_by_source),
        (&env, schema, &table_aliases),
        catalog,
        plan,
    );

    let mut stage = StageProbes::default();
    collect_merge_clause_probes(stmt, &preds, &env, catalog, &mut stage);
    let laterals = compile_correlated_laterals(stage.correlated, &env, schema, catalog, plan);
    if stage.probes.is_empty() && stage.gates.is_empty() && laterals.is_empty() {
        return;
    }
    let ctes = if emitted_src_cte {
        Vec::new()
    } else {
        vec![CustomCte::MergeSourceCte {
            name: src_cte.clone(),
            source: stmt.source.clone(),
            include_marker: preds.has_not_matched_by_source,
        }]
    };
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes,
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte,
                target_schema: stmt.target_schema.clone(),
                target_table: stmt.target_table.clone(),
                target_alias: "t".to_owned(),
                on_pairs: stmt.on.clone(),
                on_never: stmt.on_never,
                target_filter: stmt.target_filter.clone(),
                nnd_cte: None,
                full_outer: preds.has_not_matched_by_source,
            },
            probes: stage.probes,
            laterals,
            qualify: true,
            table_aliases,
            default_schema: stmt.target_schema.clone(),
        },
        stage.gates,
    );
    plan.collect_deferred_subqueries(stage.subqueries, stage_idx, schema, catalog);
}

fn register_merge_source_env(
    stmt: &MergeStmt,
    env: &mut NullabilityEnv<'_>,
    table_aliases: &mut Vec<(String, &'static str)>,
) {
    match &stmt.source {
        MergeSource::Cte(name) => {
            env.shadowed_relations.insert("s".to_owned());
            env.cte_aliases.insert("s".to_owned(), name.clone());
            if name != &stmt.target_table {
                table_aliases.push((name.clone(), "s"));
                env.shadowed_relations.insert(name.clone());
                env.cte_aliases.insert(name.clone(), name.clone());
            }
        }
        MergeSource::Table { schema, table, .. } => {
            let entry = (schema.clone(), table.clone());
            env.alias_to_table.insert("s".to_owned(), entry.clone());
            if table != &stmt.target_table {
                table_aliases.push((table.clone(), "s"));
                env.alias_to_table.insert(table.clone(), entry);
            }
        }
        MergeSource::Unnest { table, .. } => {
            if let Some(src_tbl) = table.as_deref() {
                env.alias_to_table
                    .insert("s".to_owned(), (None, src_tbl.to_owned()));
                if src_tbl != stmt.target_table {
                    table_aliases.push((src_tbl.to_owned(), "s"));
                    env.alias_to_table
                        .insert(src_tbl.to_owned(), (None, src_tbl.to_owned()));
                }
            }
        }
        MergeSource::Select(sub) => {
            let src_tbl = sub.table_alias.as_deref().unwrap_or(sub.table.as_str());
            if !src_tbl.is_empty() {
                let entry = (sub.schema.clone(), sub.table.clone());
                if sub.is_cte_ref {
                    env.shadowed_relations.insert("s".to_owned());
                    env.cte_aliases.insert("s".to_owned(), sub.table.clone());
                } else {
                    env.alias_to_table.insert("s".to_owned(), entry.clone());
                }
                if src_tbl != stmt.target_table {
                    table_aliases.push((src_tbl.to_owned(), "s"));
                    if sub.is_cte_ref {
                        env.shadowed_relations.insert(src_tbl.to_owned());
                        env.cte_aliases
                            .insert(src_tbl.to_owned(), sub.table.clone());
                    } else {
                        env.alias_to_table.insert(src_tbl.to_owned(), entry);
                    }
                }
            }
        }
    }
}

fn push_merge_target_filter_stage(
    stmt: &MergeStmt,
    src_and_match: (&str, &ProbeBool, bool),
    ctx_env: (
        &NullabilityEnv<'_>,
        &SchemaNullability,
        &[(String, &'static str)],
    ),
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> bool {
    if stmt.on_never {
        return false;
    }
    let Some(tf) = &stmt.target_filter else {
        return false;
    };
    let (src_cte, is_matched, include_marker) = src_and_match;
    let (env, schema, table_aliases) = ctx_env;
    let mut tf_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut tf_stage,
        };
        extract_pred_tree(
            tf,
            SqlBranchKind::JoinPredicate,
            std::slice::from_ref(is_matched),
            &mut ctx,
        );
    }
    let laterals = compile_correlated_laterals(tf_stage.correlated, env, schema, catalog, plan);
    if tf_stage.probes.is_empty()
        && tf_stage.gates.is_empty()
        && laterals.is_empty()
        && tf_stage.subqueries.is_empty()
    {
        return false;
    }
    let tf_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: vec![CustomCte::MergeSourceCte {
                name: src_cte.to_owned(),
                source: stmt.source.clone(),
                include_marker,
            }],
            from_sql: CustomFrom::SrcLeftJoinTarget {
                src_cte: src_cte.to_owned(),
                target_schema: stmt.target_schema.clone(),
                target_table: stmt.target_table.clone(),
                target_alias: "t".to_owned(),
                on_pairs: stmt.on.clone(),
                on_never: stmt.on_never,
                target_filter: None,
                nnd_cte: None,
                full_outer: false,
            },
            probes: tf_stage.probes,
            laterals,
            qualify: true,
            table_aliases: table_aliases.to_vec(),
            default_schema: stmt.target_schema.clone(),
        },
        tf_stage.gates,
    );
    plan.collect_deferred_subqueries(tf_stage.subqueries, tf_idx, schema, catalog);
    true
}

fn collapse_guards(guards: &[ProbeBool]) -> ProbeBool {
    match guards {
        [] => ProbeBool::True,
        [single] => single.clone(),
        many => ProbeBool::guarded(many, ProbeBool::True),
    }
}

fn extract_merge_cond_branches(cond: &Expr, guards: &[ProbeBool], ctx: &mut ExtractCtx<'_, '_>) {
    if is_compound_logic(cond) || matches!(cond, Expr::Between { .. }) {
        extract_pred_tree(cond, SqlBranchKind::WherePredicate, guards, ctx);
    } else {
        if expr_can_be_null(cond, ctx.env) {
            let unk_id = ctx.catalog.next_decision_id();
            let frag = render_expr_fragment(cond, ctx.qualify);
            ctx.catalog.push_sql(
                &mut ctx.stage.probes,
                (unk_id, SqlBranchKind::WherePredicate),
                "unknown",
                frag.clone(),
                format!("predicate `{frag}` is UNKNOWN (NULL)"),
                ProbeBool::guarded(guards, ProbeBool::IsNull(cond.clone())),
            );
        }
        extract_expr_branches(cond, guards, ctx);
    }
}

fn collect_merge_clause_probes(
    stmt: &MergeStmt,
    preds: &MergeMatchPreds,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let mut matched = MergeBucketState::new(preds.is_matched.clone());
    let mut by_target = MergeBucketState::new(preds.not_matched_by_target.clone());
    let mut by_source = MergeBucketState::new(preds.not_matched_by_source.clone());
    let mut ret_arms: Vec<MergeReturningArm> = Vec::new();

    let decision_id = if stmt.clauses.is_empty() {
        0
    } else {
        catalog.next_decision_id()
    };

    {
        let mut ctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage,
        };
        for (i, clause) in stmt.clauses.iter().enumerate() {
            let (bucket, label) = match clause.kind {
                MergeMatchKind::Matched => (&mut matched, "matched"),
                MergeMatchKind::NotMatchedByTarget => (&mut by_target, "unmatched"),
                MergeMatchKind::NotMatchedBySource => (&mut by_source, "not_matched_by_source"),
            };
            collect_single_merge_clause(
                i,
                clause,
                (decision_id, label),
                bucket,
                &mut ctx,
                &mut ret_arms,
            );
        }
        push_merge_fallthroughs(decision_id, [&matched, &by_target, &by_source], &mut ctx);
    }

    append_merge_returning_probes(stmt, &ret_arms, env, catalog, stage);
}

fn collect_single_merge_clause(
    idx: usize,
    clause: &MergeClause,
    meta: (u32, &str),
    bucket: &mut MergeBucketState,
    ctx: &mut ExtractCtx<'_, '_>,
    ret_arms: &mut Vec<MergeReturningArm>,
) {
    let (decision_id, label) = meta;
    bucket.had_clause = true;
    let base_guards: Vec<ProbeBool> = if bucket.has_unconditional {
        vec![ProbeBool::Not(Box::new(ProbeBool::True))]
    } else {
        bucket.guards.clone()
    };
    let (frag, arm_probe, action_guards) = if let Some(cond) = &clause.condition {
        let cond_frag = render_expr_fragment(cond, ctx.qualify);
        let mut ag = base_guards.clone();
        ag.push(ProbeBool::IsTrue(cond.clone()));
        (
            format!("{} AND {cond_frag}", clause.kind.as_sql()),
            ProbeBool::guarded(&base_guards, ProbeBool::IsTrue(cond.clone())),
            ag,
        )
    } else {
        (
            clause.kind.as_sql().to_owned(),
            collapse_guards(&base_guards),
            base_guards.clone(),
        )
    };
    ctx.catalog.push_sql(
        &mut ctx.stage.probes,
        (decision_id, SqlBranchKind::MergeArm),
        format!("clause[{idx}]:{label}"),
        frag,
        format!("MERGE clause[{idx}] {} taken", clause.kind.as_sql()),
        arm_probe,
    );
    if let Some(cond) = &clause.condition {
        extract_merge_cond_branches(cond, &base_guards, ctx);
        if !bucket.has_unconditional {
            bucket.guards.push(ProbeBool::IsNotTrue(cond.clone()));
        }
    } else {
        bucket.has_unconditional = true;
    }
    match &clause.action {
        MergeAction::Update { sets } => {
            extract_merge_val_exprs(sets, &action_guards, ctx);
            ret_arms.push((action_guards, "UPDATE", build_merge_val_map(sets)));
        }
        MergeAction::Insert { columns } => {
            extract_merge_val_exprs(columns, &action_guards, ctx);
            ret_arms.push((action_guards, "INSERT", build_merge_val_map(columns)));
        }
        MergeAction::Delete => {
            ret_arms.push((action_guards, "DELETE", HashMap::new()));
        }
        MergeAction::DoNothing => {}
    }
}

fn push_merge_fallthroughs(
    decision_id: u32,
    buckets: [&MergeBucketState; 3],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    let specs = [
        ("matched_fallthrough", "WHEN MATCHED"),
        ("unmatched_fallthrough", "WHEN NOT MATCHED"),
        (
            "not_matched_by_source_fallthrough",
            "WHEN NOT MATCHED BY SOURCE",
        ),
    ];
    for (bucket, (outcome, kind_sql)) in buckets.into_iter().zip(specs) {
        if bucket.had_clause && !bucket.has_unconditional {
            ctx.catalog.push_sql(
                &mut ctx.stage.probes,
                (decision_id, SqlBranchKind::MergeArm),
                outcome,
                format!("{kind_sql} (no arm matched)"),
                format!("MERGE {kind_sql} fell through with no action taken"),
                collapse_guards(&bucket.guards),
            );
        }
    }
}

fn append_merge_returning_probes(
    stmt: &MergeStmt,
    ret_arms: &[MergeReturningArm],
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    stage: &mut StageProbes,
) {
    let mut ret_stage = StageProbes::default();
    {
        let mut rctx = ExtractCtx {
            env,
            qualify: true,
            skip_agg_internals: false,
            catalog,
            stage: &mut ret_stage,
        };
        for ret in &stmt.returning {
            if let MergeReturningItem::Expr { expr, .. } = ret {
                extract_expr_branches(expr, &[], &mut rctx);
            }
        }
    }
    if ret_stage.is_empty() {
        return;
    }
    let target_rels = [stmt.target_table.as_str(), "t"];
    append_transformed_stage(stage, ret_stage, |pb| {
        let mut arms: Vec<ProbeBool> = Vec::with_capacity(ret_arms.len());
        for (guards, act_name, col_map) in ret_arms {
            let rewritten =
                rewrite_probe_bool_post_image(&pb, &target_rels, col_map, Some(act_name));
            arms.push(ProbeBool::guarded(guards, rewritten));
        }
        match arms.len() {
            0 => ProbeBool::Not(Box::new(ProbeBool::True)),
            1 => arms.into_iter().next().unwrap_or(ProbeBool::True),
            _ => ProbeBool::Or(arms),
        }
    });
}

fn build_merge_val_map(items: &[(String, MergeValue)]) -> HashMap<String, Expr> {
    let mut map = HashMap::with_capacity(items.len());
    for (col, val) in items {
        let expr = match val {
            MergeValue::SourceCol(sc) => Expr::Column {
                table: Some("s".to_owned()),
                name: sc.clone(),
            },
            MergeValue::Expr(e) => e.clone(),
        };
        map.insert(col.clone(), expr);
    }
    map
}

fn extract_merge_val_exprs(
    items: &[(String, MergeValue)],
    guards: &[ProbeBool],
    ctx: &mut ExtractCtx<'_, '_>,
) {
    for (_, val) in items {
        if let MergeValue::Expr(e) = val {
            extract_expr_branches(e, guards, ctx);
        }
    }
}

pub(crate) fn write_custom_cte(w: &mut SqlWriter, cte: &CustomCte) {
    match cte {
        CustomCte::InsertSingle {
            name,
            columns,
            values,
        } => {
            w.push_str(name);
            w.push_str(" (");
            w.write_idents(columns);
            w.push_str(") AS (SELECT ");
            w.write_sep(values, ", ", write_insert_value);
            w.push_str(")");
        }
        CustomCte::InsertMany { name, stmt } => write_insert_many_source_cte(w, name, stmt),
        CustomCte::InsertFromSelect {
            name,
            columns,
            source,
        } => {
            w.push_str(name);
            w.push_str(" AS ");
            w.with_indented_parens(|w| {
                w.push_str("SELECT _raw.*, row_number() OVER () AS _cov_ord\nFROM ");
                w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(source)));
                w.push_str(" AS _raw");
                if !columns.is_empty() {
                    w.push_str("(");
                    w.write_idents(columns);
                    w.push_str(")");
                }
            });
        }
        CustomCte::NullsNotDistinctCheck {
            name,
            schema,
            table,
            target_columns,
        } => write_nulls_not_distinct_cte(w, name, schema.as_deref(), table, target_columns),
        CustomCte::DupDetect {
            name,
            src_name,
            target_columns,
            nnd_cte,
        } => write_dup_detect_cte(w, name, src_name, target_columns, nnd_cte.as_deref()),
        CustomCte::MergeSourceCte {
            name,
            source,
            include_marker,
        } => {
            w.push_str(name);
            w.push_str(if *include_marker {
                " AS (\n  SELECT true AS _cov_sp, _ms.* FROM "
            } else {
                " AS (\n  SELECT * FROM "
            });
            let _ = write_merge_source(w, source);
            w.push_str(" AS _ms\n)");
        }
    }
}

fn write_nulls_not_distinct_cte(
    w: &mut SqlWriter,
    name: &str,
    schema: Option<&str>,
    table: &str,
    target_columns: &[String],
) {
    let mut sorted_cols = target_columns.to_vec();
    sorted_cols.sort();
    let col_vals: Vec<Value> = sorted_cols.into_iter().map(Value::Text).collect();
    let qualified = qualify_table(schema, table);
    w.push_str(name);
    w.push_str(" AS (\n  SELECT EXISTS (\n    SELECT 1\n    FROM pg_catalog.pg_index AS _ix\n    WHERE _ix.indrelid = pg_catalog.to_regclass(");
    w.push_param(Value::Text(qualified), PgType::Text);
    w.push_str(")\n      AND _ix.indisunique\n      AND _ix.indnullsnotdistinct\n      AND _ix.indisvalid\n      AND (\n        SELECT array_agg(_a.attname::text ORDER BY _a.attname::text)\n        FROM unnest(_ix.indkey::int2[]) WITH ORDINALITY AS _u(attnum, ord)\n        JOIN pg_catalog.pg_attribute AS _a\n          ON _a.attrelid = _ix.indrelid AND _a.attnum = _u.attnum\n        WHERE _u.ord <= _ix.indnkeyatts\n      ) = ");
    w.push_array_bind(Value::Array(PgType::Text, col_vals), &PgType::Text, None);
    w.push_str("\n  ) AS nnd\n)");
}

fn write_dup_detect_cte(
    w: &mut SqlWriter,
    name: &str,
    src_name: &str,
    target_columns: &[String],
    nnd_cte: Option<&str>,
) {
    w.push_str(name);
    w.push_str(" AS (\n  SELECT s.*, (");
    if nnd_cte.is_some() {
        w.push_str("(_nnd.nnd OR (");
    }
    w.write_sep(target_columns, " AND ", |w, c| {
        w.push_str("s.");
        w.push_str(&quote_ident(c));
        w.push_str(" IS NOT NULL");
    });
    if nnd_cte.is_some() {
        w.push_str("))");
    }
    w.push_str(" AND row_number() OVER (PARTITION BY ");
    w.write_sep(target_columns, ", ", |w, c| {
        w.push_str("s.");
        w.push_str(&quote_ident(c));
    });
    w.push_str(" ORDER BY s._cov_ord) > 1) AS _cov_dup\n  FROM ");
    w.push_str(src_name);
    w.push_str(" AS s");
    if let Some(nnd) = nnd_cte {
        w.push_str("\n  CROSS JOIN ");
        w.push_str(nnd);
        w.push_str(" AS _nnd");
    }
    w.push_str("\n)");
}

fn write_insert_many_source_cte(w: &mut SqlWriter, name: &str, stmt: &InsertManyStmt) {
    let needs_values = stmt
        .column_types
        .iter()
        .any(|t| matches!(t, PgType::Array(_)))
        || stmt
            .column_defaults
            .iter()
            .any(|d| matches!(d, Some((_, None))));
    w.push_str(name);
    w.push_str(" AS ");
    w.with_indented_parens(|w| {
        if needs_values {
            write_insert_many_values_cte(w, stmt);
        } else {
            write_insert_many_unnest_cte(w, stmt);
        }
    });
}

fn write_insert_many_values_cte(w: &mut SqlWriter, stmt: &InsertManyStmt) {
    let row_count = stmt.column_arrays.first().map_or(0, Vec::len);
    w.push_str("SELECT _v.*, row_number() OVER () AS _cov_ord\nFROM (VALUES ");
    for row_idx in 0..row_count {
        if row_idx > 0 {
            w.push_str(", ");
        }
        w.push_str("(");
        for (col_idx, (ty, arr)) in stmt
            .column_types
            .iter()
            .zip(stmt.column_arrays.iter())
            .enumerate()
        {
            if col_idx > 0 {
                w.push_str(", ");
            }
            if let Some(Some((provided, def_sql))) = stmt.column_defaults.get(col_idx) {
                if !provided[row_idx] {
                    if let Some(sql) = def_sql {
                        w.push_str("(");
                        w.push_str(sql);
                        w.push_str(")::");
                        w.push_str(&ty.sql_name());
                    } else {
                        w.push_str("NULL::");
                        w.push_str(&ty.sql_name());
                    }
                    continue;
                }
            }
            w.push_param(arr[row_idx].clone(), ty.clone());
        }
        w.push_str(")");
    }
    w.push_str(") AS _v(");
    w.write_idents(&stmt.columns);
    w.push_str(")");
}

fn write_insert_many_unnest_cte(w: &mut SqlWriter, stmt: &InsertManyStmt) {
    let has_default_masks = stmt
        .column_defaults
        .iter()
        .any(|d| matches!(d, Some((_, Some(_)))));
    if !has_default_masks {
        w.push_str("SELECT ");
        for (i, col) in stmt.columns.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str("u.");
            w.push_str(&quote_ident(col));
        }
        w.push_str(", u._cov_ord\nFROM unnest(");
        for (i, (ty, arr)) in stmt
            .column_types
            .iter()
            .zip(stmt.column_arrays.iter())
            .enumerate()
        {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
        }
        w.push_str(") WITH ORDINALITY AS u(");
        w.write_idents(&stmt.columns);
        w.push_str(", _cov_ord)");
        return;
    }

    let mut ibuf = itoa::Buffer::new();
    w.push_str("SELECT ");
    for (i, col) in stmt.columns.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        let idx_str = ibuf.format(i);
        if let Some(Some((_, Some(def_sql)))) = stmt.column_defaults.get(i) {
            w.push_str("CASE WHEN u.p");
            w.push_str(idx_str);
            w.push_str(" THEN u.c");
            w.push_str(idx_str);
            w.push_str(" ELSE (");
            w.push_str(def_sql);
            w.push_str(") END AS ");
            w.push_str(&quote_ident(col));
        } else {
            w.push_str("u.c");
            w.push_str(idx_str);
            w.push_str(" AS ");
            w.push_str(&quote_ident(col));
        }
    }
    w.push_str(", u._cov_ord\nFROM unnest(");
    let mut unnest_arg_count = 0usize;
    for (i, (ty, arr)) in stmt
        .column_types
        .iter()
        .zip(stmt.column_arrays.iter())
        .enumerate()
    {
        if unnest_arg_count > 0 {
            w.push_str(", ");
        }
        w.push_array_bind(Value::Array(ty.clone(), arr.clone()), ty, None);
        unnest_arg_count += 1;
        if let Some(Some((provided, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(", ");
            let mask_vals: Vec<Value> = provided.iter().copied().map(Value::Bool).collect();
            w.push_param(
                Value::Array(PgType::Bool, mask_vals),
                PgType::Array(Box::new(PgType::Bool)),
            );
            unnest_arg_count += 1;
        }
    }
    w.push_str(") WITH ORDINALITY AS u(");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        let idx_str = ibuf.format(i);
        w.push_str("c");
        w.push_str(idx_str);
        if let Some(Some((_, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(", p");
            w.push_str(idx_str);
        }
    }
    w.push_str(", _cov_ord)");
}

pub(crate) fn write_custom_from(w: &mut SqlWriter, from: &CustomFrom) {
    match from {
        CustomFrom::CteAlias { cte, alias } => {
            w.push_str("\nFROM ");
            w.push_str(cte);
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
        CustomFrom::SrcLeftJoinTarget {
            src_cte,
            target_schema,
            target_table,
            target_alias,
            on_pairs,
            on_never,
            target_filter,
            nnd_cte,
            full_outer,
        } => write_src_left_join_target(
            w,
            (src_cte, nnd_cte.as_deref()),
            (target_schema.as_deref(), target_table, target_alias),
            on_pairs,
            target_filter.as_ref(),
            (*full_outer, *on_never),
        ),
        CustomFrom::Subquery { ast, alias } => {
            w.push_str("\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
            w.push_str(" AS ");
            w.push_str(alias);
        }
    }
}

fn write_src_left_join_target(
    w: &mut SqlWriter,
    src: (&str, Option<&str>),
    target: (Option<&str>, &str, &str),
    on_pairs: &[(String, String)],
    target_filter: Option<&Expr>,
    flags: (bool, bool),
) {
    let (src_cte, nnd_cte) = src;
    let (target_schema, target_table, target_alias) = target;
    let (full_outer, on_never) = flags;
    w.push_str("\nFROM ");
    w.push_str(src_cte);
    w.push_str(" AS s");
    if let Some(nnd) = nnd_cte {
        w.push_str("\nCROSS JOIN ");
        w.push_str(nnd);
        w.push_str(" AS _nnd");
    }
    w.push_str(if full_outer {
        "\nFULL OUTER JOIN "
    } else {
        "\nLEFT JOIN "
    });
    w.push_str(&qualify_table(target_schema, target_table));
    w.push_str(" AS ");
    w.push_str(&quote_ident(target_alias));
    w.push_str(" ON ");
    if on_never {
        w.push_str("FALSE");
    } else if nnd_cte.is_some() {
        w.push_str("((_nnd.nnd AND (");
        write_on_pairs(w, target_alias, on_pairs, " IS NOT DISTINCT FROM ");
        w.push_str(")) OR (NOT _nnd.nnd AND (");
        write_on_pairs(w, target_alias, on_pairs, " = ");
        w.push_str(")))");
    } else {
        write_on_pairs(w, target_alias, on_pairs, " = ");
    }
    if !on_never {
        if let Some(tf) = target_filter {
            w.push_str(" AND (");
            w.write_expr(tf, 0, true);
            w.push_str(")");
        }
    }
}

fn write_on_pairs(w: &mut SqlWriter, target_alias: &str, pairs: &[(String, String)], op: &str) {
    w.write_sep(pairs, " AND ", |w, (tcol, scol)| {
        w.push_str(&quote_ident(target_alias));
        w.push_str(".");
        w.push_str(&quote_ident(tcol));
        w.push_str(op);
        w.push_str("s.");
        w.push_str(&quote_ident(scol));
    });
}
