//! Pre-mutation shadow probes for `UPDATE`, `DELETE`, `INSERT [ON CONFLICT]`, and `MERGE`.

use pgdorm_ir::Value;

use crate::ast::{
    DeleteStmt, Expr, InsertFromSelectStmt, InsertManyStmt, InsertStmt, InsertValue, MergeAction,
    MergeReturningItem, MergeSource, MergeStmt, MergeValue, OnConflict, OnConflictAction,
    ReturningItem, UpdateStmt, UpdateValue,
};
use crate::compose::write_query_ast;
use crate::coverage::extract::{
    extract_clause_branches, extract_expr_branches, rewrite_excluded_in_expr, BranchCatalog,
    ExtractCtx, ProbeBool,
};
use crate::coverage::nullability::NullabilityEnv;
use crate::coverage::probe_select::{
    strip_locks_in_ast, CustomCte, CustomFrom, ProbePlan, ProbeStage,
};
use crate::coverage::types::{ResultDerivedRule, SchemaNullability, SqlBranchKind};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_insert_value, write_merge_source};
use crate::writer::SqlWriter;

/// Collect `DmlMatch` + `WHERE`/`SET`/`RETURNING` probes for `UPDATE`.
pub(crate) fn collect_update_probe(
    stmt: &UpdateStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    push_dml_match_branches(catalog, &stmt.table, "UPDATE");
    let qualify = !stmt.from.is_empty();
    let mut env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, None);
    for ft in &stmt.from {
        let entry = (ft.schema.clone(), ft.table.clone());
        env.alias_to_table.insert(ft.table.clone(), entry.clone());
        if let Some(a) = &ft.alias {
            env.alias_to_table.insert(a.clone(), entry);
        }
    }
    let mut probes: Vec<(usize, ProbeBool)> = Vec::new();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            catalog,
            probes: &mut probes,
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
        for (_, val) in &stmt.sets {
            if let UpdateValue::Expr(e) = val {
                extract_expr_branches(e, &where_guard, &mut ctx);
            }
        }
        extract_returning_exprs(&stmt.returning, &where_guard, &mut ctx);
    }
    if !probes.is_empty() {
        plan.stages.push(ProbeStage::DmlFilter {
            schema: stmt.schema.clone(),
            table: stmt.table.clone(),
            extra_tables: stmt.from.clone(),
            probes,
            qualify,
        });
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
    let qualify = !stmt.using.is_empty();
    let mut env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, None);
    for ft in &stmt.using {
        let entry = (ft.schema.clone(), ft.table.clone());
        env.alias_to_table.insert(ft.table.clone(), entry.clone());
        if let Some(a) = &ft.alias {
            env.alias_to_table.insert(a.clone(), entry);
        }
    }
    let mut probes: Vec<(usize, ProbeBool)> = Vec::new();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify,
            catalog,
            probes: &mut probes,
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
    if !probes.is_empty() {
        plan.stages.push(ProbeStage::DmlFilter {
            schema: stmt.schema.clone(),
            table: stmt.table.clone(),
            extra_tables: stmt.using.clone(),
            probes,
            qualify,
        });
    }
}

fn push_dml_match_branches(catalog: &mut BranchCatalog, table: &str, verb: &str) {
    let frag = format!("{verb} {table}");
    catalog.push_result_derived(
        SqlBranchKind::DmlMatch,
        "non_zero_rows",
        frag.clone(),
        format!("{verb} on `{table}` affected >= 1 row"),
        |branch_index| ResultDerivedRule::DmlNonZero { branch_index },
    );
    catalog.push_result_derived(
        SqlBranchKind::DmlMatch,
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

/// Collect `INSERT` value expression and `ON CONFLICT` probes. Returns static attempted row count.
pub(crate) fn collect_insert_probe(
    stmt: &InsertStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, None);
    let mut val_probes: Vec<(usize, ProbeBool)> = Vec::new();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify: false,
            catalog,
            probes: &mut val_probes,
        };
        for v in &stmt.values {
            if let InsertValue::Expr(e) = v {
                extract_expr_branches(e, &[], &mut ctx);
            }
        }
    }
    if !val_probes.is_empty() {
        plan.stages
            .push(ProbeStage::DirectBools { probes: val_probes });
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
    let src_cte = format!("_cov_isrc_{}", plan.stages.len());
    let ctes = vec![CustomCte::InsertSingle {
        name: src_cte.clone(),
        columns: stmt.columns.clone(),
        values: stmt.values.clone(),
    }];
    let first_tcol = oc.target_columns[0].clone();
    let is_conflict = ProbeBool::ColNotNull(Some(stmt.table.clone()), first_tcol);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            oc,
            ctes,
            src_cte,
            is_conflict,
        },
        &env,
        catalog,
        plan,
    );
    None
}

