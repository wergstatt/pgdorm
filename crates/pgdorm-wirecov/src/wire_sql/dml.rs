//! Lowering of `INSERT`, `UPDATE`, `DELETE`, and `MERGE` statements into `QueryAst`.

use sqlparser::ast::{
    self, Assignment, AssignmentTarget, ConflictTarget, Delete, Expr as SqlExpr,
    FromTable as SqlFromTable, Insert, Merge, MergeAction as SqlMergeAction, MergeClauseKind,
    MergeInsertKind, MergeUpdateKind, OnConflict as SqlOnConflict,
    OnConflictAction as SqlOnConflictAction, OnInsert, SelectItem as SqlSelectItem,
    SelectItemQualifiedWildcardKind, SetExpr, TableFactor, TableObject, TableWithJoins, Update,
    UpdateTableFromKind,
};

use crate::wire_sql::expr::lower_expr;
use crate::wire_sql::literals::{try_lower_values_matrix, StrLiteralTypeCtx};
use crate::wire_sql::query::{hoist_derived_to_cte, lower_query, lower_table_alias_name};
use crate::wire_sql::types::{object_name_single, object_name_to_pair, pg_ident};
use crate::wire_sql::LowerCtx;
use pgdorm_compiler::ast::{
    BinOp, DeleteStmt, Expr, FromTable, InsertFromSelectStmt, InsertManyStmt, InsertStmt,
    InsertValue, MergeAction, MergeClause, MergeMatchKind, MergeSource, MergeStmt, MergeValue,
    OnConflict, OnConflictAction, ReturningItem, UpdateStmt, UpdateValue,
};
use pgdorm_compiler::compose::{QueryAst, WithStmt};
use pgdorm_compiler::coverage::ProbeSkipReason;

fn wrap_hoisted_ctes(main: QueryAst, is_top_level: bool, ctx: &mut LowerCtx<'_>) -> QueryAst {
    if !is_top_level {
        return main;
    }
    let hoisted = std::mem::take(&mut ctx.hoisted_ctes);
    if hoisted.is_empty() {
        main
    } else {
        QueryAst::With(Box::new(WithStmt {
            ctes: hoisted,
            main,
            tag: None,
        }))
    }
}

/// Lower `INSERT INTO ...` (single-row, multi-row `InsertMany`, `DEFAULT VALUES`, or `INSERT ... SELECT`).
pub(crate) fn lower_insert(
    ins: &Insert,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if ins.or.is_some() || ins.ignore || !ins.assignments.is_empty() || ins.table_alias.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("insert_clause".into()));
    }
    let TableObject::TableName(table_obj) = &ins.table else {
        return Err(ProbeSkipReason::UnsupportedSql(
            "insert_table_function".into(),
        ));
    };
    let (schema, table) = object_name_to_pair(table_obj)?;
    let columns = ins
        .columns
        .iter()
        .map(object_name_single)
        .collect::<Result<Vec<_>, _>>()?;
    let on_conflict = lower_on_insert(ins.on.as_ref(), ctx)?;
    let returning = lower_returning(ins.returning.as_deref(), ctx)?;

    let Some(source) = ins.source.as_deref() else {
        return Ok(QueryAst::Insert(Box::new(InsertStmt {
            schema,
            table,
            columns,
            values: Vec::new(),
            on_conflict,
            returning,
            tag: None,
        })));
    };
    if source.with.is_none()
        && source.order_by.is_none()
        && source.limit_clause.is_none()
        && source.locks.is_empty()
    {
        if let SetExpr::Values(values) = source.body.as_ref() {
            return lower_insert_values(
                schema,
                table,
                columns,
                &values.rows,
                on_conflict,
                returning,
                ctx,
            );
        }
    }
    let lowered_source = lower_query(source, false, ctx)?;
    let stmt = QueryAst::InsertFromSelect(Box::new(InsertFromSelectStmt {
        schema,
        table,
        columns,
        source: lowered_source,
        on_conflict,
        returning,
        tag: None,
    }));
    Ok(wrap_hoisted_ctes(stmt, is_top_level, ctx))
}

