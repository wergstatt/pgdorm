//! Lowering of `Query`, `With`/`Cte`, `SetExpr`, `Select`, `TableFactor`, `Join`, `OrderBy`, `Limit`, and `LockClause`.

use sqlparser::ast::{
    self, CteAsMaterialized, Distinct, Expr as SqlExpr, GroupByExpr, JoinConstraint, JoinOperator,
    LimitClause, LockClause, LockType, NonBlock, OrderByExpr, OrderByKind, OrderBySort, Query,
    Select, SelectItem as SqlSelectItem, SelectItemQualifiedWildcardKind, SetExpr, SetOperator,
    SetQuantifier, Statement, TableAlias, TableFactor, TableWithJoins, Value as SqlValue,
};

use crate::wire_sql::dml::{lower_delete, lower_insert, lower_merge, lower_update};
use crate::wire_sql::expr::lower_expr;
use crate::wire_sql::literals::{
    build_values_unnest_table, parse_placeholder_slot, try_lower_literal_in_list,
    try_lower_values_matrix, unwrap_nested, StrLiteralTypeCtx,
};
use crate::wire_sql::types::{object_name_single, object_name_to_pair, pg_ident};
use crate::wire_sql::LowerCtx;
use pgdorm_compiler::ast::{
    Expr, GroupByItem, JoinClause, JoinCondition, JoinKind, LockMode, OrderBy, RowLock,
    RowLockWait, SelectColumn, SelectItem, SelectStmt, UnnestTable,
};
use pgdorm_compiler::compose::{CteDef, CteMaterialized, QueryAst, SetOpKind, SetOpStmt, WithStmt};
use pgdorm_compiler::coverage::ProbeSkipReason;

/// Lower a top-level or CTE `Query` into `QueryAst`.
pub(crate) fn lower_query(
    query: &Query,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if query.fetch.is_some()
        || query.for_clause.is_some()
        || !query.pipe_operators.is_empty()
        || query.settings.is_some()
        || query.format_clause.is_some()
    {
        return Err(ProbeSkipReason::UnsupportedSql("query_modifier".into()));
    }
    let prev_cte_len = ctx.cte_names.len();
    let saved_hoisted =
        (!is_top_level && query.with.is_some()).then(|| std::mem::take(&mut ctx.hoisted_ctes));
    let user_ctes = match &query.with {
        Some(with) => lower_with_ctes(with, ctx)?,
        None => Vec::new(),
    };
    let mut main = lower_set_expr(&query.body, query, is_top_level, ctx)?;
    ctx.cte_names.truncate(prev_cte_len);

    if is_top_level {
        let hoisted = std::mem::take(&mut ctx.hoisted_ctes);
        let mut all_ctes = user_ctes;
        all_ctes.extend(hoisted);
        if !all_ctes.is_empty() {
            main = QueryAst::With(Box::new(WithStmt {
                ctes: all_ctes,
                main,
                tag: None,
            }));
        }
    } else if let Some(outer_hoisted) = saved_hoisted {
        let local_hoisted = std::mem::replace(&mut ctx.hoisted_ctes, outer_hoisted);
        let mut all_ctes = user_ctes;
        all_ctes.extend(local_hoisted);
        if !all_ctes.is_empty() {
            main = QueryAst::With(Box::new(WithStmt {
                ctes: all_ctes,
                main,
                tag: None,
            }));
        }
    }
    Ok(main)
}

/// Lower a subquery (`EXISTS`, `IN (SELECT ...)`, scalar subquery) into a `SelectStmt`.
pub(crate) fn lower_subquery_to_select(
    query: &Query,
    ctx: &mut LowerCtx<'_>,
) -> Result<SelectStmt, ProbeSkipReason> {
    ctx.in_subquery_depth += 1;
    let res = lower_query(query, false, ctx);
    ctx.in_subquery_depth -= 1;
    match res? {
        QueryAst::Select(sel) => Ok(*sel),
        _ => Err(ProbeSkipReason::UnsupportedSql("complex_subquery".into())),
    }
}