/// Collect `INSERT MANY` `ON CONFLICT` probes (including intra-batch duplicate detection with NULLS DISTINCT).
pub(crate) fn collect_insert_many_probe(
    stmt: &InsertManyStmt,
    schema: &SchemaNullability,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) -> Option<u64> {
    let row_count = stmt.column_arrays.first().map_or(0, Vec::len) as u64;
    let Some(oc) = &stmt.on_conflict else {
        return None;
    };
    if oc.target_columns.is_empty() {
        push_targetless_on_conflict(catalog, &stmt.table);
        return Some(row_count);
    }
    if stmt.columns.is_empty() {
        return None;
    }
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, None);
    let idx = plan.stages.len();
    let src_cte = format!("_cov_msrc_{idx}");
    let dup_cte = format!("_cov_mdup_{idx}");
    let ctes = vec![
        CustomCte::InsertMany {
            name: src_cte.clone(),
            stmt: stmt.clone(),
        },
        CustomCte::DupDetect {
            name: dup_cte.clone(),
            src_name: src_cte,
            target_columns: oc.target_columns.clone(),
        },
    ];
    let first_tcol = oc.target_columns[0].clone();
    let is_conflict = ProbeBool::Or(vec![
        ProbeBool::ColNotNull(Some(stmt.table.clone()), first_tcol),
        ProbeBool::IsTrue(Expr::Column {
            table: Some("s".to_owned()),
            name: "_cov_dup".to_owned(),
        }),
    ]);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            oc,
            ctes,
            src_cte: dup_cte,
            is_conflict,
        },
        &env,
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
    let Some(oc) = &stmt.on_conflict else {
        return;
    };
    if oc.target_columns.is_empty() {
        push_targetless_on_conflict(catalog, &stmt.table);
        plan.attempted_count_source = Some(stmt.source.clone());
        return;
    }
    let env = NullabilityEnv::for_table(schema, stmt.schema.as_deref(), &stmt.table, None);
    let idx = plan.stages.len();
    let src_cte = format!("_cov_ssrc_{idx}");
    let dup_cte = format!("_cov_sdup_{idx}");
    let ctes = vec![
        CustomCte::InsertFromSelect {
            name: src_cte.clone(),
            columns: stmt.columns.clone(),
            source: stmt.source.clone(),
        },
        CustomCte::DupDetect {
            name: dup_cte.clone(),
            src_name: src_cte,
            target_columns: oc.target_columns.clone(),
        },
    ];
    let first_tcol = oc.target_columns[0].clone();
    let is_conflict = ProbeBool::Or(vec![
        ProbeBool::ColNotNull(Some(stmt.table.clone()), first_tcol),
        ProbeBool::IsTrue(Expr::Column {
            table: Some("s".to_owned()),
            name: "_cov_dup".to_owned(),
        }),
    ]);
    push_targeted_on_conflict_stage(
        OnConflictStageSpec {
            schema_name: stmt.schema.clone(),
            table: &stmt.table,
            oc,
            ctes,
            src_cte: dup_cte,
            is_conflict,
        },
        &env,
        catalog,
        plan,
    );
}

struct OnConflictStageSpec<'a> {
    schema_name: Option<String>,
    table: &'a str,
    oc: &'a OnConflict,
    ctes: Vec<CustomCte>,
    src_cte: String,
    is_conflict: ProbeBool,
}