fn lower_insert_values(
    schema: Option<String>,
    table: String,
    columns: Vec<String>,
    rows: &[ast::Parens<Vec<SqlExpr>>],
    on_conflict: Option<OnConflict>,
    returning: Vec<ReturningItem>,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if rows.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql(
            "empty_insert_values".into(),
        ));
    }
    if rows.len() == 1 {
        let values = rows[0]
            .content
            .iter()
            .map(|e| lower_insert_val(e, ctx))
            .collect::<Result<Vec<_>, _>>()?;
        return Ok(QueryAst::Insert(Box::new(InsertStmt {
            schema,
            table,
            columns,
            values,
            on_conflict,
            returning,
            tag: None,
        })));
    }
    let needs_col_names = on_conflict
        .as_ref()
        .is_some_and(|oc| !oc.target_columns.is_empty())
        || returning
            .iter()
            .any(|it| matches!(it, ReturningItem::Expr { .. }));
    if columns.is_empty() && needs_col_names {
        return Err(ProbeSkipReason::UnsupportedSql(
            "multi_row_insert_expr".into(),
        ));
    }
    let Some((column_types, column_arrays)) = try_lower_values_matrix(rows)? else {
        return Err(ProbeSkipReason::UnsupportedSql(
            "multi_row_insert_expr".into(),
        ));
    };
    if !columns.is_empty() && column_types.len() != columns.len() {
        return Err(ProbeSkipReason::UnsupportedSql(
            "insert_column_mismatch".into(),
        ));
    }
    Ok(QueryAst::InsertMany(Box::new(InsertManyStmt {
        schema,
        table,
        columns,
        column_types,
        column_arrays,
        column_defaults: Vec::new(),
        on_conflict,
        returning,
        tag: None,
    })))
}

fn lower_insert_val(
    expr: &SqlExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<InsertValue, ProbeSkipReason> {
    let lowered = lower_expr(expr, StrLiteralTypeCtx::Constrained, ctx)?;
    Ok(match lowered {
        Expr::Param { value, pg_type } => InsertValue::Param(value, pg_type),
        Expr::ParamSlot { name, pg_type } => InsertValue::ParamSlot(name, pg_type),
        other => InsertValue::Expr(other),
    })
}

fn lower_on_insert(
    on: Option<&OnInsert>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Option<OnConflict>, ProbeSkipReason> {
    let Some(on) = on else {
        return Ok(None);
    };
    let OnInsert::OnConflict(oc) = on else {
        return Err(ProbeSkipReason::UnsupportedSql("on_insert_clause".into()));
    };
    Ok(Some(lower_on_conflict(oc, ctx)?))
}

fn lower_on_conflict(
    oc: &SqlOnConflict,
    ctx: &mut LowerCtx<'_>,
) -> Result<OnConflict, ProbeSkipReason> {
    let target_columns = match &oc.conflict_target {
        None => Vec::new(),
        Some(ConflictTarget::Columns {
            columns,
            predicate: None,
        }) => columns.iter().map(pg_ident).collect(),
        Some(ConflictTarget::Columns {
            predicate: Some(_), ..
        }) => {
            return Err(ProbeSkipReason::UnsupportedSql(
                "on_conflict_target_expr".into(),
            ));
        }
        Some(ConflictTarget::OnConstraint(_)) => {
            return Err(ProbeSkipReason::UnsupportedSql(
                "on_conflict_constraint".into(),
            ));
        }
    };
    let action = match &oc.action {
        SqlOnConflictAction::DoNothing => OnConflictAction::DoNothing,
        SqlOnConflictAction::DoUpdate(du) => {
            let prev = ctx.in_on_conflict_update;
            ctx.in_on_conflict_update = true;
            let sets_res = lower_assignments(&du.assignments, ctx);
            let where_res = du
                .selection
                .as_ref()
                .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx).map(Box::new))
                .transpose();
            ctx.in_on_conflict_update = prev;
            OnConflictAction::DoUpdate {
                sets: sets_res?,
                where_clause: where_res?,
            }
        }
    };
    Ok(OnConflict {
        target_columns,
        action,
    })
}