fn lower_with_ctes(
    with: &ast::With,
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<CteDef>, ProbeSkipReason> {
    let mut defs = Vec::with_capacity(with.cte_tables.len());
    for cte in &with.cte_tables {
        let name = pg_ident(&cte.alias.name);
        let columns: Vec<String> = cte
            .alias
            .columns
            .iter()
            .map(|c| pg_ident(&c.name))
            .collect();
        let materialized = cte.materialized.as_ref().map(|m| match m {
            CteAsMaterialized::Materialized => CteMaterialized::Materialized,
            CteAsMaterialized::NotMaterialized => CteMaterialized::NotMaterialized,
        });
        if with.recursive {
            ctx.cte_names.push(name.clone());
        }
        let saved_hoisted = std::mem::take(&mut ctx.hoisted_ctes);
        let body_res = lower_cte_body(&cte.query, with.recursive, &name, ctx);
        let local_hoisted = std::mem::replace(&mut ctx.hoisted_ctes, saved_hoisted);
        let (base, recursive_step, recursive) = body_res?;
        if with.recursive
            && local_hoisted
                .iter()
                .any(|h| ast_references_cte(&h.base, &name))
        {
            return Err(ProbeSkipReason::UnsupportedSql(
                "recursive_cte_derived_table".into(),
            ));
        }
        defs.extend(local_hoisted);
        if !with.recursive {
            ctx.cte_names.push(name.clone());
        }
        defs.push(CteDef {
            name,
            columns,
            recursive,
            materialized,
            base,
            recursive_step,
            search: None,
            cycle: None,
        });
    }
    Ok(defs)
}

type LoweredCteBody = (QueryAst, Option<(bool, QueryAst)>, bool);

fn lower_cte_body(
    query: &Query,
    is_with_recursive: bool,
    cte_name: &str,
    ctx: &mut LowerCtx<'_>,
) -> Result<LoweredCteBody, ProbeSkipReason> {
    if is_with_recursive && query.order_by.is_none() && query.limit_clause.is_none() {
        if let SetExpr::SetOperation {
            op: SetOperator::Union,
            set_quantifier,
            left,
            right,
        } = query.body.as_ref()
        {
            let is_all = matches!(set_quantifier, SetQuantifier::All);
            if matches!(
                set_quantifier,
                SetQuantifier::All | SetQuantifier::None | SetQuantifier::Distinct
            ) {
                let left_ast = lower_bare_set_expr(left, ctx)?;
                let right_ast = lower_bare_set_expr(right, ctx)?;
                if ast_references_cte(&right_ast, cte_name) {
                    return Ok((left_ast, Some((is_all, right_ast)), true));
                }
            }
        }
    }
    let base = lower_query(query, false, ctx)?;
    let recursive = is_with_recursive && ast_references_cte(&base, cte_name);
    Ok((base, None, recursive))
}

fn ast_references_cte(ast: &QueryAst, cte_name: &str) -> bool {
    match ast {
        QueryAst::Select(s) => {
            (s.schema.is_none() && s.table == cte_name)
                || s.joins.iter().any(|j| {
                    (j.schema.is_none() && j.table == cte_name)
                        || j.lateral_subquery
                            .as_deref()
                            .is_some_and(|l| ast_references_cte(l, cte_name))
                })
        }
        QueryAst::SetOp(s) => {
            ast_references_cte(&s.left, cte_name) || ast_references_cte(&s.right, cte_name)
        }
        QueryAst::With(w) => {
            w.ctes.iter().any(|c| ast_references_cte(&c.base, cte_name))
                || ast_references_cte(&w.main, cte_name)
        }
        _ => false,
    }
}

fn lower_bare_set_expr(
    body: &SetExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    let dummy = Query {
        with: None,
        body: Box::new(SetExpr::Values(ast::Values {
            explicit_row: false,
            rows: Vec::new(),
            value_keyword: false,
        })),
        order_by: None,
        limit_clause: None,
        fetch: None,
        locks: Vec::new(),
        for_clause: None,
        settings: None,
        format_clause: None,
        pipe_operators: Vec::new(),
    };
    lower_set_expr(body, &dummy, false, ctx)
}

fn lower_set_expr(
    body: &SetExpr,
    outer: &Query,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    match body {
        SetExpr::Select(sel) => {
            let stmt = lower_select(sel, outer, is_top_level, ctx)?;
            Ok(QueryAst::Select(Box::new(stmt)))
        }
        SetExpr::Query(inner) => {
            if outer.order_by.is_none() && outer.limit_clause.is_none() && outer.locks.is_empty() {
                lower_query(inner, is_top_level && outer.with.is_none(), ctx)
            } else {
                Err(ProbeSkipReason::UnsupportedSql(
                    "parenthesized_query_tail".into(),
                ))
            }
        }
        SetExpr::SetOperation {
            left,
            op,
            set_quantifier,
            right,
        } => lower_set_operation(left, *op, *set_quantifier, right, outer, is_top_level, ctx),
        SetExpr::Values(values) => lower_values(values, outer, is_top_level, ctx),
        SetExpr::Insert(Statement::Insert(ins)) => lower_insert(ins, false, ctx),
        SetExpr::Update(Statement::Update(upd)) => lower_update(upd, false, ctx),
        SetExpr::Delete(Statement::Delete(del)) => lower_delete(del, false, ctx),
        SetExpr::Merge(Statement::Merge(m)) => lower_merge(m, false, ctx),
        _ => Err(ProbeSkipReason::UnsupportedSql("set_expr".into())),
    }
}

fn lower_set_operation(
    left: &SetExpr,
    op: SetOperator,
    quant: SetQuantifier,
    right: &SetExpr,
    outer: &Query,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if !outer.locks.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("set_op_lock".into()));
    }
    let kind = match (op, quant) {
        (SetOperator::Union, SetQuantifier::All) => SetOpKind::UnionAll,
        (SetOperator::Union, SetQuantifier::None | SetQuantifier::Distinct) => SetOpKind::Union,
        (SetOperator::Intersect, SetQuantifier::All) => SetOpKind::IntersectAll,
        (SetOperator::Intersect, SetQuantifier::None | SetQuantifier::Distinct) => {
            SetOpKind::Intersect
        }
        (SetOperator::Except, SetQuantifier::All) => SetOpKind::ExceptAll,
        (SetOperator::Except, SetQuantifier::None | SetQuantifier::Distinct) => SetOpKind::Except,
        _ => return Err(ProbeSkipReason::UnsupportedSql("set_quantifier".into())),
    };
    let left_ast = lower_bare_set_expr(left, ctx)?;
    let right_ast = lower_bare_set_expr(right, ctx)?;
    let order_by = lower_order_by_opt(outer.order_by.as_ref(), ctx)?;
    let (limit, offset) = lower_limit_offset(outer.limit_clause.as_ref(), is_top_level, ctx)?;
    if offset.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("set_op_offset".into()));
    }
    Ok(QueryAst::SetOp(Box::new(SetOpStmt {
        op: kind,
        left: left_ast,
        right: right_ast,
        order_by,
        limit,
        tag: None,
    })))
}

