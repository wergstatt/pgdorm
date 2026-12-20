//! Coverage probe collectors for `SetOp` (`UNION`/`INTERSECT`/`EXCEPT`) and `WITH [RECURSIVE]`.

use std::collections::{HashMap, HashSet};

use super::{compile_correlated_laterals, CustomFrom, ProbePlan, ProbeStage};
use crate::ast::{Expr, SelectItem, SelectStmt};
use crate::compose::{CteDef, QueryAst, SetOpKind, SetOpStmt, WithStmt};
use crate::coverage::extract::{
    extract_expr_branches, BranchCatalog, ExtractCtx, ProbeBool, StageProbes,
};
use crate::coverage::nullability::{register_cte_nullability, NullabilityEnv};
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

/// Collect probe stages for `UNION` / `INTERSECT` / `EXCEPT` and both operand ASTs.
pub(crate) fn collect_set_op_probe_with_outer(
    stmt: &SetOpStmt,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut set_probes: Vec<(usize, ProbeBool)> = Vec::new();
    let mut gates: Vec<ProbeBool> = Vec::new();
    let op_sql = stmt.op.as_sql();
    let left_clean = strip_locks_in_ast(&stmt.left);
    let right_clean = strip_locks_in_ast(&stmt.right);
    let mut right_gate_slot: Option<usize> = None;

    match stmt.op {
        SetOpKind::Union | SetOpKind::UnionAll => {
            right_gate_slot = collect_set_op_union_probes(
                stmt,
                &left_clean,
                &right_clean,
                catalog,
                (&mut set_probes, &mut gates),
            );
        }
        SetOpKind::Intersect | SetOpKind::IntersectAll => {
            let decision_id = catalog.next_decision_id();
            let (inter_op, diff_op) = if stmt.op == SetOpKind::IntersectAll {
                (SetOpKind::IntersectAll, SetOpKind::ExceptAll)
            } else {
                (SetOpKind::Intersect, SetOpKind::Except)
            };
            let inter = make_set_op_ast(inter_op, &left_clean, &right_clean);
            let left_only = make_set_op_ast(diff_op, &left_clean, &right_clean);
            let right_only = make_set_op_ast(diff_op, &right_clean, &left_clean);
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "matched",
                op_sql,
                format!("{op_sql} intersection non-empty"),
                ProbeBool::ExistsAst(Box::new(inter)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "left_only",
                op_sql,
                format!("{op_sql} rows only in left arm"),
                ProbeBool::ExistsAst(Box::new(left_only)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "right_only",
                op_sql,
                format!("{op_sql} rows only in right arm"),
                ProbeBool::ExistsAst(Box::new(right_only)),
            );
        }
        SetOpKind::Except | SetOpKind::ExceptAll => {
            let decision_id = catalog.next_decision_id();
            let (kept_op, excl_op) = if stmt.op == SetOpKind::ExceptAll {
                (SetOpKind::ExceptAll, SetOpKind::IntersectAll)
            } else {
                (SetOpKind::Except, SetOpKind::Intersect)
            };
            let kept = make_set_op_ast(kept_op, &left_clean, &right_clean);
            let excluded = make_set_op_ast(excl_op, &left_clean, &right_clean);
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "kept",
                op_sql,
                format!("{op_sql} kept rows from left arm"),
                ProbeBool::ExistsAst(Box::new(kept)),
            );
            catalog.push_sql(
                &mut set_probes,
                (decision_id, SqlBranchKind::SetOpBranch),
                "excluded",
                op_sql,
                format!("{op_sql} excluded rows matched in right arm"),
                ProbeBool::ExistsAst(Box::new(excluded)),
            );
        }
    }
    let stage_idx = plan.push_stage(ProbeStage::DirectBools { probes: set_probes }, gates);
    crate::coverage::collect_ast_probe_with_outer(&stmt.left, outer_env, schema, catalog, plan);
    let prev_gate = plan.active_gate;
    if let Some(slot) = right_gate_slot {
        plan.active_gate = Some((stage_idx, slot));
    }
    crate::coverage::collect_ast_probe_with_outer(&stmt.right, outer_env, schema, catalog, plan);
    plan.active_gate = prev_gate;
    collect_set_op_order_by_probes(stmt, (&left_clean, &right_clean), schema, catalog, plan);
}