fn push_targetless_on_conflict(catalog: &mut BranchCatalog, table: &str) {
    let frag = format!("ON CONFLICT DO NOTHING ({table})");
    catalog.push_result_derived(
        SqlBranchKind::OnConflictOutcome,
        "inserted",
        frag.clone(),
        format!("INSERT INTO `{table}` inserted >= 1 row"),
        |branch_index| ResultDerivedRule::OnConflictInserted { branch_index },
    );
    catalog.push_result_derived(
        SqlBranchKind::OnConflictOutcome,
        "conflicted",
        frag,
        format!("INSERT INTO `{table}` skipped >= 1 conflicting row"),
        |branch_index| ResultDerivedRule::OnConflictSkipped { branch_index },
    );
}

fn push_targeted_on_conflict_stage(
    spec: OnConflictStageSpec<'_>,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    plan: &mut ProbePlan,
) {
    let mut probes: Vec<(usize, ProbeBool)> = Vec::new();
    let cols_desc = spec.oc.target_columns.join(", ");
    let frag = format!("ON CONFLICT ({cols_desc})");
    catalog.push_sql(
        &mut probes,
        SqlBranchKind::OnConflictOutcome,
        "inserted",
        frag.clone(),
        format!("ON CONFLICT ({cols_desc}) took INSERT path"),
        ProbeBool::Not(Box::new(spec.is_conflict.clone())),
    );
    extract_on_conflict_action_probes(
        &spec.oc.action,
        &cols_desc,
        &frag,
        &spec.is_conflict,
        env,
        catalog,
        &mut probes,
    );
    let on_pairs = spec
        .oc
        .target_columns
        .iter()
        .map(|c| (c.clone(), c.clone()))
        .collect();
    plan.stages.push(ProbeStage::DmlCustomCtes {
        ctes: spec.ctes,
        from_sql: CustomFrom::SrcLeftJoinTarget {
            src_cte: spec.src_cte,
            target_schema: spec.schema_name.clone(),
            target_table: spec.table.to_owned(),
            target_alias: spec.table.to_owned(),
            on_pairs,
            target_filter: None,
        },
        probes,
        qualify: true,
        table_aliases: Vec::new(),
        default_schema: spec.schema_name,
    });
}