fn lower_values(
    values: &ast::Values,
    outer: &Query,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<QueryAst, ProbeSkipReason> {
    if values.rows.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("empty_values".into()));
    }
    let order_by_tail = lower_order_by_opt(outer.order_by.as_ref(), ctx)?;
    let (limit, offset) = lower_limit_offset(outer.limit_clause.as_ref(), is_top_level, ctx)?;
    if let Some((col_types, col_arrays)) = try_lower_values_matrix(&values.rows)? {
        let unnest = build_values_unnest_table(col_types, col_arrays);
        let items = unnest
            .columns
            .iter()
            .map(|c| {
                SelectItem::Column(SelectColumn {
                    table: Some(unnest.alias.clone()),
                    name: c.clone(),
                })
            })
            .collect();
        let order_by = if order_by_tail.is_empty() {
            vec![OrderBy {
                table: Some(unnest.alias.clone()),
                column: "ord".to_owned(),
                descending: false,
                nulls_first: false,
                nulls_last: false,
                expr: None,
            }]
        } else {
            order_by_tail
        };
        return Ok(QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: String::new(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: Some(unnest),
            items,
            joins: Vec::new(),
            filter: None,
            group_by: Vec::new(),
            having: None,
            qualify: None,
            order_by,
            limit,
            offset,
            for_lock: None,
            tag: None,
        })));
    }
    if values.rows.len() == 1 {
        let items = values.rows[0]
            .content
            .iter()
            .map(|e| {
                Ok(SelectItem::Expr {
                    expr: lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx)?,
                    alias: None,
                })
            })
            .collect::<Result<Vec<_>, ProbeSkipReason>>()?;
        return Ok(QueryAst::Select(Box::new(SelectStmt {
            schema: None,
            table: String::new(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            items,
            joins: Vec::new(),
            filter: None,
            group_by: Vec::new(),
            having: None,
            qualify: None,
            order_by: order_by_tail,
            limit,
            offset,
            for_lock: None,
            tag: None,
        })));
    }
    Err(ProbeSkipReason::UnsupportedSql(
        "multi_row_values_expr".into(),
    ))
}