fn collect_set_op_order_by_probes(
    stmt: &SetOpStmt,
    arms: (&QueryAst, &QueryAst),
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    if stmt.order_by.iter().all(|ob| ob.expr.is_none()) {
        return;
    }
    let ob_env = NullabilityEnv {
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
    let mut ob_stage = StageProbes::default();
    {
        let mut ctx = ExtractCtx {
            env: &ob_env,
            qualify: false,
            skip_agg_internals: false,
            catalog,
            stage: &mut ob_stage,
        };
        for ob in &stmt.order_by {
            if let Some(e) = &ob.expr {
                extract_expr_branches(e, &[], &mut ctx);
            }
        }
    }
    let laterals = compile_correlated_laterals(ob_stage.correlated, &ob_env, schema, catalog, plan);
    if ob_stage.probes.is_empty()
        && ob_stage.gates.is_empty()
        && laterals.is_empty()
        && ob_stage.subqueries.is_empty()
    {
        return;
    }
    let (left_clean, right_clean) = arms;
    let combined = make_set_op_ast(stmt.op, left_clean, right_clean);
    let stage_idx = plan.push_stage(
        ProbeStage::DmlCustomCtes {
            ctes: Vec::new(),
            from_sql: CustomFrom::Subquery {
                ast: Box::new(combined),
                alias: "_cov_so",
            },
            probes: ob_stage.probes,
            laterals,
            qualify: false,
            table_aliases: Vec::new(),
            default_schema: None,
        },
        ob_stage.gates,
    );
    plan.collect_deferred_subqueries(ob_stage.subqueries, stage_idx, schema, catalog);
}

fn collect_set_op_union_probes(
    stmt: &SetOpStmt,
    left_clean: &QueryAst,
    right_clean: &QueryAst,
    catalog: &mut BranchCatalog,
    out: (&mut Vec<(usize, ProbeBool)>, &mut Vec<ProbeBool>),
) -> Option<usize> {
    let (set_probes, gates) = out;
    let decision_id = catalog.next_decision_id();
    let op_sql = stmt.op.as_sql();
    let union_all_lim = if stmt.op == SetOpKind::UnionAll && stmt.order_by.is_empty() {
        stmt.limit
    } else {
        None
    };
    let left_probe = if union_all_lim.is_some_and(|l| l <= 0) {
        ProbeBool::Not(Box::new(ProbeBool::True))
    } else {
        ProbeBool::ExistsAst(Box::new(left_clean.clone()))
    };
    let mut right_gate_slot = None;
    let right_probe = match union_all_lim {
        Some(lim) if lim <= 0 => {
            gates.push(ProbeBool::Not(Box::new(ProbeBool::True)));
            right_gate_slot = Some(gates.len());
            ProbeBool::Not(Box::new(ProbeBool::True))
        }
        Some(lim) => {
            let gate = ProbeBool::LtInt8Count {
                ast: Box::new(left_clean.clone()),
                limit: lim,
            };
            gates.push(gate.clone());
            right_gate_slot = Some(gates.len());
            ProbeBool::guarded(&[gate], ProbeBool::ExistsAst(Box::new(right_clean.clone())))
        }
        None => ProbeBool::ExistsAst(Box::new(right_clean.clone())),
    };
    catalog.push_sql(
        set_probes,
        (decision_id, SqlBranchKind::SetOpBranch),
        "left_non_empty",
        op_sql,
        format!("{op_sql} left arm produced rows"),
        left_probe,
    );
    catalog.push_sql(
        set_probes,
        (decision_id, SqlBranchKind::SetOpBranch),
        "right_non_empty",
        op_sql,
        format!("{op_sql} right arm produced rows"),
        right_probe,
    );
    right_gate_slot
}

fn make_set_op_ast(op: SetOpKind, left: &QueryAst, right: &QueryAst) -> QueryAst {
    QueryAst::SetOp(Box::new(SetOpStmt {
        op,
        left: left.clone(),
        right: right.clone(),
        order_by: Vec::new(),
        limit: None,
        tag: None,
    }))
}

/// Collect probe stages for `WITH [RECURSIVE] ... <main>`.
pub(crate) fn collect_with_probe_with_outer(
    stmt: &WithStmt,
    outer_env: Option<&NullabilityEnv<'_>>,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut rec_probes: Vec<(usize, ProbeBool)> = Vec::new();
    let mut probed_steps: Vec<Option<QueryAst>> = Vec::with_capacity(stmt.ctes.len());
    for cte in &stmt.ctes {
        plan.user_ctes.push(cte.clone());
        let mut probed_step = None;
        if cte.recursive {
            if let Some((_, step)) = &cte.recursive_step {
                let eff_step = if let Some(cyc) = &cte.cycle {
                    let nc_name = format!("_cov_nc_{}", cte.name);
                    plan.user_ctes
                        .push(build_non_cycle_cte(&nc_name, &cte.name, &cyc.set_column));
                    rewrite_cte_ref_in_ast(step, &cte.name, &nc_name)
                } else {
                    step.clone()
                };
                let decision_id = catalog.next_decision_id();
                let frag = format!("WITH RECURSIVE {}", cte.name);
                catalog.push_sql(
                    &mut rec_probes,
                    (decision_id, SqlBranchKind::RecursiveCte),
                    "base_step",
                    frag.clone(),
                    format!("recursive CTE `{}` base step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(&cte.base))),
                );
                catalog.push_sql(
                    &mut rec_probes,
                    (decision_id, SqlBranchKind::RecursiveCte),
                    "recursive_step",
                    frag.clone(),
                    format!("recursive CTE `{}` recursive step produced rows", cte.name),
                    ProbeBool::ExistsAst(Box::new(strip_locks_in_ast(&eff_step))),
                );
                if let Some(cyc) = &cte.cycle {
                    catalog.push_sql(
                        &mut rec_probes,
                        (decision_id, SqlBranchKind::RecursiveCte),
                        "cycle_detected",
                        frag,
                        format!("recursive CTE `{}` detected a cycle", cte.name),
                        ProbeBool::ExistsAst(Box::new(build_cycle_detect_ast(
                            &cte.name,
                            &cyc.set_column,
                        ))),
                    );
                }
                probed_step = Some(eff_step);
            }
        }
        probed_steps.push(probed_step);
    }
    let mut cur_schema = schema.clone();
    let prev_active_len = plan.active_ctes.len();
    for (cte, probed_step) in stmt.ctes.iter().zip(probed_steps.iter()) {
        crate::coverage::collect_ast_probe(&cte.base, &cur_schema, catalog, plan);
        register_cte_nullability(cte, outer_env, &mut cur_schema, &plan.active_ctes);
        plan.active_ctes.push(cte.name.clone());
        if cte.recursive && cte.cycle.is_some() {
            plan.active_ctes.push(format!("_cov_nc_{}", cte.name));
        }
        if let Some(step) = probed_step {
            crate::coverage::collect_ast_probe(step, &cur_schema, catalog, plan);
        } else if let Some((_, step)) = &cte.recursive_step {
            crate::coverage::collect_ast_probe(step, &cur_schema, catalog, plan);
        }
    }
    if !rec_probes.is_empty() {
        plan.push_stage(ProbeStage::DirectBools { probes: rec_probes }, Vec::new());
    }
    crate::coverage::collect_ast_probe_with_outer(
        &stmt.main,
        outer_env,
        &cur_schema,
        catalog,
        plan,
    );
    plan.active_ctes.truncate(prev_active_len);
}

fn build_non_cycle_cte(nc_name: &str, cte_name: &str, set_column: &str) -> CteDef {
    CteDef {
        name: nc_name.to_owned(),
        columns: Vec::new(),
        recursive: false,
        materialized: None,
        base: QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: cte_name.to_owned(),
            table_alias: None,
            is_cte_ref: true,
            unnest_from: None,
            from_source: None,
            items: vec![SelectItem::Expr {
                expr: Expr::Star,
                alias: None,
            }],
            joins: Vec::new(),
            filter: Some(Expr::IsBool {
                expr: Box::new(Expr::Column {
                    table: None,
                    name: set_column.to_owned(),
                }),
                expected: false,
                negated: false,
            }),
            group_by: Vec::new(),
            having: None,
            order_by: Vec::new(),
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        })),
        recursive_step: None,
        search: None,
        cycle: None,
    }
}