fn lower_assignments(
    assignments: &[Assignment],
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<(String, UpdateValue)>, ProbeSkipReason> {
    let mut out = Vec::with_capacity(assignments.len());
    for a in assignments {
        let col = match &a.target {
            AssignmentTarget::ColumnName(obj) => object_name_single(obj)?,
            AssignmentTarget::Tuple(_) => {
                return Err(ProbeSkipReason::UnsupportedSql(
                    "tuple_set_assignment".into(),
                ));
            }
        };
        let lowered = lower_expr(&a.value, StrLiteralTypeCtx::Constrained, ctx)?;
        let val = match lowered {
            Expr::Param { value, pg_type } => UpdateValue::Param(value, pg_type),
            other => UpdateValue::Expr(other),
        };
        out.push((col, val));
    }
    Ok(out)
}

fn lower_from_table_list(
    tables: &[TableWithJoins],
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<FromTable>, ProbeSkipReason> {
    let mut out = Vec::with_capacity(tables.len());
    for twj in tables {
        if !twj.joins.is_empty() {
            return Err(ProbeSkipReason::UnsupportedSql("dml_from_join".into()));
        }
        match &twj.relation {
            TableFactor::Table {
                name,
                alias,
                args: None,
                sample: None,
                ..
            } => {
                let (schema, table) = object_name_to_pair(name)?;
                let is_cte_ref = schema.is_none() && ctx.cte_names.iter().any(|c| c == &table);
                out.push(FromTable {
                    schema,
                    table,
                    alias: lower_table_alias_name(alias.as_ref())?,
                    is_cte_ref,
                });
            }
            TableFactor::Derived {
                lateral: false,
                subquery,
                alias,
                sample: None,
            } => {
                let (cte_name, user_alias) = hoist_derived_to_cte(subquery, alias.as_ref(), ctx)?;
                out.push(FromTable {
                    schema: None,
                    table: cte_name,
                    alias: user_alias,
                    is_cte_ref: true,
                });
            }
            _ => return Err(ProbeSkipReason::UnsupportedSql("dml_from_factor".into())),
        }
    }
    Ok(out)
}

/// Lower `UPDATE tbl [AS alias] SET ... [FROM ...] [WHERE ...] [RETURNING ...]`.
pub(crate) fn lower_update(
    upd: &Update,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if !upd.table.joins.is_empty()
        || upd.or.is_some()
        || !upd.order_by.is_empty()
        || upd.limit.is_some()
    {
        return Err(ProbeSkipReason::UnsupportedSql("update_clause".into()));
    }
    let TableFactor::Table {
        name,
        alias,
        args: None,
        sample: None,
        ..
    } = &upd.table.relation
    else {
        return Err(ProbeSkipReason::UnsupportedSql("update_target".into()));
    };
    let (schema, table) = object_name_to_pair(name)?;
    let table_alias = lower_table_alias_name(alias.as_ref())?;
    let from_tables = match &upd.from {
        None => Vec::new(),
        Some(UpdateTableFromKind::AfterSet(ts) | UpdateTableFromKind::BeforeSet(ts)) => {
            lower_from_table_list(ts, ctx)?
        }
    };
    let sets = lower_assignments(&upd.assignments, ctx)?;
    let filter = upd
        .selection
        .as_ref()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .transpose()?;
    let returning = lower_returning(upd.returning.as_deref(), ctx)?;
    let stmt = QueryAst::Update(Box::new(UpdateStmt {
        schema,
        table,
        table_alias,
        sets,
        from: from_tables,
        filter,
        returning,
        tag: None,
    }));
    Ok(wrap_hoisted_ctes(stmt, is_top_level, ctx))
}

/// Lower `DELETE FROM tbl [AS alias] [USING ...] [WHERE ...] [RETURNING ...]`.
pub(crate) fn lower_delete(
    del: &Delete,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if !del.tables.is_empty() || !del.order_by.is_empty() || del.limit.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("delete_clause".into()));
    }
    let from_vec = match &del.from {
        SqlFromTable::WithFromKeyword(v) | SqlFromTable::WithoutKeyword(v) => v,
    };
    if from_vec.len() != 1 || !from_vec[0].joins.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("delete_target".into()));
    }
    let TableFactor::Table {
        name,
        alias,
        args: None,
        sample: None,
        ..
    } = &from_vec[0].relation
    else {
        return Err(ProbeSkipReason::UnsupportedSql("delete_target".into()));
    };
    let (schema, table) = object_name_to_pair(name)?;
    let table_alias = lower_table_alias_name(alias.as_ref())?;
    let using = match &del.using {
        None => Vec::new(),
        Some(ts) => lower_from_table_list(ts, ctx)?,
    };
    let filter = del
        .selection
        .as_ref()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .transpose()?;
    let returning = lower_returning(del.returning.as_deref(), ctx)?;
    let stmt = QueryAst::Delete(Box::new(DeleteStmt {
        schema,
        table,
        table_alias,
        using,
        filter,
        returning,
        tag: None,
    }));
    Ok(wrap_hoisted_ctes(stmt, is_top_level, ctx))
}

