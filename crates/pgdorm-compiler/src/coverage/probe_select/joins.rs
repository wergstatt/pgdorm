//! Outer- and inner-join matched/unmatched coverage branch extraction.

use super::{ProbePlan, ProbeStage};
use crate::ast::{FromSource, JoinClause, JoinKind, JoinOrigin, SelectStmt};
use crate::coverage::extract::{BranchCatalog, ProbeBool};
use crate::coverage::nullability::is_cte_relation;
use crate::coverage::types::{SchemaNullability, SqlBranchKind};

pub(super) fn extract_outer_join_branches(
    stmt: &SelectStmt,
    qualify: bool,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
    plan: &mut ProbePlan,
) -> (bool, Vec<bool>) {
    let mut wrap_base = false;
    let mut wrapped_joins = vec![false; stmt.joins.len()];
    let active_ctes = plan.active_ctes.clone();
    let base_alias = match &stmt.from_source {
        Some(FromSource::Function { alias, .. }) => alias.as_str(),
        None => stmt.table_alias.as_deref().unwrap_or(&stmt.table),
    };
    let base_nn = if stmt.unnest_from.is_none()
        && stmt.from_source.is_none()
        && !stmt.is_cte_ref
        && !is_cte_relation(stmt.schema.as_deref(), &stmt.table, &active_ctes)
        && !stmt.table.is_empty()
    {
        schema.first_not_null_col(stmt.schema.as_deref(), &stmt.table)
    } else {
        None
    };

    for (idx, j) in stmt.joins.iter().enumerate() {
        if matches!(
            j.origin,
            Some(JoinOrigin::Include | JoinOrigin::IncludeDecorrelated)
        ) {
            continue;
        }
        let is_inner_temporal = j.kind == JoinKind::Inner
            && matches!(j.origin, Some(JoinOrigin::AsofJoin | JoinOrigin::KnnJoin));
        let is_strict_inner = schema.strict && j.kind == JoinKind::Inner && j.origin.is_none();
        if !matches!(j.kind, JoinKind::Left | JoinKind::Right | JoinKind::Full)
            && !is_inner_temporal
            && !is_strict_inner
        {
            continue;
        }
        let has_disturbing_follower = is_inner_temporal
            || is_strict_inner
            || stmt.joins[idx + 1..]
                .iter()
                .any(|later| !matches!(later.kind, JoinKind::Left));
        if has_disturbing_follower {
            let mut prefix = stmt.clone();
            prefix.joins = stmt.joins[..=idx].to_vec();
            if is_inner_temporal || is_strict_inner {
                prefix.joins[idx].kind = JoinKind::Left;
            }
            let mut prefix_probes = Vec::new();
            let mut p_wrap_base = false;
            let mut p_wrapped = vec![false; idx + 1];
            if is_strict_inner {
                push_strict_inner_join_match(
                    &prefix,
                    idx,
                    (schema, &active_ctes),
                    &mut p_wrapped,
                    (catalog, &mut prefix_probes),
                );
            } else {
                push_join_match_for_index(
                    &prefix,
                    idx,
                    (base_alias, base_nn),
                    (schema, &active_ctes),
                    (&mut p_wrap_base, &mut p_wrapped),
                    (catalog, &mut prefix_probes),
                );
            }
            plan.push_stage(
                ProbeStage::FlatSelect {
                    stmt: prefix,
                    probes: prefix_probes,
                    laterals: Vec::new(),
                    qualify,
                    wrap_base: p_wrap_base,
                    wrapped_joins: p_wrapped,
                },
                Vec::new(),
            );
        } else {
            push_join_match_for_index(
                stmt,
                idx,
                (base_alias, base_nn),
                (schema, &active_ctes),
                (&mut wrap_base, &mut wrapped_joins),
                (catalog, probes),
            );
        }
    }
    (wrap_base, wrapped_joins)
}

fn push_strict_inner_join_match(
    stmt: &SelectStmt,
    idx: usize,
    schema_ctes: (&SchemaNullability, &[String]),
    wrapped_joins: &mut [bool],
    out: (&mut BranchCatalog, &mut Vec<(usize, ProbeBool)>),
) {
    let (catalog, probes) = out;
    let j = &stmt.joins[idx];
    let j_alias = j.alias.as_deref().unwrap_or(&j.table).to_owned();
    let r_col = join_non_null_col(j, idx, schema_ctes, wrapped_joins);
    let r_nn = ProbeBool::ColNotNull(Some(j_alias.clone()), r_col.clone());
    let r_nu = ProbeBool::ColNull(Some(j_alias.clone()), r_col);
    let frag = format!("JOIN {j_alias}");
    let decision_id = catalog.next_decision_id();
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::JoinMatch),
        "matched",
        frag.clone(),
        format!("INNER JOIN `{j_alias}` matched >= 1 row"),
        r_nn,
    );
    catalog.push_sql(
        probes,
        (decision_id, SqlBranchKind::JoinMatch),
        "empty",
        frag,
        format!("INNER JOIN `{j_alias}` had unmatched left row"),
        r_nu,
    );
}