fn extract_on_conflict_action_probes(
    action: &OnConflictAction,
    cols_desc: &str,
    frag: &str,
    is_conflict: &ProbeBool,
    env: &NullabilityEnv<'_>,
    catalog: &mut BranchCatalog,
    probes: &mut Vec<(usize, ProbeBool)>,
) {
    match action {
        OnConflictAction::DoUpdate {
            sets,
            where_clause: Some(wc),
        } => {
            let rewritten_wc = rewrite_excluded_in_expr(wc, "s");
            catalog.push_sql(
                probes,
                SqlBranchKind::OnConflictOutcome,
                "conflict_updated",
                frag,
                format!("ON CONFLICT ({cols_desc}) DO UPDATE WHERE matched"),
                ProbeBool::guarded(
                    std::slice::from_ref(is_conflict),
                    ProbeBool::IsTrue(rewritten_wc.clone()),
                ),
            );
            catalog.push_sql(
                probes,
                SqlBranchKind::OnConflictOutcome,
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
                catalog,
                probes,
            };
            extract_clause_branches(
                &rewritten_wc,
                (SqlBranchKind::WhereClause, SqlBranchKind::WherePredicate),
                std::slice::from_ref(is_conflict),
                &mut ctx,
            );
            let set_guards = vec![is_conflict.clone(), ProbeBool::IsTrue(rewritten_wc)];
            extract_conflict_set_exprs(sets, &set_guards, &mut ctx);
        }
        OnConflictAction::DoUpdate {
            sets,
            where_clause: None,
        } => {
            catalog.push_sql(
                probes,
                SqlBranchKind::OnConflictOutcome,
                "conflicted",
                frag,
                format!("ON CONFLICT ({cols_desc}) hit conflict path"),
                is_conflict.clone(),
            );
            let mut ctx = ExtractCtx {
                env,
                qualify: true,
                catalog,
                probes,
            };
            extract_conflict_set_exprs(sets, std::slice::from_ref(is_conflict), &mut ctx);
        }
        OnConflictAction::DoNothing | OnConflictAction::DoSelect { .. } => {
            catalog.push_sql(
                probes,
                SqlBranchKind::OnConflictOutcome,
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
    let source_table = match &stmt.source {
        MergeSource::Table { table, .. } => Some(table.as_str()),
        MergeSource::Unnest { table, .. } => table.as_deref(),
        MergeSource::Select(sub) => sub.table_alias.as_deref().or(Some(sub.table.as_str())),
    };
    let mut table_aliases = vec![(stmt.target_table.clone(), "t")];
    if let Some(src_tbl) = source_table.filter(|&s| s != stmt.target_table) {
        table_aliases.push((src_tbl.to_owned(), "s"));
        env.alias_to_table
            .insert(src_tbl.to_owned(), (None, src_tbl.to_owned()));
    }
    let match_col = stmt
        .on
        .first()
        .map(|(tc, _)| tc.clone())
        .or_else(|| {
            schema
                .first_not_null_col(stmt.target_schema.as_deref(), &stmt.target_table)
                .map(str::to_owned)
        })
        .unwrap_or_else(|| "ctid".to_owned());
    let is_matched = ProbeBool::ColNotNull(Some("t".to_owned()), match_col);
    let not_matched = ProbeBool::Not(Box::new(is_matched.clone()));

    let mut probes: Vec<(usize, ProbeBool)> = Vec::new();
    {
        let mut ctx = ExtractCtx {
            env: &env,
            qualify: true,
            catalog,
            probes: &mut probes,
        };
        collect_merge_clause_probes(stmt, &is_matched, &not_matched, &mut ctx);
    }
    if probes.is_empty() {
        return;
    }
    let src_cte = format!("_cov_mgsrc_{}", plan.stages.len());
    plan.stages.push(ProbeStage::DmlCustomCtes {
        ctes: vec![CustomCte::MergeSourceCte {
            name: src_cte.clone(),
            source: stmt.source.clone(),
        }],
        from_sql: CustomFrom::SrcLeftJoinTarget {
            src_cte,
            target_schema: stmt.target_schema.clone(),
            target_table: stmt.target_table.clone(),
            target_alias: "t".to_owned(),
            on_pairs: stmt.on.clone(),
            target_filter: stmt.target_filter.clone(),
        },
        probes,
        qualify: true,
        table_aliases,
        default_schema: stmt.target_schema.clone(),
    });
}

fn collect_merge_clause_probes(
    stmt: &MergeStmt,
    is_matched: &ProbeBool,
    not_matched: &ProbeBool,
    ctx: &mut ExtractCtx<'_, '_>,
) {
    if let Some(tf) = &stmt.target_filter {
        extract_expr_branches(tf, &[], ctx);
    }
    for (i, clause) in stmt.clauses.iter().enumerate() {
        let (outcome, cond_bool, desc) = if clause.matched {
            (
                format!("clause[{i}]:matched"),
                is_matched.clone(),
                format!("MERGE clause[{i}] WHEN MATCHED taken"),
            )
        } else {
            (
                format!("clause[{i}]:unmatched"),
                not_matched.clone(),
                format!("MERGE clause[{i}] WHEN NOT MATCHED taken"),
            )
        };
        let frag = if clause.matched {
            "WHEN MATCHED"
        } else {
            "WHEN NOT MATCHED"
        };
        ctx.catalog.push_sql(
            ctx.probes,
            SqlBranchKind::MergeArm,
            outcome,
            frag,
            desc,
            cond_bool.clone(),
        );
        match &clause.action {
            MergeAction::Update { sets } => {
                extract_merge_val_exprs(sets, std::slice::from_ref(&cond_bool), ctx);
            }
            MergeAction::Insert { columns } => {
                extract_merge_val_exprs(columns, std::slice::from_ref(&cond_bool), ctx);
            }
            MergeAction::Delete | MergeAction::DoNothing => {}
        }
    }
    for ret in &stmt.returning {
        if let MergeReturningItem::Expr { expr, .. } = ret {
            extract_expr_branches(expr, &[], ctx);
        }
    }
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
        CustomCte::DupDetect {
            name,
            src_name,
            target_columns,
        } => {
            w.push_str(name);
            w.push_str(" AS (\n  SELECT s.*, (");
            w.write_sep(target_columns, " AND ", |w, c| {
                w.push_str("s.");
                w.push_str(&quote_ident(c));
                w.push_str(" IS NOT NULL");
            });
            w.push_str(" AND row_number() OVER (PARTITION BY ");
            w.write_sep(target_columns, ", ", |w, c| {
                w.push_str("s.");
                w.push_str(&quote_ident(c));
            });
            w.push_str(" ORDER BY s._cov_ord) > 1) AS _cov_dup\n  FROM ");
            w.push_str(src_name);
            w.push_str(" AS s\n)");
        }
        CustomCte::MergeSourceCte { name, source } => {
            w.push_str(name);
            w.push_str(" AS (\n  SELECT * FROM ");
            let _ = write_merge_source(w, source);
            w.push_str(" AS _ms\n)");
        }
    }
}

fn write_insert_many_source_cte(w: &mut SqlWriter, name: &str, stmt: &InsertManyStmt) {
    let needs_values = stmt
        .column_types
        .iter()
        .any(|t| matches!(t, pgdorm_ir::PgType::Array(_)))
        || stmt
            .column_defaults
            .iter()
            .any(|d| matches!(d, Some((_, None))));
    w.push_str(name);
    w.push_str(" AS ");
    w.with_indented_parens(|w| {
        if needs_values {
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
                    let is_omitted = stmt
                        .column_defaults
                        .get(col_idx)
                        .and_then(|d| d.as_ref())
                        .is_some_and(|(provided, _)| !provided[row_idx]);
                    if is_omitted {
                        w.push_str("NULL::");
                        w.push_str(&ty.sql_name());
                    } else {
                        w.push_param(arr[row_idx].clone(), ty.clone());
                    }
                }
                w.push_str(")");
            }
            w.push_str(") AS _v(");
            w.write_idents(&stmt.columns);
            w.push_str(")");
        } else {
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
        }
    });
}

