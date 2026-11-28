//! Statement emitters (`SELECT`, `INSERT`, `UNNEST`, `UPDATE`, `DELETE`, `MERGE`, `EXPLAIN`).

use pgdorm_ir::{PgType, Value};

use crate::ast::{
    DeleteStmt, GroupByItem, InsertManyStmt, InsertStmt, InsertValue, JoinCondition, MergeAction,
    MergeReturningItem, MergeSource, MergeStmt, OnConflictAction, RowLockWait, SelectColumn,
    SelectItem, SelectStmt, UpdateStmt, UpdateValue,
};
use crate::ddl::{qualify_table, quote_ident};
use crate::writer::{compute_shape_hash, CompiledQuery, SqlWriter};

fn write_select_col(w: &mut SqlWriter, col: &SelectColumn, qualify: bool) {
    if qualify {
        if let Some(t) = &col.table {
            w.push_str(&quote_ident(t));
            w.push_str(".");
        }
    }
    w.push_str(&quote_ident(&col.name));
}

fn write_select_item(w: &mut SqlWriter, item: &SelectItem, qualify: bool) {
    match item {
        SelectItem::Column(col) => write_select_col(w, col, qualify),
        SelectItem::Expr { expr, alias } => {
            w.write_expr(expr, 0, qualify);
            if let Some(a) = alias {
                w.push_str(" AS ");
                w.push_str(&quote_ident(a));
            }
        }
    }
}

fn write_select_body(w: &mut SqlWriter, stmt: &SelectStmt, include_tail: bool) {
    let qualify = !stmt.joins.is_empty() || stmt.table_alias.is_some();
    if stmt.items.len() <= 3 {
        w.push_str("SELECT ");
        for (i, item) in stmt.items.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            write_select_item(w, item, qualify);
        }
    } else {
        w.push_str("SELECT\n");
        for (i, item) in stmt.items.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            write_select_item(w, item, qualify);
        }
    }
    if !stmt.table.is_empty() {
        let q = {
            let eff_schema = stmt.schema.as_deref().or(if stmt.is_cte_ref {
                None
            } else {
                w.default_schema.as_deref()
            });
            qualify_table(eff_schema, &stmt.table)
        };
        w.push_str("\nFROM ");
        w.push_str(&q);
        if let Some(alias) = &stmt.table_alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    }

    for j in &stmt.joins {
        let q = qualify_table(
            j.schema.as_deref().or(w.default_schema.as_deref()),
            &j.table,
        );
        w.push_str("\n");
        w.push_str(j.kind.as_sql());
        w.push_str(" ");
        w.push_str(&q);
        if let Some(alias) = &j.alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
        match &j.condition {
            JoinCondition::Using(cols) => {
                w.push_str(" USING (");
                for (i, c) in cols.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    w.push_str(&quote_ident(c));
                }
                w.push_str(")");
            }
            JoinCondition::On(pairs) => {
                w.push_str(" ON ");
                for (i, (lt, lc, rt, rc)) in pairs.iter().enumerate() {
                    if i > 0 {
                        w.push_str(" AND ");
                    }
                    w.push_str(&quote_ident(lt));
                    w.push_str(".");
                    w.push_str(&quote_ident(lc));
                    w.push_str(" = ");
                    w.push_str(&quote_ident(rt));
                    w.push_str(".");
                    w.push_str(&quote_ident(rc));
                }
                if let Some(extra) = &j.extra_filter {
                    w.push_str(" AND ");
                    w.write_expr(extra, 2, true);
                }
            }
        }
    }

    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }

    if !stmt.group_by.is_empty() {
        w.push_str("\nGROUP BY ");
        for (i, g) in stmt.group_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            match g {
                GroupByItem::Expr(e) => w.write_expr(e, 0, qualify),
                GroupByItem::Rollup(exprs) => {
                    w.push_str("ROLLUP (");
                    for (j, e) in exprs.iter().enumerate() {
                        if j > 0 {
                            w.push_str(", ");
                        }
                        w.write_expr(e, 0, qualify);
                    }
                    w.push_str(")");
                }
                GroupByItem::Cube(exprs) => {
                    w.push_str("CUBE (");
                    for (j, e) in exprs.iter().enumerate() {
                        if j > 0 {
                            w.push_str(", ");
                        }
                        w.write_expr(e, 0, qualify);
                    }
                    w.push_str(")");
                }
                GroupByItem::GroupingSets(sets) => {
                    w.push_str("GROUPING SETS (");
                    for (j, set) in sets.iter().enumerate() {
                        if j > 0 {
                            w.push_str(", ");
                        }
                        w.push_str("(");
                        for (k, e) in set.iter().enumerate() {
                            if k > 0 {
                                w.push_str(", ");
                            }
                            w.write_expr(e, 0, qualify);
                        }
                        w.push_str(")");
                    }
                    w.push_str(")");
                }
            }
        }
    }

    if let Some(having) = &stmt.having {
        w.push_str("\nHAVING ");
        w.write_expr(having, 0, qualify);
    }

    if include_tail {
        write_select_tail(w, stmt, qualify);
    }
}

