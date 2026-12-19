//! Correlated `LEFT JOIN LATERAL` and boolean-array probe SQL emitters.

use super::emit_plan::{
    write_false_bool_array, write_stage_body, write_stage_gates_only, write_user_cte, StageEmitMode,
};
use super::{CorrelatedLateral, ProbePlan, ProbeStage};
use crate::coverage::extract::{write_probe_bool, ProbeBool};
use crate::writer::SqlWriter;

pub(super) fn write_direct_bools(
    w: &mut SqlWriter,
    probes: &[(usize, ProbeBool)],
    gates: &[ProbeBool],
    mode: StageEmitMode,
) {
    w.push_str("SELECT ");
    if probes.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[");
        w.write_sep(probes, ", ", |w, (_, pb)| write_probe_bool(w, pb, false));
        w.push_str("]");
    }
    if let Some(alias) = mode.col_alias {
        w.push_str(" AS ");
        w.push_str(alias);
    }
    if !gates.is_empty() {
        w.push_str(", ARRAY[");
        w.write_sep(gates, ", ", |w, pb| write_probe_bool(w, pb, false));
        w.push_str("] AS ");
        w.push_str(mode.gate_alias);
    }
}

pub(super) fn write_filter_array_header(
    w: &mut SqlWriter,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    qualify: bool,
    mode: StageEmitMode,
) {
    let (probes, laterals, gates) = items;
    w.push_str("SELECT ");
    let has_laterals = laterals.iter().any(|l| !l.branch_indices.is_empty());
    if probes.is_empty() && !has_laterals {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[\n  ");
        let mut first = true;
        for (_, pb) in probes {
            if !first {
                w.push_str(",\n  ");
            }
            first = false;
            w.push_str("count(*) FILTER (WHERE ");
            write_probe_bool(w, pb, qualify);
            w.push_str(") > 0");
        }
        for (li, lat) in laterals.iter().enumerate() {
            for slot in 1..=lat.branch_indices.len() {
                if !first {
                    w.push_str(",\n  ");
                }
                first = false;
                w.push_str("coalesce(bool_or(_cov_lat");
                w.sql.push_str(w.itoa_buf.format(li));
                w.push_str("._cov_b[");
                w.sql.push_str(w.itoa_buf.format(slot));
                w.push_str("]), false)");
            }
        }
        w.push_str("\n]");
    }
    if let Some(alias) = mode.col_alias {
        w.push_str(" AS ");
        w.push_str(alias);
    }
    if !gates.is_empty() {
        w.push_str(", ARRAY[\n  ");
        w.write_sep(gates, ",\n  ", |w, pb| {
            w.push_str("count(*) FILTER (WHERE ");
            write_probe_bool(w, pb, qualify);
            w.push_str(") > 0");
        });
        w.push_str("\n] AS ");
        w.push_str(mode.gate_alias);
    }
}

pub(super) fn write_correlated_laterals(
    w: &mut SqlWriter,
    laterals: &[CorrelatedLateral],
    qualify: bool,
) {
    for (idx, lat) in laterals.iter().enumerate() {
        w.push_str("\nLEFT JOIN LATERAL ");
        if lat.guards.is_empty() {
            w.with_indented_parens(|w| {
                write_correlated_lateral_plan(w, &lat.plan, StageEmitMode::LATERAL_TABLE);
            });
        } else {
            // Gate correlated evaluation inside a short-circuiting CASE SubPlan so PostgreSQL
            // never scans the inner relation for outer rows filtered out by earlier predicates
            // (`LEFT JOIN LATERAL (...) ON <guard>` runs the lateral before the join filter).
            w.with_indented_parens(|w| {
                w.push_str("SELECT CASE WHEN ");
                write_lateral_guards(w, &lat.guards, qualify);
                w.push_str(" THEN ");
                w.with_indented_parens(|w| {
                    write_correlated_lateral_plan(w, &lat.plan, StageEmitMode::LATERAL_SCALAR);
                });
                w.push_str(" END AS _cov_b");
            });
        }
        w.push_str(" AS _cov_lat");
        w.sql.push_str(w.itoa_buf.format(idx));
        w.push_str(" ON TRUE");
    }
}

pub(super) fn write_lateral_guards(w: &mut SqlWriter, guards: &[ProbeBool], qualify: bool) {
    w.push_str("(");
    match guards {
        [single] => write_probe_bool(w, single, qualify),
        many => write_probe_bool(w, &ProbeBool::guarded(many, ProbeBool::True), qualify),
    }
    w.push_str(")");
}

pub(super) fn write_correlated_lateral_plan(
    w: &mut SqlWriter,
    plan: &ProbePlan,
    mode: StageEmitMode,
) {
    let prev_cte_len = w.cte_names.len();
    if !plan.user_ctes.is_empty() {
        let any_recursive = plan.user_ctes.iter().any(|c| c.recursive);
        w.push_str(if any_recursive {
            "WITH RECURSIVE "
        } else {
            "WITH "
        });
        for cte in &plan.user_ctes {
            w.cte_names.push(cte.name.clone());
        }
        for (idx, cte) in plan.user_ctes.iter().enumerate() {
            if idx > 0 {
                w.push_str(",\n");
            }
            write_user_cte(w, cte);
        }
        w.push_str("\n");
    }
    if plan.stages.len() == 1 && plan.stages[0].gates.is_empty() && plan.stages[0].guard.is_none() {
        write_stage_body(w, &plan.stages[0].stage, &[], mode);
        w.cte_names.truncate(prev_cte_len);
        return;
    }
    w.push_str("SELECT ");
    for idx in 0..plan.stages.len() {
        if idx > 0 {
            w.push_str(" || ");
        }
        w.push_str("_cov_lp");
        w.sql.push_str(w.itoa_buf.format(idx));
        w.push_str("._cov_b");
    }
    if let Some(alias) = mode.col_alias {
        w.push_str(" AS ");
        w.push_str(alias);
    }
    for (idx, ps) in plan.stages.iter().enumerate() {
        w.push_str(if idx == 0 {
            "\nFROM LATERAL "
        } else {
            "\nCROSS JOIN LATERAL "
        });
        w.with_indented_parens(|w| match ps.guard {
            Some((src_idx, slot)) => {
                write_guarded_lateral_stage(w, &ps.stage, &ps.gates, src_idx, slot);
            }
            None => write_stage_body(w, &ps.stage, &ps.gates, StageEmitMode::LATERAL_TABLE),
        });
        w.push_str(" AS _cov_lp");
        w.sql.push_str(w.itoa_buf.format(idx));
    }
    w.cte_names.truncate(prev_cte_len);
}

pub(super) fn write_guarded_lateral_stage(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    gates: &[ProbeBool],
    src_idx: usize,
    slot: usize,
) {
    let n_probes = stage.probe_count();
    let n_gates = gates.len();
    w.push_str("SELECT CASE WHEN _cov_lp");
    w.sql.push_str(w.itoa_buf.format(src_idx));
    w.push_str("._cov_g[");
    w.sql.push_str(w.itoa_buf.format(slot));
    w.push_str("] THEN ");
    w.with_indented_parens(|w| {
        write_stage_body(w, stage, &[], StageEmitMode::LATERAL_SCALAR);
    });
    w.push_str(" ELSE ");
    write_false_bool_array(w, n_probes);
    w.push_str(" END AS _cov_b");
    if n_gates > 0 {
        w.push_str(",\n  CASE WHEN _cov_lp");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str("._cov_g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| write_stage_gates_only(w, stage, gates, true));
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_gates);
        w.push_str(" END AS _cov_g");
    }
}
