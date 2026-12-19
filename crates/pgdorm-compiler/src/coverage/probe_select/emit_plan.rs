//! Multi-stage `CTE` probe-plan emitter and stage-body dispatcher.

use super::emit_laterals::{
    write_correlated_laterals, write_direct_bools, write_filter_array_header,
};
use super::emit_stages::{
    write_bounded_stage, write_flat_select_stage, write_grouped_stage, write_window_stage,
};
use super::strip_locks_in_ast;
use super::{CorrelatedLateral, ProbePlan, ProbeStage};
use crate::compose::{write_cte_def, write_query_ast, CteDef};
use crate::coverage::extract::ProbeBool;
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::SqlWriter;

#[derive(Clone, Copy)]
pub(super) struct StageEmitMode {
    pub(super) col_alias: Option<&'static str>,
    pub(super) gate_alias: &'static str,
    pub(super) in_lateral: bool,
}

impl StageEmitMode {
    const TOP_SINGLE: Self = Self {
        col_alias: None,
        gate_alias: "g",
        in_lateral: false,
    };
    const TOP_CTE: Self = Self {
        col_alias: Some("b"),
        gate_alias: "g",
        in_lateral: false,
    };
    pub(super) const LATERAL_TABLE: Self = Self {
        col_alias: Some("_cov_b"),
        gate_alias: "_cov_g",
        in_lateral: true,
    };
    pub(super) const LATERAL_SCALAR: Self = Self {
        col_alias: None,
        gate_alias: "_cov_g",
        in_lateral: true,
    };
}

/// Emit a complete `ProbePlan` into a single 1-RTT `CompiledQuery` (`op_tag = None`, uncacheable).
pub(crate) fn emit_probe_plan(
    plan: &ProbePlan,
) -> Option<(crate::writer::CompiledQuery, Vec<usize>)> {
    let mut indices = Vec::new();
    for ps in &plan.stages {
        indices.extend(ps.stage.probe_indices());
    }
    if indices.is_empty() && plan.attempted_count_source.is_none() {
        return None;
    }

    let mut w = SqlWriter::new_probe();

    let single_flat = plan.user_ctes.is_empty()
        && plan.stages.len() == 1
        && plan.attempted_count_source.is_none()
        && !plan.stages[0].stage.has_custom_ctes()
        && plan.stages[0].gates.is_empty()
        && plan.stages[0].guard.is_none();

    if single_flat {
        write_stage_body(
            &mut w,
            &plan.stages[0].stage,
            &[],
            StageEmitMode::TOP_SINGLE,
        );
        return Some((w.finish(), indices));
    }

    if plan.stages.is_empty() {
        if let Some(src) = &plan.attempted_count_source {
            w.push_str("SELECT ARRAY[]::boolean[], count(*)::int8\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(src)));
            w.push_str(" AS _cov_cnt");
            return Some((w.finish(), indices));
        }
    }

    emit_multi_stage_cte(&mut w, plan);
    Some((w.finish(), indices))
}

fn emit_multi_stage_cte(w: &mut SqlWriter, plan: &ProbePlan) {
    let any_recursive = plan.user_ctes.iter().any(|c| c.recursive);
    w.push_str(if any_recursive {
        "WITH RECURSIVE "
    } else {
        "WITH "
    });

    for cte in &plan.user_ctes {
        w.cte_names.push(cte.name.clone());
    }

    let mut first_cte = true;
    for cte in &plan.user_ctes {
        if !first_cte {
            w.push_str(",\n");
        }
        first_cte = false;
        write_user_cte(w, cte);
    }

    let mut stage_names: Vec<String> = Vec::with_capacity(plan.stages.len());
    for (idx, ps) in plan.stages.iter().enumerate() {
        if let ProbeStage::DmlCustomCtes { ctes, .. } = &ps.stage {
            for custom in ctes {
                if !first_cte {
                    w.push_str(",\n");
                }
                first_cte = false;
                crate::coverage::probe_dml::write_custom_cte(w, custom);
            }
        }
        if !first_cte {
            w.push_str(",\n");
        }
        first_cte = false;
        let name = format!("_cov_p{idx}");
        w.push_str(&name);
        w.push_str(" AS ");
        w.with_indented_parens(|w| match ps.guard {
            Some((src_idx, slot)) => {
                write_guarded_stage_body(w, &ps.stage, &ps.gates, src_idx, slot);
            }
            None => write_stage_body(w, &ps.stage, &ps.gates, StageEmitMode::TOP_CTE),
        });
        stage_names.push(name);
    }

    if let Some(src) = &plan.attempted_count_source {
        if !first_cte {
            w.push_str(",\n");
        }
        w.push_str("_cov_cnt AS ");
        w.with_indented_parens(|w| {
            w.push_str("SELECT count(*)::int8 AS n\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, &strip_locks_in_ast(src)));
            w.push_str(" AS _cov_s");
        });
    }

    w.push_str("\nSELECT ");
    if stage_names.is_empty() {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.write_sep(&stage_names, " || ", |w, name| {
            w.push_str(name);
            w.push_str(".b");
        });
    }
    if plan.attempted_count_source.is_some() {
        w.push_str(", _cov_cnt.n");
    }
    w.push_str("\nFROM ");
    w.write_sep(&stage_names, ", ", |w, name| w.push_str(name));
    if plan.attempted_count_source.is_some() {
        if !stage_names.is_empty() {
            w.push_str(", ");
        }
        w.push_str("_cov_cnt");
    }
}

fn write_guarded_stage_body(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    gates: &[ProbeBool],
    src_idx: usize,
    slot: usize,
) {
    let n_probes = stage.probe_count();
    let n_gates = gates.len();
    if n_gates == 0 {
        w.push_str("SELECT CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| {
            write_stage_body(w, stage, &[], StageEmitMode::TOP_SINGLE);
        });
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_probes);
        w.push_str(" END AS b\nFROM _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
    } else {
        w.push_str("SELECT CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| {
            write_stage_body(w, stage, &[], StageEmitMode::TOP_SINGLE);
        });
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_probes);
        w.push_str(" END AS b,\n  CASE WHEN _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
        w.push_str(".g[");
        w.sql.push_str(w.itoa_buf.format(slot));
        w.push_str("] THEN ");
        w.with_indented_parens(|w| write_stage_gates_only(w, stage, gates, false));
        w.push_str(" ELSE ");
        write_false_bool_array(w, n_gates);
        w.push_str(" END AS g\nFROM _cov_p");
        w.sql.push_str(w.itoa_buf.format(src_idx));
    }
}