fn write_select_tail(w: &mut SqlWriter, stmt: &SelectStmt, qualify: bool) {
    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, ob) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            if qualify {
                if let Some(t) = &ob.table {
                    w.push_str(&quote_ident(t));
                    w.push_str(".");
                }
            }
            w.push_str(&quote_ident(&ob.column));
            w.push_str(if ob.descending { " DESC" } else { " ASC" });
            if ob.nulls_last {
                w.push_str(" NULLS LAST");
            }
        }
    }

    if let Some(limit) = stmt.limit {
        w.push_str("\nLIMIT ");
        w.push_param(Value::Int8(limit), PgType::Int8);
    }

    if let Some(lock) = &stmt.for_lock {
        w.push_str("\n");
        w.push_str(lock.mode.as_sql());
        if !lock.of_tables.is_empty() {
            w.push_str(" OF ");
            for (i, t) in lock.of_tables.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(t));
            }
        }
        match lock.wait {
            RowLockWait::Wait => {}
            RowLockWait::Nowait => w.push_str(" NOWAIT"),
            RowLockWait::SkipLocked => w.push_str(" SKIP LOCKED"),
        }
    }
}

pub(crate) fn write_select(w: &mut SqlWriter, stmt: &SelectStmt) {
    if let Some(qualify_expr) = &stmt.qualify {
        w.push_str("SELECT *\nFROM (\n");
        write_select_body(w, stmt, false);
        w.push_str("\n) AS \"_q\"\nWHERE ");
        w.write_expr(qualify_expr, 0, false);
        write_select_tail(w, stmt, false);
    } else {
        write_select_body(w, stmt, true);
    }
}

pub fn compile_select(stmt: &SelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_select(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_insert_value(w: &mut SqlWriter, item: &InsertValue) {
    match item {
        InsertValue::Param(val, ty) => w.push_param(val.clone(), ty.clone()),
        InsertValue::Currval {
            schema,
            table,
            column,
        } => {
            let rel = qualify_table(schema.as_deref(), table).replace('\'', "''");
            let col = column.replace('\'', "''");
            w.push_str("currval(pg_get_serial_sequence('");
            w.push_str(&rel);
            w.push_str("', '");
            w.push_str(&col);
            w.push_str("'))");
        }
    }
}

fn write_on_conflict(w: &mut SqlWriter, oc: &crate::ast::OnConflict) {
    w.push_str("\nON CONFLICT");
    if !oc.target_columns.is_empty() {
        w.push_str(" (");
        for (i, col) in oc.target_columns.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(col));
        }
        w.push_str(")");
    }
    match &oc.action {
        OnConflictAction::DoNothing => w.push_str(" DO NOTHING"),
        OnConflictAction::DoUpdate { sets, where_clause } => {
            if sets.len() == 1 {
                let (col, val) = &sets[0];
                w.push_str(" DO UPDATE SET ");
                w.push_str(&quote_ident(col));
                w.push_str(" = ");
                match val {
                    UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
                    UpdateValue::Expr(expr) => w.write_expr(expr, 0, true),
                }
            } else {
                w.push_str(" DO UPDATE SET\n");
                for (i, (col, val)) in sets.iter().enumerate() {
                    if i > 0 {
                        w.push_str(",\n");
                    }
                    w.push_str("  ");
                    w.push_str(&quote_ident(col));
                    w.push_str(" = ");
                    match val {
                        UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
                        UpdateValue::Expr(expr) => w.write_expr(expr, 0, true),
                    }
                }
            }
            if let Some(cond) = where_clause {
                w.push_str("\nWHERE ");
                w.write_expr(cond, 0, true);
            }
        }
        OnConflictAction::DoSelect { lock } => {
            w.requires_pg19 = true;
            w.push_str(" DO SELECT");
            if let Some(lm) = lock {
                w.push_str(" ");
                w.push_str(lm.as_sql());
            }
        }
    }
}

