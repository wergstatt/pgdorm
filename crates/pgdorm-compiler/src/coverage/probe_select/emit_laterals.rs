//! Correlated `LEFT JOIN LATERAL` and boolean-array probe SQL emitters.

use super::dedup_subqueries::{dedup_stage_subqueries, DedupSubquery, SubqueryAtom};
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
    let dedup = dedup_stage_subqueries(probes, &[], gates);
    let (eff_probes, eff_gates) = match &dedup {
        Some(d) => (d.probes.as_slice(), d.gates.as_slice()),
        None => (probes, gates),
    };
    w.push_str("SELECT ");
    if eff_probes.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("ARRAY[");
        w.write_sep(eff_probes, ", ", |w, (_, pb)| {
            write_probe_bool(w, pb, false)
        });
        w.push_str("]");
    }
    if let Some(alias) = mode.col_alias {
        w.push_str(" AS ");
        w.push_str(alias);
    }
    if !eff_gates.is_empty() {
        w.push_str(", ARRAY[");
        w.write_sep(eff_gates, ", ", |w, pb| write_probe_bool(w, pb, false));
        w.push_str("] AS ");
        w.push_str(mode.gate_alias);
    }
    if let Some(d) = &dedup {
        write_deduped_subquery_laterals(w, &d.sq_laterals, false, true);
    }
}

pub(super) fn write_filter_stage_with_from(
    w: &mut SqlWriter,
    items: (&[(usize, ProbeBool)], &[CorrelatedLateral], &[ProbeBool]),
    qualify: bool,
    dedup_enabled: bool,
    mode: StageEmitMode,
    write_from: impl FnOnce(&mut SqlWriter),
) {
    let (probes, laterals, gates) = items;
    let dedup = dedup_enabled
        .then(|| dedup_stage_subqueries(probes, laterals, gates))
        .flatten();
    let eff_items = match &dedup {
        Some(d) => (d.probes.as_slice(), laterals, d.gates.as_slice()),
        None => items,
    };
    write_filter_array_header(w, eff_items, qualify, mode);
    write_from(w);
    if let Some(d) = &dedup {
        write_deduped_subquery_laterals(w, &d.sq_laterals, qualify, false);
    }
    let lat_guards = dedup.as_ref().map(|d| d.lateral_guards.as_slice());
    write_correlated_laterals(w, laterals, lat_guards, qualify);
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

fn write_subquery_atom(w: &mut SqlWriter, atom: &SubqueryAtom, qualify: bool) {
    match atom {
        SubqueryAtom::BoolExpr(e) => {
            w.push_str("(");
            w.write_expr(e, 0, qualify);
            w.push_str(")");
        }
        SubqueryAtom::ScalarExpr(e) => w.write_expr(e, 0, qualify),
        SubqueryAtom::Probe(pb) => {
            w.push_str("(");
            write_probe_bool(w, pb, qualify);
            w.push_str(")");
        }
    }
}

fn write_deduped_subquery_laterals(
    w: &mut SqlWriter,
    sq_laterals: &[DedupSubquery],
    qualify: bool,
    start_with_from: bool,
) {
    for (idx, sq) in sq_laterals.iter().enumerate() {
        let is_first_from = start_with_from && idx == 0;
        w.push_str(if is_first_from {
            "\nFROM LATERAL "
        } else {
            "\nLEFT JOIN LATERAL "
        });
        w.with_indented_parens(|w| {
            if sq.guards.is_empty() {
                w.push_str("SELECT ");
                write_subquery_atom(w, &sq.atom, qualify);
                w.push_str(" AS _v");
            } else {
                w.push_str("SELECT CASE WHEN ");
                write_lateral_guards(w, &sq.guards, qualify);
                w.push_str(" THEN ");
                write_subquery_atom(w, &sq.atom, qualify);
                w.push_str(match &sq.atom {
                    SubqueryAtom::BoolExpr(_) | SubqueryAtom::Probe(_) => " ELSE false END AS _v",
                    SubqueryAtom::ScalarExpr(_) => " END AS _v",
                });
            }
        });
        w.push_str(" AS _cov_sq");
        w.sql.push_str(w.itoa_buf.format(idx));
        if !is_first_from {
            w.push_str(" ON TRUE");
        }
    }
}

pub(super) fn write_correlated_laterals(
    w: &mut SqlWriter,
    laterals: &[CorrelatedLateral],
    guards_override: Option<&[Vec<ProbeBool>]>,
    qualify: bool,
) {
    for (idx, lat) in laterals.iter().enumerate() {
        let guards = guards_override
            .and_then(|ov| ov.get(idx))
            .map_or(lat.guards.as_slice(), Vec::as_slice);
        w.push_str("\nLEFT JOIN LATERAL ");
        if guards.is_empty() {
            w.with_indented_parens(|w| {
                write_correlated_lateral_plan(w, &lat.plan, StageEmitMode::LATERAL_TABLE);
            });
        } else {
            // Gate correlated evaluation inside a short-circuiting CASE SubPlan so PostgreSQL
            // never scans the inner relation for outer rows filtered out by earlier predicates
            // (`LEFT JOIN LATERAL (...) ON <guard>` runs the lateral before the join filter).
            w.with_indented_parens(|w| {
                w.push_str("SELECT CASE WHEN ");
                write_lateral_guards(w, guards, qualify);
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
