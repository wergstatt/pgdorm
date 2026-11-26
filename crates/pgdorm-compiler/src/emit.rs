//! Canonical PostgreSQL SQL emitter with multi-line formatting and structural `ShapeHash`.

use std::hash::{Hash, Hasher};

use ahash::AHasher;
use pgdorm_ir::{PgType, Value};

use crate::ast::{
    DeleteStmt, Expr, InsertManyStmt, InsertStmt, InsertValue, JoinCondition, MergeAction,
    MergeReturningItem, MergeStmt, OnConflictAction, ReturningItem, SelectColumn, SelectStmt,
    UpdateStmt,
};
use crate::ddl::{qualify_table, quote_ident};

/// Deterministic compiled PostgreSQL statement ready for binary wire execution.
#[derive(Debug, Clone)]
pub struct CompiledQuery {
    pub sql: String,
    pub shape_hash: u64,
    pub param_types: Vec<PgType>,
    pub params: Vec<Value>,
    pub is_safe_to_cache_prepared: bool,
    /// When `true`, requires PostgreSQL 19+ (`server_version_num >= 190_000`).
    pub requires_pg19: bool,
    /// Optional per-connection temp table init key: skipped on warm connections once initialized!
    pub temp_init_key: Option<String>,
}

struct SqlWriter {
    sql: String,
    tag: Option<String>,
    param_types: Vec<PgType>,
    params: Vec<Value>,
    itoa_buf: itoa::Buffer,
    requires_pg19: bool,
}

impl SqlWriter {
    fn new(tag: Option<&str>) -> Self {
        Self {
            sql: String::with_capacity(256),
            tag: tag.map(|t| t.replace("*/", "")),
            param_types: Vec::new(),
            params: Vec::new(),
            itoa_buf: itoa::Buffer::new(),
            requires_pg19: false,
        }
    }

    fn push_str(&mut self, s: &str) {
        self.sql.push_str(s);
    }

    fn push_param(&mut self, value: Value, pg_type: PgType) {
        self.params.push(value);
        self.param_types.push(pg_type);
        self.sql.push('$');
        self.sql.push_str(self.itoa_buf.format(self.params.len()));
    }

    fn write_returning(&mut self, returning: &[ReturningItem]) {
        if returning.is_empty() {
            return;
        }
        self.push_str("\nRETURNING ");
        for (i, item) in returning.iter().enumerate() {
            if i > 0 {
                self.push_str(", ");
            }
            match item {
                ReturningItem::Column(c) => self.sql.push_str(&quote_ident(c)),
                ReturningItem::Old(c) => {
                    self.push_str("OLD.");
                    self.sql.push_str(&quote_ident(c));
                }
                ReturningItem::New(c) => {
                    self.push_str("NEW.");
                    self.sql.push_str(&quote_ident(c));
                }
            }
        }
    }