fn build_cycle_detect_ast(cte_name: &str, set_column: &str) -> QueryAst {
    QueryAst::Select(Box::new(SelectStmt {
        schema: None,
        table: cte_name.to_owned(),
        table_alias: None,
        is_cte_ref: true,
        unnest_from: None,
        from_source: None,
        items: vec![SelectItem::Expr {
            expr: Expr::Param {
                value: pgdorm_ir::Value::Int4(1),
                pg_type: pgdorm_ir::PgType::Int4,
            },
            alias: None,
        }],
        joins: Vec::new(),
        filter: Some(Expr::IsBool {
            expr: Box::new(Expr::Column {
                table: None,
                name: set_column.to_owned(),
            }),
            expected: true,
            negated: false,
        }),
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }))
}

fn rewrite_cte_ref_in_ast(ast: &QueryAst, old_name: &str, new_name: &str) -> QueryAst {
    struct CteRenamer<'a> {
        old: &'a str,
        new: &'a str,
    }
    impl crate::visit::AstMapper for CteRenamer<'_> {
        fn map_query_override(&mut self, ast: &QueryAst) -> Option<QueryAst> {
            match ast {
                QueryAst::Select(s) => {
                    let mut copy = (**s).clone();
                    if copy.table == self.old && copy.schema.is_none() {
                        copy.table = self.new.to_owned();
                        if copy.table_alias.is_none() {
                            copy.table_alias = Some(self.old.to_owned());
                        }
                    }
                    for j in &mut copy.joins {
                        if j.table == self.old && j.schema.is_none() {
                            j.table = self.new.to_owned();
                            if j.alias.is_none() {
                                j.alias = Some(self.old.to_owned());
                            }
                        }
                    }
                    Some(QueryAst::Select(Box::new(copy)))
                }
                QueryAst::SetOp(_) => None,
                other => Some(other.clone()),
            }
        }
    }
    crate::visit::map_query(
        ast,
        &mut CteRenamer {
            old: old_name,
            new: new_name,
        },
    )
}

pub(crate) fn strip_locks_in_ast(ast: &QueryAst) -> QueryAst {
    struct LockStripper;
    impl crate::visit::AstMapper for LockStripper {
        fn map_select_override(&mut self, s: &SelectStmt) -> SelectStmt {
            let mut copy = crate::visit::map_select(s, self);
            copy.for_lock = None;
            copy.tag = None;
            copy
        }
        fn map_subquery(&mut self, sub: &SelectStmt) -> SelectStmt {
            self.map_select_override(sub)
        }
    }
    match crate::visit::map_query(ast, &mut LockStripper) {
        QueryAst::SetOp(mut s) => {
            s.tag = None;
            QueryAst::SetOp(s)
        }
        QueryAst::With(mut w) => {
            w.tag = None;
            QueryAst::With(w)
        }
        other => other,
    }
}