pub fn compile_insert(stmt: &InsertStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.columns.is_empty() {
        w.push_str("\nDEFAULT VALUES");
    } else {
        w.push_str(" (");
        for (i, col) in stmt.columns.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            w.push_str(&quote_ident(col));
        }
        w.push_str(")\nVALUES (");
        for (i, item) in stmt.values.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            write_insert_value(&mut w, item);
        }
        w.push_str(")");
    }

    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(&mut w, oc);
    }

    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_insert_many(stmt: &InsertManyStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("INSERT INTO ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    w.push_str(" (");
    for (i, col) in stmt.columns.iter().enumerate() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&quote_ident(col));
    }

    // PostgreSQL `unnest()` flattens multidimensional arrays and forbids jagged lengths, and
    // server-managed defaults without a SQL expression require literal `DEFAULT` in `VALUES`.
    let has_array_col = stmt
        .column_types
        .iter()
        .any(|t| matches!(t, PgType::Array(_)));
    let has_exprless_mixed_default = stmt
        .column_defaults
        .iter()
        .any(|d| matches!(d, Some((_, None))));
    if has_array_col || has_exprless_mixed_default {
        let row_count = stmt.column_arrays.first().map_or(0, Vec::len);
        w.push_str(")\nVALUES\n");
        for row_idx in 0..row_count {
            if row_idx > 0 {
                w.push_str(",\n");
            }
            w.push_str("  (");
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
                    w.push_str("DEFAULT");
                } else {
                    w.push_param(arr[row_idx].clone(), ty.clone());
                }
            }
            w.push_str(")");
        }
        w.mark_uncacheable();
        if let Some(oc) = &stmt.on_conflict {
            write_on_conflict(&mut w, oc);
        }
        w.write_returning(&stmt.returning);
        return w.finish();
    }

    w.push_str(")\nSELECT ");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        if let Some(Some((_, Some(def_sql)))) = stmt.column_defaults.get(i) {
            w.push_str(&format!("CASE WHEN u.p{i} THEN u.c{i} ELSE {def_sql} END"));
        } else {
            w.push_str(&format!("u.c{i}"));
        }
    }
    w.push_str("\nFROM unnest(");
    let mut unnest_arg_count = 0usize;
    for (i, (ty, arr)) in stmt
        .column_types
        .iter()
        .zip(stmt.column_arrays.iter())
        .enumerate()
    {
        if unnest_arg_count > 0 {
            w.push_str(", ");
        }
        let arr_ty = PgType::Array(Box::new(ty.clone()));
        w.push_param(Value::Array(ty.clone(), arr.clone()), arr_ty);
        unnest_arg_count += 1;

        if let Some(Some((provided, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(", ");
            let mask_vals: Vec<Value> = provided.iter().copied().map(Value::Bool).collect();
            w.push_param(
                Value::Array(PgType::Bool, mask_vals),
                PgType::Array(Box::new(PgType::Bool)),
            );
            unnest_arg_count += 1;
        }
    }
    w.push_str(") WITH ORDINALITY AS u(");
    let mut alias_count = 0usize;
    for i in 0..stmt.columns.len() {
        if alias_count > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("c{i}"));
        alias_count += 1;
        if let Some(Some((_, Some(_)))) = stmt.column_defaults.get(i) {
            w.push_str(&format!(", p{i}"));
            alias_count += 1;
        }
    }
    w.push_str(", ord)\nORDER BY u.ord");
    if let Some(oc) = &stmt.on_conflict {
        write_on_conflict(&mut w, oc);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.sets.len() == 1 {
        let (col, val) = &stmt.sets[0];
        w.push_str("\nSET ");
        w.push_str(&quote_ident(col));
        w.push_str(" = ");
        match val {
            UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
            UpdateValue::Expr(expr) => w.write_expr(expr, 0, false),
        }
    } else {
        w.push_str("\nSET\n");
        for (i, (col, val)) in stmt.sets.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            w.push_str(&quote_ident(col));
            w.push_str(" = ");
            match val {
                UpdateValue::Param(v, ty) => w.push_param(v.clone(), ty.clone()),
                UpdateValue::Expr(expr) => w.write_expr(expr, 0, false),
            }
        }
    }
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish()
}