fn lower_returning(
    items: Option<&[SqlSelectItem]>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<ReturningItem>, ProbeSkipReason> {
    let Some(items) = items else {
        return Ok(Vec::new());
    };
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        match item {
            SqlSelectItem::Wildcard(_) => out.push(ReturningItem::Expr {
                expr: Expr::Star,
                alias: None,
            }),
            SqlSelectItem::QualifiedWildcard(
                SelectItemQualifiedWildcardKind::ObjectName(obj),
                _,
            ) => {
                out.push(ReturningItem::Expr {
                    expr: Expr::QualifiedStar(object_name_single(obj)?),
                    alias: None,
                });
            }
            SqlSelectItem::QualifiedWildcard(SelectItemQualifiedWildcardKind::Expr(_), _) => {
                return Err(ProbeSkipReason::UnsupportedSql("returning_wildcard".into()));
            }
            SqlSelectItem::UnnamedExpr(expr) => {
                let lowered = lower_expr(expr, StrLiteralTypeCtx::Unconstrained, ctx)?;
                out.push(match lowered {
                    Expr::Column { table: None, name } => ReturningItem::Column(name),
                    Expr::Column {
                        table: Some(tbl),
                        name,
                    } => {
                        if tbl == "old" {
                            ReturningItem::Old(name)
                        } else if tbl == "new" {
                            ReturningItem::New(name)
                        } else {
                            ReturningItem::Qualified(tbl, name)
                        }
                    }
                    other => ReturningItem::Expr {
                        expr: other,
                        alias: None,
                    },
                });
            }
            SqlSelectItem::ExprWithAlias { expr, alias } => {
                let lowered = lower_expr(expr, StrLiteralTypeCtx::Unconstrained, ctx)?;
                out.push(ReturningItem::Expr {
                    expr: lowered,
                    alias: Some(pg_ident(alias)),
                });
            }
            SqlSelectItem::ExprWithAliases { .. } => {
                return Err(ProbeSkipReason::UnsupportedSql("expr_with_aliases".into()));
            }
        }
    }
    Ok(out)
}