fn lower_select(
    sel: &Select,
    outer: &Query,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<SelectStmt, ProbeSkipReason> {
    if sel.into.is_some()
        || !sel.named_window.is_empty()
        || !sel.lateral_views.is_empty()
        || sel.prewhere.is_some()
        || !sel.connect_by.is_empty()
    {
        return Err(ProbeSkipReason::UnsupportedSql("select_clause".into()));
    }
    let (schema, table, table_alias, is_cte_ref, unnest_from, joins) =
        lower_from_clauses(&sel.from, ctx)?;
    let mut items = Vec::with_capacity(sel.projection.len() + 1);
    if let Some(dist) = &sel.distinct {
        match dist {
            Distinct::All => {}
            Distinct::Distinct => items.push(SelectItem::Distinct(Vec::new())),
            Distinct::On(exprs) => {
                let lowered = exprs
                    .iter()
                    .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
                    .collect::<Result<Vec<_>, _>>()?;
                items.push(SelectItem::Distinct(lowered));
            }
        }
    }
    for proj in &sel.projection {
        items.push(lower_select_item(proj, ctx)?);
    }
    let filter = sel
        .selection
        .as_ref()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .transpose()?;
    let group_by = lower_group_by(&sel.group_by, ctx)?;
    let having = sel
        .having
        .as_ref()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .transpose()?;
    let qualify = sel
        .qualify
        .as_ref()
        .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
        .transpose()?;
    let order_by = lower_order_by_opt(outer.order_by.as_ref(), ctx)?;
    let (limit, offset) = lower_limit_offset(outer.limit_clause.as_ref(), is_top_level, ctx)?;
    let for_lock = lower_locks(&outer.locks)?;

    Ok(SelectStmt {
        schema,
        table,
        table_alias,
        is_cte_ref,
        unnest_from,
        items,
        joins,
        filter,
        group_by,
        having,
        qualify,
        order_by,
        limit,
        offset,
        for_lock,
        tag: None,
    })
}

type LoweredFrom = (
    Option<String>,
    String,
    Option<String>,
    bool,
    Option<UnnestTable>,
    Vec<JoinClause>,
);

fn lower_from_clauses(
    from: &[TableWithJoins],
    ctx: &mut LowerCtx<'_>,
) -> Result<LoweredFrom, ProbeSkipReason> {
    let Some((first, rest)) = from.split_first() else {
        return Ok((None, String::new(), None, false, None, Vec::new()));
    };
    let (schema, table, alias, is_cte, unnest, mut joins) =
        lower_base_table_with_joins(first, ctx)?;
    for twj in rest {
        lower_table_factor_as_join(
            &twj.relation,
            JoinKind::Cross,
            JoinCondition::None,
            &mut joins,
            ctx,
        )?;
        for join in &twj.joins {
            lower_join(join, &mut joins, ctx)?;
        }
    }
    Ok((schema, table, alias, is_cte, unnest, joins))
}

fn lower_base_table_with_joins(
    twj: &TableWithJoins,
    ctx: &mut LowerCtx<'_>,
) -> Result<LoweredFrom, ProbeSkipReason> {
    let (schema, table, alias, is_cte, unnest, mut joins) =
        lower_base_table_factor(&twj.relation, ctx)?;
    for join in &twj.joins {
        lower_join(join, &mut joins, ctx)?;
    }
    Ok((schema, table, alias, is_cte, unnest, joins))
}

/// Hoist a non-`LATERAL` derived table into a `WITH _wire_sub_N AS NOT MATERIALIZED` CTE.
pub(crate) fn hoist_derived_to_cte(
    subquery: &Query,
    alias: Option<&TableAlias>,
    ctx: &mut LowerCtx<'_>,
) -> Result<(String, Option<String>), ProbeSkipReason> {
    if ctx.in_subquery_depth > 0 {
        return Err(ProbeSkipReason::UnsupportedSql(
            "derived_table_in_subquery".into(),
        ));
    }
    let lowered = lower_query(subquery, false, ctx)?;
    let cte_name = format!("_wire_sub_{}", ctx.next_sub_id);
    ctx.next_sub_id += 1;
    let alias_cols: Vec<String> = alias
        .map(|a| a.columns.iter().map(|c| pg_ident(&c.name)).collect())
        .unwrap_or_default();
    let user_alias = alias.map(|a| pg_ident(&a.name));
    ctx.hoisted_ctes.push(CteDef {
        name: cte_name.clone(),
        columns: alias_cols,
        recursive: false,
        materialized: Some(CteMaterialized::NotMaterialized),
        base: lowered,
        recursive_step: None,
        search: None,
        cycle: None,
    });
    ctx.cte_names.push(cte_name.clone());
    Ok((cte_name, user_alias))
}

fn lower_base_table_factor(
    factor: &TableFactor,
    ctx: &mut LowerCtx<'_>,
) -> Result<LoweredFrom, ProbeSkipReason> {
    match factor {
        TableFactor::Table {
            name,
            alias,
            args,
            sample,
            ..
        } => {
            if sample.is_some() {
                return Err(ProbeSkipReason::UnsupportedSql("tablesample".into()));
            }
            if args.is_some() {
                return Err(ProbeSkipReason::UnsupportedSql("srf_in_from".into()));
            }
            let (schema, table) = object_name_to_pair(name)?;
            let is_cte = schema.is_none() && ctx.cte_names.iter().any(|c| c == &table);
            let table_alias = lower_table_alias_name(alias.as_ref())?;
            Ok((schema, table, table_alias, is_cte, None, Vec::new()))
        }
        TableFactor::Derived {
            lateral: false,
            subquery,
            alias,
            sample: None,
        } => {
            let (cte_name, user_alias) = hoist_derived_to_cte(subquery, alias.as_ref(), ctx)?;
            Ok((None, cte_name, user_alias, true, None, Vec::new()))
        }
        TableFactor::Derived {
            sample: Some(_), ..
        } => Err(ProbeSkipReason::UnsupportedSql("tablesample".into())),
        TableFactor::Derived { lateral: true, .. } => {
            Err(ProbeSkipReason::UnsupportedSql("lateral_base_from".into()))
        }
        TableFactor::UNNEST {
            alias,
            array_exprs,
            with_offset: false,
            ..
        } => {
            let unnest = lower_unnest_factor(array_exprs, alias.as_ref())?;
            Ok((None, String::new(), None, false, Some(unnest), Vec::new()))
        }
        TableFactor::NestedJoin {
            table_with_joins,
            alias: None,
        } => lower_base_table_with_joins(table_with_joins, ctx),
        TableFactor::TableFunction { .. } | TableFactor::Function { .. } => {
            Err(ProbeSkipReason::UnsupportedSql("srf_in_from".into()))
        }
        _ => Err(ProbeSkipReason::UnsupportedSql("table_factor".into())),
    }
}

fn lower_unnest_factor(
    array_exprs: &[SqlExpr],
    alias: Option<&TableAlias>,
) -> Result<UnnestTable, ProbeSkipReason> {
    if array_exprs.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("unnest_expr".into()));
    }
    let mut column_types = Vec::with_capacity(array_exprs.len());
    let mut column_arrays = Vec::with_capacity(array_exprs.len());
    for expr in array_exprs {
        let SqlExpr::Array(arr) = unwrap_nested(expr) else {
            return Err(ProbeSkipReason::UnsupportedSql("unnest_expr".into()));
        };
        let (elem_ty, vals) = try_lower_literal_in_list(&arr.elem, true)
            .ok_or_else(|| ProbeSkipReason::UnsupportedSql("unnest_expr".into()))?;
        column_types.push(elem_ty);
        column_arrays.push(vals);
    }
    let table_alias = alias
        .map(|a| pg_ident(&a.name))
        .unwrap_or_else(|| "_u".to_owned());
    let columns = match alias {
        Some(a) if !a.columns.is_empty() => {
            let mut cols: Vec<String> = a.columns.iter().map(|c| pg_ident(&c.name)).collect();
            if cols.len() == array_exprs.len() + 1 {
                cols.pop();
            }
            if cols.len() != array_exprs.len() {
                return Err(ProbeSkipReason::UnsupportedSql("unnest_alias_cols".into()));
            }
            cols
        }
        _ => (0..array_exprs.len()).map(|i| format!("c{i}")).collect(),
    };
    Ok(UnnestTable {
        alias: table_alias,
        columns,
        column_types,
        column_arrays,
    })
}