pub fn compile_merge(stmt: &MergeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.target_schema.clone();
    w.push_str("MERGE INTO ");
    w.push_str(&qualify_table(
        stmt.target_schema.as_deref(),
        &stmt.target_table,
    ));
    w.push_str(" AS t\nUSING ");
    let mut source_is_temp = false;
    match &stmt.source {
        MergeSource::Table {
            schema,
            table,
            is_temp,
        } => {
            source_is_temp = *is_temp;
            let src_schema = if *is_temp {
                Some("pg_temp")
            } else {
                schema.as_deref()
            };
            w.push_str(&qualify_table(src_schema, table));
        }
        MergeSource::Unnest {
            columns,
            column_types,
            column_arrays,
        } => {
            w.push_str("(\n  SELECT ");
            for (i, col) in columns.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str("u.");
                w.push_str(&quote_ident(col));
            }
            w.push_str("\n  FROM unnest(");
            for (i, (ty, arr)) in column_types.iter().zip(column_arrays.iter()).enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                let arr_ty = PgType::Array(Box::new(ty.clone()));
                w.push_param(Value::Array(ty.clone(), arr.clone()), arr_ty);
            }
            w.push_str(") WITH ORDINALITY AS u(");
            for (i, col) in columns.iter().enumerate() {
                if i > 0 {
                    w.push_str(", ");
                }
                w.push_str(&quote_ident(col));
            }
            w.push_str(", ord)\n  ORDER BY u.ord\n)");
        }
        MergeSource::Select(sub) => {
            w.push_str("(\n");
            write_select(&mut w, sub);
            w.push_str("\n)");
        }
    }
    w.push_str(" AS s\nON ");
    for (i, (tcol, scol)) in stmt.on.iter().enumerate() {
        if i > 0 {
            w.push_str(" AND ");
        }
        w.push_str("t.");
        w.push_str(&quote_ident(tcol));
        w.push_str(" = s.");
        w.push_str(&quote_ident(scol));
    }
    if let Some(tf) = &stmt.target_filter {
        w.push_str(" AND (");
        w.write_expr(tf, 0, true);
        w.push_str(")");
    }

    for clause in &stmt.clauses {
        if clause.matched {
            w.push_str("\nWHEN MATCHED THEN\n");
        } else {
            w.push_str("\nWHEN NOT MATCHED THEN\n");
        }
        match &clause.action {
            MergeAction::Update { sets } => {
                if sets.len() == 1 {
                    let (tc, sc) = &sets[0];
                    w.push_str("  UPDATE SET ");
                    w.push_str(&quote_ident(tc));
                    w.push_str(" = s.");
                    w.push_str(&quote_ident(sc));
                } else {
                    w.push_str("  UPDATE SET\n");
                    for (i, (tc, sc)) in sets.iter().enumerate() {
                        if i > 0 {
                            w.push_str(",\n");
                        }
                        w.push_str("    ");
                        w.push_str(&quote_ident(tc));
                        w.push_str(" = s.");
                        w.push_str(&quote_ident(sc));
                    }
                }
            }
            MergeAction::Insert { columns } => {
                w.push_str("  INSERT (");
                for (i, (tc, _)) in columns.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    w.push_str(&quote_ident(tc));
                }
                w.push_str(")\n  VALUES (");
                for (i, (_, sc)) in columns.iter().enumerate() {
                    if i > 0 {
                        w.push_str(", ");
                    }
                    w.push_str("s.");
                    w.push_str(&quote_ident(sc));
                }
                w.push_str(")");
            }
            MergeAction::Delete => w.push_str("  DELETE"),
            MergeAction::DoNothing => w.push_str("  DO NOTHING"),
        }
    }

    if !stmt.returning.is_empty() {
        w.push_str("\nRETURNING ");
        for (i, item) in stmt.returning.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            match item {
                MergeReturningItem::MergeAction => w.push_str("merge_action()"),
                MergeReturningItem::TargetCol(c) => {
                    w.push_str("t.");
                    w.push_str(&quote_ident(c));
                }
                MergeReturningItem::Old(c) => {
                    w.push_str("OLD.");
                    w.push_str(&quote_ident(c));
                }
                MergeReturningItem::New(c) => {
                    w.push_str("NEW.");
                    w.push_str(&quote_ident(c));
                }
            }
        }
    }

    if source_is_temp {
        w.mark_uncacheable();
    }
    w.finish()
}