/// Lower `MERGE INTO ... USING ... ON ... WHEN [NOT] MATCHED THEN ...`.
pub(crate) fn lower_merge(
    merge: &Merge,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if merge.output.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("merge_output".into()));
    }
    let TableFactor::Table {
        name: tname,
        alias: talias,
        args: None,
        sample: None,
        ..
    } = &merge.table
    else {
        return Err(ProbeSkipReason::UnsupportedSql("merge_target".into()));
    };
    let (target_schema, target_table) = object_name_to_pair(tname)?;
    let target_ref =
        lower_table_alias_name(talias.as_ref())?.unwrap_or_else(|| target_table.clone());

    let (source, source_ref) = lower_merge_source(&merge.source, ctx)?;
    let on_expr = lower_expr(&merge.on, StrLiteralTypeCtx::Unconstrained, ctx)?;
    let (on, raw_target_filter) = split_merge_on(on_expr, &target_ref, &source_ref);
    if on.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("merge_on_condition".into()));
    }
    let target_filter =
        raw_target_filter.map(|e| rewrite_merge_aliases(&e, &target_ref, &source_ref));
    let clauses = merge
        .clauses
        .iter()
        .map(|c| lower_merge_clause(c, &target_ref, &source_ref, ctx))
        .collect::<Result<Vec<_>, _>>()?;

    let stmt = QueryAst::Merge(Box::new(MergeStmt {
        target_schema,
        target_table,
        source,
        on,
        target_filter,
        clauses,
        returning: Vec::new(),
        tag: None,
    }));
    Ok(wrap_hoisted_ctes(stmt, is_top_level, ctx))
}

fn rewrite_merge_aliases(expr: &Expr, target_ref: &str, source_ref: &str) -> Expr {
    pgdorm_compiler::coverage::extract::map_expr_leaves(expr, &|e| match e {
        Expr::Column {
            table: Some(tbl),
            name,
        } => {
            let mapped = if tbl == target_ref {
                "t"
            } else if tbl == source_ref {
                "s"
            } else {
                return None;
            };
            Some(Expr::Column {
                table: Some(mapped.to_owned()),
                name: name.clone(),
            })
        }
        _ => None,
    })
}

fn lower_merge_source(
    factor: &TableFactor,
    ctx: &mut LowerCtx<'_>,
) -> Result<(MergeSource, String), ProbeSkipReason> {
    match factor {
        TableFactor::Table {
            name,
            alias,
            args: None,
            sample: None,
            ..
        } => {
            let (schema, table) = object_name_to_pair(name)?;
            let is_temp = schema.as_deref() == Some("pg_temp");
            let src_ref = lower_table_alias_name(alias.as_ref())?.unwrap_or_else(|| table.clone());
            Ok((
                MergeSource::Table {
                    schema: if is_temp { None } else { schema },
                    table,
                    is_temp,
                },
                src_ref,
            ))
        }
        TableFactor::Derived {
            lateral: false,
            subquery,
            alias,
            sample: None,
        } => {
            let QueryAst::Select(sel) = lower_query(subquery, false, ctx)? else {
                return Err(ProbeSkipReason::UnsupportedSql("merge_source".into()));
            };
            let src_ref = lower_table_alias_name(alias.as_ref())?.unwrap_or_else(|| "s".to_owned());
            Ok((MergeSource::Select(sel), src_ref))
        }
        _ => Err(ProbeSkipReason::UnsupportedSql("merge_source".into())),
    }
}

type MergeOnParts = (Vec<(String, String)>, Option<Expr>);

fn split_merge_on(expr: Expr, target_ref: &str, source_ref: &str) -> MergeOnParts {
    let mut parts = Vec::new();
    flatten_and(expr, &mut parts);
    let mut pairs = Vec::new();
    let mut extras = Vec::new();
    for part in parts {
        if let Some(pair) = extract_eq_pair(&part, target_ref, source_ref) {
            pairs.push(pair);
        } else {
            extras.push(part);
        }
    }
    let extra = extras.into_iter().reduce(|acc, e| Expr::Binary {
        left: Box::new(acc),
        op: BinOp::And,
        right: Box::new(e),
    });
    (pairs, extra)
}

fn flatten_and(expr: Expr, out: &mut Vec<Expr>) {
    if let Expr::Binary {
        left,
        op: BinOp::And,
        right,
    } = expr
    {
        flatten_and(*left, out);
        flatten_and(*right, out);
    } else {
        out.push(expr);
    }
}