    fn write_expr(&mut self, expr: &Expr, parent_prec: u8, qualify_tables: bool) {
        match expr {
            Expr::Column { table, name } => {
                if qualify_tables {
                    if let Some(t) = table {
                        self.sql.push_str(&quote_ident(t));
                        self.sql.push('.');
                    }
                }
                self.sql.push_str(&quote_ident(name));
            }
            Expr::Param { value, pg_type } => self.push_param(value.clone(), pg_type.clone()),
            Expr::Binary { left, op, right } => {
                let prec = op.precedence();
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(left, prec, qualify_tables);
                self.sql.push(' ');
                self.sql.push_str(op.as_sql());
                self.sql.push(' ');
                self.write_expr(right, prec + 1, qualify_tables);
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::EqAny {
                expr,
                elem_type,
                values,
            } => {
                let prec = 3;
                let need_parens = prec < parent_prec;
                if need_parens {
                    self.sql.push('(');
                }
                self.write_expr(expr, prec, qualify_tables);
                self.sql.push_str(" = ANY(");
                let arr_ty = PgType::Array(Box::new(elem_type.clone()));
                self.push_param(Value::Array(elem_type.clone(), values.clone()), arr_ty);
                self.sql.push(')');
                if need_parens {
                    self.sql.push(')');
                }
            }
            Expr::IsNull(inner) => {
                self.write_expr(inner, 4, qualify_tables);
                self.sql.push_str(" IS NULL");
            }
            Expr::IsNotNull(inner) => {
                self.write_expr(inner, 4, qualify_tables);
                self.sql.push_str(" IS NOT NULL");
            }
            Expr::Not(inner) => {
                self.sql.push_str("NOT (");
                self.write_expr(inner, 0, qualify_tables);
                self.sql.push(')');
            }
        }
    }

    fn finish(mut self, is_safe_to_cache_prepared: bool) -> CompiledQuery {
        // Place `/* op:... */` at the end so PostgreSQL's `pg_stat_statements` preserves it
        // (leading comments before the first SQL token are stripped by PG's parser location).
        if let Some(tag) = &self.tag {
            self.sql.push_str("\n\n/* op:");
            self.sql.push_str(tag);
            self.sql.push_str(" */");
        }
        let mut hasher = AHasher::default();
        self.sql.hash(&mut hasher);
        for ty in &self.param_types {
            ty.pg_oid().hash(&mut hasher);
        }
        let shape_hash = hasher.finish();
        CompiledQuery {
            sql: self.sql,
            shape_hash,
            param_types: self.param_types,
            params: self.params,
            is_safe_to_cache_prepared,
            requires_pg19: self.requires_pg19,
            temp_init_key: None,
        }
    }
}

fn write_select_col(w: &mut SqlWriter, col: &SelectColumn, qualify: bool) {
    if qualify {
        if let Some(t) = &col.table {
            w.push_str(&quote_ident(t));
            w.push_str(".");
        }
    }
    w.push_str(&quote_ident(&col.name));
}

/// Compile a `SELECT` AST (with optional `JOIN ... USING` / `ON`) into canonical PG SQL.
pub fn compile_select(stmt: &SelectStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    let has_joins = !stmt.joins.is_empty();
    if stmt.columns.len() <= 3 {
        w.push_str("SELECT ");
        for (i, col) in stmt.columns.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            write_select_col(&mut w, col, has_joins);
        }
    } else {
        w.push_str("SELECT\n");
        for (i, col) in stmt.columns.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            write_select_col(&mut w, col, has_joins);
        }
    }
    w.push_str("\nFROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));

    for j in &stmt.joins {
        w.push_str("\n");
        w.push_str(j.kind.as_sql());
        w.push_str(" ");
        w.push_str(&qualify_table(j.schema.as_deref(), &j.table));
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
            }
        }
    }

    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, has_joins);
    }

    if !stmt.order_by.is_empty() {
        w.push_str("\nORDER BY ");
        for (i, ob) in stmt.order_by.iter().enumerate() {
            if i > 0 {
                w.push_str(", ");
            }
            if has_joins {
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

    w.finish(true)
}

/// Compile a single-row `INSERT ... [ON CONFLICT ...] RETURNING ...` into canonical PG SQL.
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
            match item {
                InsertValue::Param(val, ty) => w.push_param(val.clone(), ty.clone()),
                InsertValue::SqlExpr(sql) => w.push_str(sql),
            }
        }
        w.push_str(")");
    }

    if let Some(oc) = &stmt.on_conflict {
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
        match oc.action {
            OnConflictAction::DoNothing => w.push_str(" DO NOTHING"),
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

    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile a multi-row bulk `INSERT` via PostgreSQL `UNNEST(...) WITH ORDINALITY`.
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
    w.push_str(")\nSELECT ");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("u.c{i}"));
    }
    w.push_str("\nFROM unnest(");
    for (i, (ty, arr)) in stmt
        .column_types
        .iter()
        .zip(stmt.column_arrays.iter())
        .enumerate()
    {
        if i > 0 {
            w.push_str(", ");
        }
        let arr_ty = PgType::Array(Box::new(ty.clone()));
        w.push_param(Value::Array(ty.clone(), arr.clone()), arr_ty);
    }
    w.push_str(") WITH ORDINALITY AS u(");
    for i in 0..stmt.columns.len() {
        if i > 0 {
            w.push_str(", ");
        }
        w.push_str(&format!("c{i}"));
    }
    w.push_str(", ord)\nORDER BY u.ord");
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile an `UPDATE ... SET ... WHERE ... RETURNING ...` statement.
pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if stmt.sets.len() == 1 {
        let (col, val, ty) = &stmt.sets[0];
        w.push_str("\nSET ");
        w.push_str(&quote_ident(col));
        w.push_str(" = ");
        w.push_param(val.clone(), ty.clone());
    } else {
        w.push_str("\nSET\n");
        for (i, (col, val, ty)) in stmt.sets.iter().enumerate() {
            if i > 0 {
                w.push_str(",\n");
            }
            w.push_str("  ");
            w.push_str(&quote_ident(col));
            w.push_str(" = ");
            w.push_param(val.clone(), ty.clone());
        }
    }
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile a `DELETE FROM ... WHERE ... RETURNING ...` statement.
pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, false);
    }
    w.write_returning(&stmt.returning);
    w.finish(true)
}