pub fn compile_explain(query: &CompiledQuery, analyze: bool, buffers: bool) -> CompiledQuery {
    let mut opts = vec!["FORMAT JSON"];
    if analyze {
        opts.push("ANALYZE");
    }
    if buffers {
        opts.push("BUFFERS");
    }
    CompiledQuery {
        sql: format!("EXPLAIN ({})\n{}", opts.join(", "), query.sql),
        shape_hash: 0,
        param_types: query.param_types.clone(),
        params: query.params.clone(),
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: false,
        requires_pg19: query.requires_pg19,
        temp_init_key: None,
        op_tag: query.op_tag.clone(),
        result_formats: Vec::new(),
        statement_timeout_ms: query.statement_timeout_ms,
    }
}

pub fn compile_raw(
    sql: String,
    params: Vec<Value>,
    param_types: Vec<PgType>,
    cache_prepared: bool,
) -> CompiledQuery {
    let shape_hash = if cache_prepared {
        compute_shape_hash(&sql, &param_types)
    } else {
        0
    };
    CompiledQuery {
        sql,
        shape_hash,
        param_types,
        params,
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: cache_prepared,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{BinOp, Expr, LockMode, OnConflict, OrderBy, ReturningItem};

    #[test]
    fn shape_hash_is_invariant_across_bind_values() {
        let mk = |id: i64| {
            compile_select(&SelectStmt {
                schema: Some("public".into()),
                table: "users".into(),
                table_alias: None,
                is_cte_ref: false,
                items: vec![
                    SelectItem::Column(SelectColumn {
                        table: None,
                        name: "id".into(),
                    }),
                    SelectItem::Column(SelectColumn {
                        table: None,
                        name: "email".into(),
                    }),
                ],
                joins: vec![],
                filter: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: None,
                        name: "id".into(),
                    }),
                    op: BinOp::Eq,
                    right: Box::new(Expr::Param {
                        value: Value::Int8(id),
                        pg_type: PgType::Int8,
                    }),
                }),
                group_by: vec![],
                having: None,
                qualify: None,
                order_by: vec![OrderBy {
                    table: None,
                    column: "id".into(),
                    descending: false,
                    nulls_last: false,
                }],
                limit: Some(10),
                for_lock: None,
                tag: None,
            })
        };

        let q1 = mk(1);
        let q2 = mk(999);
        assert_eq!(q1.sql, q2.sql);
        assert_eq!(q1.shape_hash, q2.shape_hash);
    }

    #[test]
    fn emits_pg18_returning_old_new_and_pg19_on_conflict_do_select() {
        let q = compile_insert(&InsertStmt {
            schema: None,
            table: "tags".into(),
            columns: vec!["name".into()],
            values: vec![InsertValue::Param(Value::Text("rust".into()), PgType::Text)],
            on_conflict: Some(OnConflict {
                target_columns: vec!["name".into()],
                action: OnConflictAction::DoSelect {
                    lock: Some(LockMode::ForUpdate),
                },
            }),
            returning: vec![
                ReturningItem::Old("id".into()),
                ReturningItem::New("id".into()),
                ReturningItem::Column("name".into()),
            ],
            tag: Some("tags.get_or_create".into()),
        });
        assert!(q.requires_pg19);
        assert_eq!(
            q.sql,
            "INSERT INTO \"tags\" (\"name\")\nVALUES ($1)\nON CONFLICT (\"name\") DO SELECT FOR UPDATE\nRETURNING OLD.\"id\", NEW.\"id\", \"name\"\n/* op:tags.get_or_create */"
        );
    }

    #[test]
    fn is_not_distinct_from_keeps_constant_shape_for_null_and_non_null() {
        let mk = |val: Value| {
            compile_select(&SelectStmt {
                schema: None,
                table: "users".into(),
                table_alias: None,
                is_cte_ref: false,
                items: vec![SelectItem::Column(SelectColumn {
                    table: None,
                    name: "id".into(),
                })],
                joins: vec![],
                filter: Some(Expr::Binary {
                    left: Box::new(Expr::Column {
                        table: None,
                        name: "deleted_at".into(),
                    }),
                    op: BinOp::IsNotDistinctFrom,
                    right: Box::new(Expr::Param {
                        value: val,
                        pg_type: PgType::Text,
                    }),
                }),
                group_by: vec![],
                having: None,
                qualify: None,
                order_by: vec![],
                limit: None,
                for_lock: None,
                tag: None,
            })
        };
        let q_null = mk(Value::Null);
        let q_val = mk(Value::Text("2026-01-01".into()));
        assert_eq!(q_null.sql, q_val.sql);
        assert_eq!(q_null.shape_hash, q_val.shape_hash);
        assert!(q_null
            .sql
            .contains("\"deleted_at\" IS NOT DISTINCT FROM $1"));
        assert!(q_null.is_safe_to_cache_prepared);
    }

    #[test]
    fn in_any_and_unnest_have_constant_shape_for_any_batch_size() {
        let batch1 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![vec![Value::Int8(1)], vec![Value::Text("a".into())]],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![ReturningItem::Column("id".into())],
            tag: None,
        });
        let batch2 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![
                vec![Value::Int8(1), Value::Int8(2)],
                vec![Value::Text("a".into()), Value::Text("b".into())],
            ],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![ReturningItem::Column("id".into())],
            tag: None,
        });
        assert_eq!(batch1.sql, batch2.sql);
        assert_eq!(batch1.shape_hash, batch2.shape_hash);
    }

    #[test]
    fn insert_many_with_array_column_uses_values_fallback() {
        let q = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "items".into(),
            columns: vec!["name".into(), "tags".into()],
            column_types: vec![PgType::Text, PgType::Array(Box::new(PgType::Text))],
            column_arrays: vec![
                vec![Value::Text("a".into()), Value::Text("b".into())],
                vec![
                    Value::Array(PgType::Text, vec![]),
                    Value::Array(PgType::Text, vec![Value::Text("x".into()), Value::Null]),
                ],
            ],
            column_defaults: vec![],
            on_conflict: None,
            returning: vec![],
            tag: None,
        });
        assert!(q.sql.contains("VALUES\n  ($1, $2),\n  ($3, $4)"));
        assert!(!q.sql.contains("unnest("));
        assert!(!q.is_safe_to_cache_prepared);
    }
}