fn lower_join_op(
    op: &JoinOperator,
    ctx: &mut LowerCtx<'_>,
) -> Result<(JoinKind, JoinCondition), ProbeSkipReason> {
    let (kind, constraint) = match op {
        JoinOperator::Join(c) | JoinOperator::Inner(c) => (JoinKind::Inner, c),
        JoinOperator::Left(c) | JoinOperator::LeftOuter(c) => (JoinKind::Left, c),
        JoinOperator::Right(c) | JoinOperator::RightOuter(c) => (JoinKind::Right, c),
        JoinOperator::FullOuter(c) => (JoinKind::Full, c),
        JoinOperator::CrossJoin(c) => (JoinKind::Cross, c),
        _ => return Err(ProbeSkipReason::UnsupportedSql("join_operator".into())),
    };
    let condition = match constraint {
        JoinConstraint::None => JoinCondition::None,
        JoinConstraint::On(expr) => {
            JoinCondition::OnExpr(lower_expr(expr, StrLiteralTypeCtx::Unconstrained, ctx)?)
        }
        JoinConstraint::Using(cols) => {
            let names = cols
                .iter()
                .map(object_name_single)
                .collect::<Result<Vec<_>, _>>()?;
            JoinCondition::Using(names)
        }
        JoinConstraint::Natural => {
            return Err(ProbeSkipReason::UnsupportedSql("natural_join".into()));
        }
        JoinConstraint::UsingAlias(_, _) => {
            return Err(ProbeSkipReason::UnsupportedSql("join_using_alias".into()));
        }
    };
    Ok((kind, condition))
}