fn push_join_match_for_index(
    stmt: &SelectStmt,
    idx: usize,
    base: (&str, Option<&str>),
    schema_ctes: (&SchemaNullability, &[String]),
    wraps: (&mut bool, &mut [bool]),
    out: (&mut BranchCatalog, &mut Vec<(usize, ProbeBool)>),
) {
    let (base_alias, base_nn) = base;
    let (wrap_base, wrapped_joins) = wraps;
    let (catalog, probes) = out;
    let j = &stmt.joins[idx];
    let j_alias = j.alias.as_deref().unwrap_or(&j.table).to_owned();
    let r_col = join_non_null_col(j, idx, schema_ctes, wrapped_joins);
    let r_nn = ProbeBool::ColNotNull(Some(j_alias.clone()), r_col.clone());
    let r_nu = ProbeBool::ColNull(Some(j_alias.clone()), r_col);

    let (l_nn, l_nu) = if matches!(j.kind, JoinKind::Right | JoinKind::Full) {
        build_left_presence_checks(
            stmt,
            idx,
            (base_alias, base_nn),
            schema_ctes,
            (wrap_base, wrapped_joins),
        )
    } else {
        (ProbeBool::True, ProbeBool::True)
    };
    catalog.with_provenance(j.origin.map(|o| o.as_str().to_owned()), None, |catalog| {
        push_join_match_specs(
            j.kind,
            &j_alias,
            (l_nn, l_nu),
            (r_nn, r_nu),
            catalog,
            probes,
        );
    });
}

fn join_non_null_col(
    j: &JoinClause,
    idx: usize,
    schema_ctes: (&SchemaNullability, &[String]),
    wrapped_joins: &mut [bool],
) -> String {
    let (schema, cte_names) = schema_ctes;
    let j_nn = if j.lateral_subquery.is_none()
        && j.unnest.is_none()
        && !is_cte_relation(j.schema.as_deref(), &j.table, cte_names)
    {
        schema
            .first_not_null_col(j.schema.as_deref(), &j.table)
            .map(str::to_owned)
    } else {
        None
    };
    match j_nn {
        Some(c) => c,
        None => {
            wrapped_joins[idx] = true;
            format!("_cov_j{idx}")
        }
    }
}

fn build_left_presence_checks(
    stmt: &SelectStmt,
    idx: usize,
    base: (&str, Option<&str>),
    schema_ctes: (&SchemaNullability, &[String]),
    wraps: (&mut bool, &mut [bool]),
) -> (ProbeBool, ProbeBool) {
    let (base_alias, base_nn) = base;
    let (wrap_base, wrapped_joins) = wraps;
    let l_col = match base_nn {
        Some(c) => c.to_owned(),
        None => {
            *wrap_base = true;
            "_cov_base".to_owned()
        }
    };
    let has_prior_right_or_full = stmt.joins[..idx]
        .iter()
        .any(|prev| matches!(prev.kind, JoinKind::Right | JoinKind::Full));
    if !has_prior_right_or_full {
        return (
            ProbeBool::ColNotNull(Some(base_alias.to_owned()), l_col.clone()),
            ProbeBool::ColNull(Some(base_alias.to_owned()), l_col),
        );
    }
    let mut nn_parts = vec![ProbeBool::ColNotNull(
        Some(base_alias.to_owned()),
        l_col.clone(),
    )];
    let mut nu_parts = vec![ProbeBool::ColNull(Some(base_alias.to_owned()), l_col)];
    for (p_idx, prev) in stmt.joins[..idx].iter().enumerate() {
        let p_alias = prev.alias.as_deref().unwrap_or(&prev.table).to_owned();
        let p_col = join_non_null_col(prev, p_idx, schema_ctes, wrapped_joins);
        nn_parts.push(ProbeBool::ColNotNull(Some(p_alias.clone()), p_col.clone()));
        nu_parts.push(ProbeBool::ColNull(Some(p_alias), p_col));
    }
    (ProbeBool::Or(nn_parts), ProbeBool::And(nu_parts))
}

fn push_join_match_specs(
    kind: JoinKind,
    j_alias: &str,
    left: (ProbeBool, ProbeBool),
    right: (ProbeBool, ProbeBool),
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    let (l_nn, l_nu) = left;
    let (r_nn, r_nu) = right;
    let frag = format!("{} {j_alias}", kind.as_sql());
    match kind {
        JoinKind::Left => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("LEFT JOIN `{j_alias}` matched"),
                r_nn,
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "unmatched",
                frag,
                format!("LEFT JOIN `{j_alias}` unmatched (NULL right side)"),
                r_nu,
            );
        }
        JoinKind::Right => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("RIGHT JOIN `{j_alias}` matched"),
                l_nn,
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "unmatched",
                frag,
                format!("RIGHT JOIN `{j_alias}` unmatched (NULL left side)"),
                l_nu,
            );
        }
        JoinKind::Full => {
            let decision_id = catalog.next_decision_id();
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "matched",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` both sides matched"),
                ProbeBool::And(vec![l_nn.clone(), r_nn.clone()]),
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "left_only",
                frag.clone(),
                format!("FULL JOIN `{j_alias}` left-only row"),
                ProbeBool::And(vec![l_nn, r_nu]),
            );
            catalog.push_sql(
                probes,
                (decision_id, SqlBranchKind::JoinMatch),
                "right_only",
                frag,
                format!("FULL JOIN `{j_alias}` right-only row"),
                ProbeBool::And(vec![l_nu, r_nn]),
            );
        }
        JoinKind::Inner | JoinKind::Cross => {}
    }
}