fn extract_eq_pair(expr: &Expr, target_ref: &str, source_ref: &str) -> Option<(String, String)> {
    let Expr::Binary {
        left,
        op: BinOp::Eq,
        right,
    } = expr
    else {
        return None;
    };
    let (
        Expr::Column {
            table: Some(lt),
            name: lc,
        },
        Expr::Column {
            table: Some(rt),
            name: rc,
        },
    ) = (left.as_ref(), right.as_ref())
    else {
        return None;
    };
    if lt == target_ref && rt == source_ref {
        Some((lc.clone(), rc.clone()))
    } else if lt == source_ref && rt == target_ref {
        Some((rc.clone(), lc.clone()))
    } else {
        None
    }
}

fn to_merge_val(expr: Expr, target_ref: &str, source_ref: &str) -> MergeValue {
    match expr {
        Expr::Column {
            table: Some(ref t),
            name,
        } if t == source_ref => MergeValue::SourceCol(name),
        other => MergeValue::Expr(rewrite_merge_aliases(&other, target_ref, source_ref)),
    }
}

fn lower_merge_clause(
    clause: &ast::MergeClause,
    target_ref: &str,
    source_ref: &str,
    ctx: &mut LowerCtx<'_>,
) -> Result<MergeClause, ProbeSkipReason> {
    let kind = match clause.clause_kind {
        MergeClauseKind::Matched => MergeMatchKind::Matched,
        MergeClauseKind::NotMatched | MergeClauseKind::NotMatchedByTarget => {
            MergeMatchKind::NotMatchedByTarget
        }
        MergeClauseKind::NotMatchedBySource => MergeMatchKind::NotMatchedBySource,
    };
    let condition = clause
        .predicate
        .as_ref()
        .map(|p| {
            lower_expr(p, StrLiteralTypeCtx::Unconstrained, ctx)
                .map(|e| rewrite_merge_aliases(&e, target_ref, source_ref))
        })
        .transpose()?;
    let action = match &clause.action {
        SqlMergeAction::Delete { .. } => MergeAction::Delete,
        SqlMergeAction::DoNothing { .. } => MergeAction::DoNothing,
        SqlMergeAction::Update(upd) => {
            if upd.update_predicate.is_some() || upd.delete_predicate.is_some() {
                return Err(ProbeSkipReason::UnsupportedSql(
                    "merge_clause_predicate".into(),
                ));
            }
            let MergeUpdateKind::Set(assignments) = &upd.kind else {
                return Err(ProbeSkipReason::UnsupportedSql(
                    "merge_update_wildcard".into(),
                ));
            };
            let mut sets = Vec::with_capacity(assignments.len());
            for a in assignments {
                let AssignmentTarget::ColumnName(obj) = &a.target else {
                    return Err(ProbeSkipReason::UnsupportedSql(
                        "tuple_set_assignment".into(),
                    ));
                };
                let col = object_name_single(obj)?;
                let lowered = lower_expr(&a.value, StrLiteralTypeCtx::Constrained, ctx)?;
                sets.push((col, to_merge_val(lowered, target_ref, source_ref)));
            }
            MergeAction::Update { sets }
        }
        SqlMergeAction::Insert(ins) => {
            if ins.insert_predicate.is_some() {
                return Err(ProbeSkipReason::UnsupportedSql(
                    "merge_clause_predicate".into(),
                ));
            }
            let MergeInsertKind::Values(vals) = &ins.kind else {
                return Err(ProbeSkipReason::UnsupportedSql("merge_insert_kind".into()));
            };
            if vals.rows.len() != 1 || vals.rows[0].content.len() != ins.columns.len() {
                return Err(ProbeSkipReason::UnsupportedSql(
                    "merge_insert_values".into(),
                ));
            }
            let mut cols = Vec::with_capacity(ins.columns.len());
            for (obj, val_expr) in ins.columns.iter().zip(&vals.rows[0].content) {
                let col = object_name_single(obj)?;
                let lowered = lower_expr(val_expr, StrLiteralTypeCtx::Constrained, ctx)?;
                cols.push((col, to_merge_val(lowered, target_ref, source_ref)));
            }
            MergeAction::Insert { columns: cols }
        }
    };
    Ok(MergeClause {
        kind,
        condition,
        action,
    })
}