pub(crate) fn lower_table_alias_name(
    alias: Option<&TableAlias>,
) -> Result<Option<String>, ProbeSkipReason> {
    let Some(a) = alias else {
        return Ok(None);
    };
    if !a.columns.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql(
            "table_alias_columns".into(),
        ));
    }
    Ok(Some(pg_ident(&a.name)))
}

fn lower_join(
    join: &ast::Join,
    out: &mut Vec<JoinClause>,
    ctx: &mut LowerCtx<'_>,
) -> Result<(), ProbeSkipReason> {
    let (kind, condition) = lower_join_op(&join.join_operator, ctx)?;
    lower_table_factor_as_join(&join.relation, kind, condition, out, ctx)
}

fn lower_table_factor_as_join(
    relation: &TableFactor,
    kind: JoinKind,
    condition: JoinCondition,
    out: &mut Vec<JoinClause>,
    ctx: &mut LowerCtx<'_>,
) -> Result<(), ProbeSkipReason> {
    match relation {
        TableFactor::Table {
            name,
            alias,
            args: None,
            sample: None,
            ..
        } => {
            let (schema, table) = object_name_to_pair(name)?;
            let table_alias = lower_table_alias_name(alias.as_ref())?;
            out.push(JoinClause {
                kind,
                schema,
                table,
                alias: table_alias,
                condition,
                extra_filter: None,
                lateral_subquery: None,
                unnest: None,
            });
            Ok(())
        }
        TableFactor::Table {
            sample: Some(_), ..
        }
        | TableFactor::Derived {
            sample: Some(_), ..
        } => Err(ProbeSkipReason::UnsupportedSql("tablesample".into())),
        TableFactor::Table { args: Some(_), .. }
        | TableFactor::TableFunction { .. }
        | TableFactor::Function { .. } => {
            Err(ProbeSkipReason::UnsupportedSql("srf_in_from".into()))
        }
        TableFactor::Derived {
            lateral,
            subquery,
            alias,
            sample: None,
        } => {
            let clause =
                lower_derived_join(*lateral, subquery, alias.as_ref(), kind, condition, ctx)?;
            out.push(clause);
            Ok(())
        }
        TableFactor::UNNEST {
            alias,
            array_exprs,
            with_offset: false,
            ..
        } => {
            let unnest = lower_unnest_factor(array_exprs, alias.as_ref())?;
            out.push(JoinClause {
                kind,
                schema: None,
                table: String::new(),
                alias: None,
                condition,
                extra_filter: None,
                lateral_subquery: None,
                unnest: Some(unnest),
            });
            Ok(())
        }
        TableFactor::NestedJoin { .. } => {
            Err(ProbeSkipReason::UnsupportedSql("nested_join_tree".into()))
        }
        _ => Err(ProbeSkipReason::UnsupportedSql("table_factor".into())),
    }
}

fn lower_derived_join(
    lateral: bool,
    subquery: &Query,
    alias: Option<&TableAlias>,
    kind: JoinKind,
    condition: JoinCondition,
    ctx: &mut LowerCtx<'_>,
) -> Result<JoinClause, ProbeSkipReason> {
    if lateral || ctx.in_subquery_depth > 0 {
        let user_alias = lower_table_alias_name(alias)?;
        let lowered = lower_query(subquery, false, ctx)?;
        let prefix = if lateral { "_lat_" } else { "_sub_" };
        let table = match &user_alias {
            Some(a) => a.clone(),
            None => {
                let id = ctx.next_sub_id;
                ctx.next_sub_id += 1;
                format!("{prefix}{id}")
            }
        };
        return Ok(JoinClause {
            kind,
            schema: None,
            table,
            alias: user_alias,
            condition,
            extra_filter: None,
            lateral_subquery: Some(Box::new(lowered)),
            unnest: None,
        });
    }
    let (cte_name, user_alias) = hoist_derived_to_cte(subquery, alias, ctx)?;
    Ok(JoinClause {
        kind,
        schema: None,
        table: cte_name,
        alias: user_alias,
        condition,
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
    })
}

