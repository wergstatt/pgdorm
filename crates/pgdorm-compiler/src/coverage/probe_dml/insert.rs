//! Pre-mutation shadow probes for `INSERT`, `INSERT ... VALUES` batches, and `INSERT ... SELECT`.

use std::collections::HashMap;

use super::on_conflict::{
    prepare_conflict_nulls_check, push_targeted_on_conflict_stage, push_targetless_on_conflict,
    OnConflictStageSpec,
};
use super::{append_transformed_stage, expr_target_cols_available};
use crate::ast::{
    Expr, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, ReturningItem,
};
use crate::coverage::extract::{
    extract_expr_branches, rewrite_probe_bool_post_image, BranchCatalog, ExtractCtx, ProbeBool,
    StageProbes,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::probe_select::{
    compile_correlated_laterals, CustomCte, CustomFrom, ProbePlan, ProbeStage,
};
use crate::coverage::types::{ResultDerivedRule, SchemaNullability};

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
            if let Some(expr) = item.expr() {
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

pub(super) fn has_returning_exprs(items: &[ReturningItem]) -> bool {
    items.iter().any(|it| it.expr().is_some())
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
            if let Some(expr) = item.expr() {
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

pub(super) fn build_source_alias_map(columns: &[String], alias: &str) -> HashMap<String, Expr> {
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
