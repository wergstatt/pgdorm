//! Pre-mutation shadow probes for `UPDATE` and `DELETE`.

use super::{
    append_transformed_stage, build_update_post_map, extract_returning_exprs,
    push_dml_match_branches, push_optimistic_lock_branches, register_from_tables,
};
use crate::ast::{DeleteStmt, DmlOrigin, ExprOrigin, UpdateStmt, UpdateValue};
use crate::coverage::extract::{
    expr_has_origin, extract_clause_branches, extract_expr_branches, rewrite_probe_bool_post_image,
    strip_annotated_origin, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::probe_select::{compile_correlated_laterals, ProbePlan, ProbeStage};
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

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
    let is_opt_lock = stmt
        .filter
        .as_ref()
        .is_some_and(|e| expr_has_origin(e, &|o| matches!(o, ExprOrigin::OptimisticLock)));
    let is_shortcut_pk = !is_opt_lock
        && stmt
            .filter
            .as_ref()
            .is_some_and(|e| expr_has_origin(e, &|o| matches!(o, ExprOrigin::ShortcutPkMatch)));
    if is_opt_lock {
        push_optimistic_lock_branches(catalog, &stmt.table);
    } else if is_shortcut_pk {
        catalog.with_provenance(Some("shortcut_delete_by_pk".to_owned()), None, |catalog| {
            push_dml_match_branches(catalog, &stmt.table, "DELETE");
        });
    } else {
        push_dml_match_branches(catalog, &stmt.table, "DELETE");
    }
    let qualify = !stmt.using.is_empty() || stmt.table_alias.is_some();
    let mut env = NullabilityEnv::for_table(
        schema,
        stmt.schema.as_deref(),
        &stmt.table,
        stmt.table_alias.as_deref(),
    );
    register_from_tables(&mut env, &stmt.using, &plan.active_ctes);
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
    let mut stage = StageProbes::default();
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