fn lower_select_item(
    item: &SqlSelectItem,
    ctx: &mut LowerCtx<'_>,
) -> Result<SelectItem, ProbeSkipReason> {
    match item {
        SqlSelectItem::UnnamedExpr(expr) => {
            let lowered = lower_expr(expr, StrLiteralTypeCtx::Unconstrained, ctx)?;
            if let Expr::Column { table, name } = lowered {
                Ok(SelectItem::Column(SelectColumn { table, name }))
            } else {
                Ok(SelectItem::Expr {
                    expr: lowered,
                    alias: None,
                })
            }
        }
        SqlSelectItem::ExprWithAlias { expr, alias } => Ok(SelectItem::Expr {
            expr: lower_expr(expr, StrLiteralTypeCtx::Unconstrained, ctx)?,
            alias: Some(pg_ident(alias)),
        }),
        SqlSelectItem::Wildcard(_) => Ok(SelectItem::Expr {
            expr: Expr::Star,
            alias: None,
        }),
        SqlSelectItem::QualifiedWildcard(kind, _) => match kind {
            SelectItemQualifiedWildcardKind::ObjectName(obj) => Ok(SelectItem::Expr {
                expr: Expr::QualifiedStar(object_name_single(obj)?),
                alias: None,
            }),
            SelectItemQualifiedWildcardKind::Expr(_) => {
                Err(ProbeSkipReason::UnsupportedSql("expr_wildcard".into()))
            }
        },
        SqlSelectItem::ExprWithAliases { .. } => {
            Err(ProbeSkipReason::UnsupportedSql("expr_with_aliases".into()))
        }
    }
}

fn lower_group_by(
    gb: &GroupByExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<GroupByItem>, ProbeSkipReason> {
    let GroupByExpr::Expressions(exprs, mods) = gb else {
        return Err(ProbeSkipReason::UnsupportedSql("group_by_all".into()));
    };
    if !mods.is_empty() {
        return Err(ProbeSkipReason::UnsupportedSql("group_by_modifier".into()));
    }
    let mut out = Vec::with_capacity(exprs.len());
    for expr in exprs {
        match expr {
            SqlExpr::Rollup(sets) => {
                let flat = flatten_grouping_vecs(sets, ctx)?;
                out.push(GroupByItem::Rollup(flat));
            }
            SqlExpr::Cube(sets) => {
                let flat = flatten_grouping_vecs(sets, ctx)?;
                out.push(GroupByItem::Cube(flat));
            }
            SqlExpr::GroupingSets(sets) => {
                let lowered = sets
                    .iter()
                    .map(|set| {
                        set.iter()
                            .map(|e| lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx))
                            .collect::<Result<Vec<_>, _>>()
                    })
                    .collect::<Result<Vec<_>, _>>()?;
                out.push(GroupByItem::GroupingSets(lowered));
            }
            other => {
                out.push(GroupByItem::Expr(lower_expr(
                    other,
                    StrLiteralTypeCtx::Unconstrained,
                    ctx,
                )?));
            }
        }
    }
    Ok(out)
}

fn flatten_grouping_vecs(
    sets: &[Vec<SqlExpr>],
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<Expr>, ProbeSkipReason> {
    let mut out = Vec::new();
    for set in sets {
        for e in set {
            out.push(lower_expr(e, StrLiteralTypeCtx::Unconstrained, ctx)?);
        }
    }
    Ok(out)
}

fn lower_order_by_opt(
    ob: Option<&ast::OrderBy>,
    ctx: &mut LowerCtx<'_>,
) -> Result<Vec<OrderBy>, ProbeSkipReason> {
    let Some(ob) = ob else {
        return Ok(Vec::new());
    };
    if ob.interpolate.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql(
            "order_by_interpolate".into(),
        ));
    }
    let OrderByKind::Expressions(exprs) = &ob.kind else {
        return Err(ProbeSkipReason::UnsupportedSql("order_by_all".into()));
    };
    exprs.iter().map(|e| lower_order_by_expr(e, ctx)).collect()
}