pub(crate) fn write_custom_from(w: &mut SqlWriter, from: &CustomFrom) {
    match from {
        CustomFrom::SrcLeftJoinTarget {
            src_cte,
            target_schema,
            target_table,
            target_alias,
            on_pairs,
            target_filter,
        } => {
            w.push_str("\nFROM ");
            w.push_str(src_cte);
            w.push_str(" AS s\nLEFT JOIN ");
            w.push_str(&qualify_table(target_schema.as_deref(), target_table));
            w.push_str(" AS ");
            w.push_str(&quote_ident(target_alias));
            w.push_str(" ON ");
            w.write_sep(on_pairs, " AND ", |w, (tcol, scol)| {
                w.push_str(&quote_ident(target_alias));
                w.push_str(".");
                w.push_str(&quote_ident(tcol));
                w.push_str(" = s.");
                w.push_str(&quote_ident(scol));
            });
            if let Some(tf) = target_filter {
                w.push_str(" AND (");
                w.write_expr(tf, 0, true);
                w.push_str(")");
            }
        }
        CustomFrom::LateralParent {
            parent_schema,
            parent_table,
            parent_filter,
        } => {
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(parent_schema.as_deref(), parent_table));
            w.push_str(" AS _p");
            if let Some(pf) = parent_filter {
                w.push_str("\nWHERE ");
                w.write_expr(pf, 0, true);
            }
        }
        CustomFrom::LateralChildFilter {
            parent_schema,
            parent_table,
            parent_key,
            parent_filter,
            child_schema,
            child_table,
            child_fk,
        } => {
            w.push_str("\nFROM ");
            w.push_str(&qualify_table(parent_schema.as_deref(), parent_table));
            w.push_str(" AS _p\nJOIN ");
            w.push_str(&qualify_table(child_schema.as_deref(), child_table));
            w.push_str(" AS _c ON _c.");
            w.push_str(&quote_ident(child_fk));
            w.push_str(" = _p.");
            w.push_str(&quote_ident(parent_key));
            if let Some(pf) = parent_filter {
                w.push_str("\nWHERE ");
                w.write_expr(pf, 0, true);
            }
        }
    }
}