/// Compile a PostgreSQL 17/18 `MERGE INTO ... USING ... ON ... WHEN ... RETURNING ...`.
pub fn compile_merge(stmt: &MergeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.push_str("MERGE INTO ");
    w.push_str(&qualify_table(
        stmt.target_schema.as_deref(),
        &stmt.target_table,
    ));
    w.push_str(" AS t\nUSING ");
    let src_schema = if stmt.source_is_temp {
        Some("pg_temp")
    } else {
        stmt.source_schema.as_deref()
    };
    w.push_str(&qualify_table(src_schema, &stmt.source_table));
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

    // Do not cache prepared statement for temp-table MERGEs if temp table may be dropped/recreated
    w.finish(!stmt.source_is_temp)
}

/// Wrap any `CompiledQuery` in `EXPLAIN (FORMAT JSON[, ANALYZE][, BUFFERS]) ...`.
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
        is_safe_to_cache_prepared: false,
        requires_pg19: query.requires_pg19,
        temp_init_key: None,
    }
}

/// Compile a raw (e.g. PEP 750 `t"..."` template) parameterized SQL query with a `ShapeHash`.
pub fn compile_raw(
    sql: String,
    params: Vec<Value>,
    param_types: Vec<PgType>,
    cache_prepared: bool,
) -> CompiledQuery {
    let shape_hash = if cache_prepared {
        let mut hasher = AHasher::default();
        sql.hash(&mut hasher);
        for ty in &param_types {
            ty.pg_oid().hash(&mut hasher);
        }
        hasher.finish()
    } else {
        0
    };
    CompiledQuery {
        sql,
        shape_hash,
        param_types,
        params,
        is_safe_to_cache_prepared: cache_prepared,
        requires_pg19: false,
        temp_init_key: None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ast::{BinOp, LockMode, OnConflict, OrderBy};

    #[test]
    fn shape_hash_is_invariant_across_bind_values() {
        let mk = |id: i64| {
            compile_select(&SelectStmt {
                schema: Some("public".into()),
                table: "users".into(),
                columns: vec![
                    SelectColumn {
                        table: None,
                        name: "id".into(),
                    },
                    SelectColumn {
                        table: None,
                        name: "email".into(),
                    },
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
                order_by: vec![OrderBy {
                    table: None,
                    column: "id".into(),
                    descending: false,
                    nulls_last: false,
                }],
                limit: Some(10),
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
            "INSERT INTO \"tags\" (\"name\")\nVALUES ($1)\nON CONFLICT (\"name\") DO SELECT FOR UPDATE\nRETURNING OLD.\"id\", NEW.\"id\", \"name\"\n\n/* op:tags.get_or_create */"
        );
    }

    #[test]
    fn in_any_and_unnest_have_constant_shape_for_any_batch_size() {
        let batch1 = compile_insert_many(&InsertManyStmt {
            schema: None,
            table: "posts".into(),
            columns: vec!["author_id".into(), "title".into()],
            column_types: vec![PgType::Int8, PgType::Text],
            column_arrays: vec![vec![Value::Int8(1)], vec![Value::Text("a".into())]],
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
            returning: vec![ReturningItem::Column("id".into())],
            tag: None,
        });
        assert_eq!(batch1.sql, batch2.sql);
        assert_eq!(batch1.shape_hash, batch2.shape_hash);
    }
}