pub(super) fn write_false_bool_array(w: &mut SqlWriter, len: usize) {
    if len == 0 {
        w.push_str("ARRAY[]::boolean[]");
    } else {
        w.push_str("array_fill(false, ARRAY[");
        w.sql.push_str(w.itoa_buf.format(len));
        w.push_str("])");
    }
}

pub(super) fn write_stage_gates_only(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    gates: &[ProbeBool],
    in_lateral: bool,
) {
    let mode = StageEmitMode {
        col_alias: None,
        gate_alias: "g",
        in_lateral,
    };
    let as_probes: Vec<(usize, ProbeBool)> = gates.iter().cloned().enumerate().collect();
    write_stage_body_impl(w, stage, Some(&as_probes), &[], mode);
}

pub(super) fn write_user_cte(w: &mut SqlWriter, cte: &CteDef) {
    write_cte_def(w, cte, Some(&strip_locks_in_ast));
}

pub(super) fn write_stage_body(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    gates: &[ProbeBool],
    mode: StageEmitMode,
) {
    write_stage_body_impl(w, stage, None, gates, mode);
}

type StageProbeTuple<'a> = (
    &'a [(usize, ProbeBool)],
    &'a [CorrelatedLateral],
    &'a [ProbeBool],
);

fn pick_stage_probes<'a>(
    probes_override: Option<&'a [(usize, ProbeBool)]>,
    stage_probes: &'a [(usize, ProbeBool)],
    stage_lats: &'a [CorrelatedLateral],
    gates: &'a [ProbeBool],
) -> StageProbeTuple<'a> {
    match probes_override {
        Some(ov) => (ov, &[], &[]),
        None => (stage_probes, stage_lats, gates),
    }
}

pub(super) fn write_stage_body_impl(
    w: &mut SqlWriter,
    stage: &ProbeStage,
    probes_override: Option<&[(usize, ProbeBool)]>,
    gates: &[ProbeBool],
    mode: StageEmitMode,
) {
    match stage {
        ProbeStage::FlatSelect {
            stmt,
            probes,
            laterals,
            qualify,
            wrap_base,
            wrapped_joins,
        } => write_flat_select_stage(
            w,
            stmt,
            pick_stage_probes(probes_override, probes, laterals, gates),
            (*qualify, *wrap_base, wrapped_joins),
            mode,
        ),
        ProbeStage::GroupedSelect {
            stmt,
            probes,
            laterals,
            qualify,
            ungrouped_agg,
        } => write_grouped_stage(
            w,
            stmt,
            pick_stage_probes(probes_override, probes, laterals, gates),
            (*qualify, *ungrouped_agg),
            mode,
        ),
        ProbeStage::WindowQualify {
            stmt,
            probes,
            laterals,
            qualify,
            ungrouped_agg,
        } => write_window_stage(
            w,
            stmt,
            pick_stage_probes(probes_override, probes, laterals, gates),
            (*qualify, *ungrouped_agg),
            mode,
        ),
        ProbeStage::BoundedProj {
            stmt,
            probes,
            laterals,
            qualify,
            ungrouped_agg,
        } => write_bounded_stage(
            w,
            stmt,
            pick_stage_probes(probes_override, probes, laterals, gates),
            (*qualify, *ungrouped_agg),
            mode,
        ),
        ProbeStage::DirectBools { probes } => {
            let (p, _, g) = pick_stage_probes(probes_override, probes, &[], gates);
            write_direct_bools(w, p, g, mode);
        }
        ProbeStage::DmlFilter {
            schema,
            table,
            table_alias,
            extra_tables,
            probes,
            laterals,
            qualify,
        } => {
            let prev_schema = w.replace_default_schema(schema.clone());
            let picked = pick_stage_probes(probes_override, probes, laterals, gates);
            write_filter_array_header(w, picked, *qualify, mode);
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(schema.as_deref(), table));
            if let Some(alias) = table_alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(alias));
            }
            crate::emit::write_from_tables(w, ", ", extra_tables);
            write_correlated_laterals(w, picked.1, *qualify);
            w.default_schema = prev_schema;
        }
        ProbeStage::DmlCustomCtes {
            from_sql,
            probes,
            laterals,
            qualify,
            table_aliases,
            default_schema,
            ..
        } => {
            let prev_schema = w.replace_default_schema(default_schema.clone());
            let prev_aliases = std::mem::replace(&mut w.table_aliases, table_aliases.clone());
            let picked = pick_stage_probes(probes_override, probes, laterals, gates);
            write_filter_array_header(w, picked, *qualify, mode);
            crate::coverage::probe_dml::write_custom_from(w, from_sql);
            write_correlated_laterals(w, picked.1, *qualify);
            w.table_aliases = prev_aliases;
            w.default_schema = prev_schema;
        }
    }
}