/// Lower one `OrderByExpr` into `pgdorm_compiler::ast::OrderBy`.
pub(crate) fn lower_order_by_expr(
    ob: &OrderByExpr,
    ctx: &mut LowerCtx<'_>,
) -> Result<OrderBy, ProbeSkipReason> {
    if ob.with_fill.is_some() {
        return Err(ProbeSkipReason::UnsupportedSql("order_by_with_fill".into()));
    }
    let descending = match &ob.options.sort {
        None | Some(OrderBySort::Asc) => false,
        Some(OrderBySort::Desc) => true,
        Some(OrderBySort::Using(_)) => {
            return Err(ProbeSkipReason::UnsupportedSql("order_by_using".into()));
        }
    };
    let nulls_first = ob.options.nulls_first == Some(true);
    let nulls_last = ob.options.nulls_first == Some(false);
    let lowered = lower_expr(&ob.expr, StrLiteralTypeCtx::Unconstrained, ctx)?;
    match lowered {
        Expr::Column { table, name } => Ok(OrderBy {
            table,
            column: name,
            descending,
            nulls_first,
            nulls_last,
            expr: None,
        }),
        other => Ok(OrderBy {
            table: None,
            column: String::new(),
            descending,
            nulls_first,
            nulls_last,
            expr: Some(other),
        }),
    }
}

fn lower_limit_value(
    expr: &SqlExpr,
    is_top_level: bool,
    slot_out: &mut Option<usize>,
) -> Result<Option<i64>, ProbeSkipReason> {
    match unwrap_nested(expr) {
        SqlExpr::Value(v) => match &v.value {
            SqlValue::Number(raw, _) => raw
                .parse::<i64>()
                .map(Some)
                .map_err(|_| ProbeSkipReason::UnsupportedSql("expr_limit_offset".into())),
            SqlValue::Placeholder(raw) if is_top_level => {
                let slot = parse_placeholder_slot(raw)
                    .ok_or_else(|| ProbeSkipReason::UnsupportedSql("non_pg_placeholder".into()))?;
                *slot_out = Some(slot);
                Ok(None)
            }
            SqlValue::Null => Ok(None),
            _ => Err(ProbeSkipReason::UnsupportedSql("expr_limit_offset".into())),
        },
        _ => Err(ProbeSkipReason::UnsupportedSql("expr_limit_offset".into())),
    }
}

fn lower_limit_offset(
    clause: Option<&LimitClause>,
    is_top_level: bool,
    ctx: &mut LowerCtx<'_>,
) -> Result<(Option<i64>, Option<i64>), ProbeSkipReason> {
    let Some(clause) = clause else {
        return Ok((None, None));
    };
    match clause {
        LimitClause::LimitOffset {
            limit,
            offset,
            limit_by,
        } => {
            if !limit_by.is_empty() {
                return Err(ProbeSkipReason::UnsupportedSql("limit_by".into()));
            }
            let lim = match limit {
                Some(e) => lower_limit_value(e, is_top_level, &mut ctx.limit_slot)?,
                None => None,
            };
            let off = match offset {
                Some(o) => lower_limit_value(&o.value, is_top_level, &mut ctx.offset_slot)?,
                None => None,
            };
            Ok((lim, off))
        }
        LimitClause::OffsetCommaLimit { offset, limit } => {
            let lim = lower_limit_value(limit, is_top_level, &mut ctx.limit_slot)?;
            let off = lower_limit_value(offset, is_top_level, &mut ctx.offset_slot)?;
            Ok((lim, off))
        }
    }
}

fn lower_locks(locks: &[LockClause]) -> Result<Option<RowLock>, ProbeSkipReason> {
    let Some(first) = locks.first() else {
        return Ok(None);
    };
    let mode = match first.lock_type {
        LockType::Update => LockMode::ForUpdate,
        LockType::Share => LockMode::ForShare,
    };
    let wait = match first.nonblock {
        None => RowLockWait::Wait,
        Some(NonBlock::Nowait) => RowLockWait::Nowait,
        Some(NonBlock::SkipLocked) => RowLockWait::SkipLocked,
    };
    let mut of_tables = Vec::new();
    for lc in locks {
        if let Some(of) = &lc.of {
            of_tables.push(object_name_single(of)?);
        }
    }
    Ok(Some(RowLock {
        mode,
        of_tables,
        wait,
    }))
}
