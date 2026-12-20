//! UPDATE, DELETE, and MERGE SQL emitters.

use crate::ast::{
    DeleteStmt, FromTable, MergeAction, MergeClause, MergeReturningItem, MergeSource, MergeStmt,
    MergeValue, TruncateStmt, UpdateStmt,
};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::insert::{
    write_columnar_unnest, write_columnar_values, ColumnarMode, ColumnarSource,
};
use crate::emit::write_select;
use crate::writer::{CompiledQuery, SqlWriter};

pub(crate) fn write_from_tables(w: &mut SqlWriter, kw: &str, tables: &[FromTable]) {
    if tables.is_empty() {
        return;
    }
    w.push_str(kw);
    w.write_sep(tables, ", ", |w, t| {
        if let Some(u) = &t.unnest {
            crate::emit::select::write_unnest_table(w, u);
            return;
        }
        let eff_schema = t.schema.as_deref().or(if t.is_cte_ref {
            None
        } else {
            w.default_schema.as_deref()
        });
        w.push_str(&qualify_table(eff_schema, &t.table));
        if let Some(alias) = &t.alias {
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
    });
}

pub(crate) fn write_update(w: &mut SqlWriter, stmt: &UpdateStmt) {
    let qualify = !stmt.from.is_empty() || stmt.table_alias.is_some();
    w.push_str("UPDATE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(alias) = &stmt.table_alias {
        w.push_str(" AS ");
        w.push_str(&quote_ident(alias));
    }
    w.write_assignments("\nSET", "  ", &stmt.sets, qualify);
    write_from_tables(w, "\nFROM ", &stmt.from);
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }
    w.write_returning(&stmt.returning, qualify);
}

pub fn compile_update(stmt: &UpdateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_update(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_delete(w: &mut SqlWriter, stmt: &DeleteStmt) {
    let qualify = !stmt.using.is_empty() || stmt.table_alias.is_some();
    w.push_str("DELETE FROM ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
    if let Some(alias) = &stmt.table_alias {
        w.push_str(" AS ");
        w.push_str(&quote_ident(alias));
    }
    write_from_tables(w, "\nUSING ", &stmt.using);
    if let Some(filter) = &stmt.filter {
        w.push_str("\nWHERE ");
        w.write_expr(filter, 0, qualify);
    }
    w.write_returning(&stmt.returning, qualify);
}

pub fn compile_delete(stmt: &DeleteStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_delete(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_truncate(w: &mut SqlWriter, stmt: &TruncateStmt) {
    w.push_str("TRUNCATE TABLE ");
    w.push_str(&qualify_table(stmt.schema.as_deref(), &stmt.table));
}

pub fn compile_truncate(stmt: &TruncateStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    w.default_schema = stmt.schema.clone();
    write_truncate(&mut w, stmt);
    w.finish()
}

pub(crate) fn write_merge_source(w: &mut SqlWriter, source: &MergeSource) -> bool {
    match source {
        MergeSource::Table {
            schema,
            table,
            is_temp,
        } => {
            let src_schema = if *is_temp {
                Some("pg_temp")
            } else {
                schema.as_deref()
            };
            w.push_str(&qualify_table(src_schema, table));
            *is_temp
        }
        MergeSource::Unnest {
            columns,
            column_types,
            column_arrays,
            column_defaults,
            ..
        } => {
            let src = ColumnarSource {
                columns,
                column_types,
                column_arrays,
                column_defaults,
            };
            if src.needs_values() {
                write_columnar_values(w, src, ColumnarMode::MergeSource);
                return true;
            }
            write_columnar_unnest(w, src, ColumnarMode::MergeSource);
            false
        }
        MergeSource::Cte(name) => {
            w.push_str(&quote_ident(name));
            false
        }
        MergeSource::Select(sub) => {
            w.push_str("(\n");
            write_select(w, sub);
            w.push_str("\n)");
            false
        }
    }
}

fn write_merge_value(w: &mut SqlWriter, val: &MergeValue) {
    match val {
        MergeValue::SourceCol(sc) => {
            w.push_str("s.");
            w.push_str(&quote_ident(sc));
        }
        MergeValue::Expr(expr) => w.write_expr(expr, 0, true),
    }
}

fn write_merge_clause(w: &mut SqlWriter, clause: &MergeClause) {
    w.push_str("\n");
    w.push_str(clause.kind.as_sql());
    if let Some(cond) = &clause.condition {
        w.push_str(" AND ");
        w.write_expr(cond, 2, true);
    }
    w.push_str(" THEN\n");
    match &clause.action {
        MergeAction::Update { sets } => {
            w.write_assignments_with("  UPDATE SET", "    ", sets, |w, (tc, val)| {
                w.push_str(&quote_ident(tc));
                w.push_str(" = ");
                write_merge_value(w, val);
            });
        }
        MergeAction::Insert { columns } => {
            w.push_str("  INSERT (");
            w.write_sep(columns, ", ", |w, (tc, _)| w.push_str(&quote_ident(tc)));
            w.push_str(")\n  VALUES (");
            w.write_sep(columns, ", ", |w, (_, val)| write_merge_value(w, val));
            w.push_str(")");
        }
        MergeAction::Delete => w.push_str("  DELETE"),
        MergeAction::DoNothing => w.push_str("  DO NOTHING"),
    }
}

fn write_merge_returning_item(w: &mut SqlWriter, item: &MergeReturningItem) {
    match item {
        MergeReturningItem::MergeAction => w.push_str("merge_action()"),
        MergeReturningItem::TargetCol(c) => {
            w.push_str("t.");
            w.push_str(&quote_ident(c));
        }
        MergeReturningItem::SourceCol(c) => {
            w.push_str("s.");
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
        MergeReturningItem::Expr { expr, alias } => {
            w.write_expr(expr, 0, true);
            if let Some(a) = alias {
                w.push_as_alias(a);
            }
        }
        MergeReturningItem::Aliased { item, alias } => {
            write_merge_returning_base(w, item);
            w.push_as_alias(alias);
        }
    }
}

fn write_merge_returning_base(w: &mut SqlWriter, item: &MergeReturningItem) {
    match item {
        MergeReturningItem::Expr { expr, .. } => w.write_expr(expr, 0, true),
        MergeReturningItem::Aliased { item, .. } => write_merge_returning_base(w, item),
        other => write_merge_returning_item(w, other),
    }
}

fn write_merge_returning(w: &mut SqlWriter, returning: &[MergeReturningItem]) {
    w.write_returning_sep(returning, true, write_merge_returning_item);
}

pub(crate) fn write_merge(w: &mut SqlWriter, stmt: &MergeStmt) {
    let prev_schema = w.replace_default_schema(stmt.target_schema.clone());
    let prev_aliases = std::mem::take(&mut w.table_aliases);
    w.push_str("MERGE INTO ");
    w.push_str(&qualify_table(
        stmt.target_schema.as_deref(),
        &stmt.target_table,
    ));
    w.push_str(" AS t\nUSING ");
    let uncacheable = write_merge_source(w, &stmt.source);
    w.push_str(" AS s\nON ");
    if stmt.on_never {
        w.push_str("FALSE");
    } else {
        w.write_sep(&stmt.on, " AND ", |w, (tcol, scol)| {
            w.push_str("t.");
            w.push_str(&quote_ident(tcol));
            w.push_str(" = s.");
            w.push_str(&quote_ident(scol));
        });
    }
    let source_table: Option<&str> = match &stmt.source {
        MergeSource::Table { table, .. } => Some(table.as_str()),
        MergeSource::Cte(name) => Some(name.as_str()),
        MergeSource::Unnest { table, .. } => table.as_deref(),
        MergeSource::Select(sub) => sub.table_alias.as_deref().or(Some(sub.table.as_str())),
    };
    w.table_aliases.push((stmt.target_table.clone(), "t"));
    if let Some(src_tbl) = source_table.filter(|&s| s != stmt.target_table) {
        w.table_aliases.push((src_tbl.to_owned(), "s"));
    }
    if let Some(tf) = &stmt.target_filter {
        w.push_str(" AND (");
        w.write_expr(tf, 0, true);
        w.push_str(")");
    }
    for clause in &stmt.clauses {
        write_merge_clause(w, clause);
    }
    write_merge_returning(w, &stmt.returning);
    if uncacheable {
        w.mark_uncacheable();
    }
    w.table_aliases = prev_aliases;
    w.default_schema = prev_schema;
}

pub fn compile_merge(stmt: &MergeStmt) -> CompiledQuery {
    let mut w = SqlWriter::new(stmt.tag.as_deref());
    write_merge(&mut w, stmt);
    w.finish()
}

pub fn compile_explain(query: &CompiledQuery, analyze: bool, buffers: bool) -> CompiledQuery {
    compile_explain_opts(query, analyze, buffers, false)
}

pub fn compile_explain_opts(
    query: &CompiledQuery,
    analyze: bool,
    buffers: bool,
    generic_plan: bool,
) -> CompiledQuery {
    let mut opts = vec!["FORMAT JSON"];
    if analyze {
        opts.push("ANALYZE");
    }
    if buffers {
        opts.push("BUFFERS");
    }
    if generic_plan {
        opts.push("GENERIC_PLAN");
    }
    let (param_types, params) = if generic_plan {
        (Vec::new(), Vec::new())
    } else {
        (query.param_types.clone(), query.params.clone())
    };
    let mut out = CompiledQuery::new(
        format!("EXPLAIN ({})\n{}", opts.join(", "), query.sql),
        0,
        param_types,
        params,
        false,
    );
    out.requires_pg19 = query.requires_pg19;
    out.op_tag = query.op_tag.clone();
    out.statement_timeout_ms = query.statement_timeout_ms;
    out
}

/// PostgreSQL table lock mode for `LOCK TABLE ... IN <mode> MODE`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TableLockMode {
    AccessShare,
    RowShare,
    RowExclusive,
    ShareUpdateExclusive,
    Share,
    ShareRowExclusive,
    Exclusive,
    AccessExclusive,
}

impl TableLockMode {
    pub const fn as_sql(self) -> &'static str {
        match self {
            Self::AccessShare => "ACCESS SHARE",
            Self::RowShare => "ROW SHARE",
            Self::RowExclusive => "ROW EXCLUSIVE",
            Self::ShareUpdateExclusive => "SHARE UPDATE EXCLUSIVE",
            Self::Share => "SHARE",
            Self::ShareRowExclusive => "SHARE ROW EXCLUSIVE",
            Self::Exclusive => "EXCLUSIVE",
            Self::AccessExclusive => "ACCESS EXCLUSIVE",
        }
    }
}

impl std::str::FromStr for TableLockMode {
    type Err = crate::CompileError;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        match s {
            "access_share" => Ok(Self::AccessShare),
            "row_share" => Ok(Self::RowShare),
            "row_exclusive" => Ok(Self::RowExclusive),
            "share_update_exclusive" => Ok(Self::ShareUpdateExclusive),
            "share" => Ok(Self::Share),
            "share_row_exclusive" => Ok(Self::ShareRowExclusive),
            "exclusive" => Ok(Self::Exclusive),
            "access_exclusive" => Ok(Self::AccessExclusive),
            other => Err(crate::CompileError::InvalidTableLockMode {
                raw: other.to_string(),
            }),
        }
    }
}

/// Compile a deterministic `LOCK TABLE ... IN <MODE> MODE [NOWAIT]` statement.
/// Tables are sorted by `(schema, table)` and deduplicated to prevent AB-BA lock-order deadlocks.
pub fn compile_lock_table(
    tables: &[(Option<String>, String)],
    mode: TableLockMode,
    nowait: bool,
) -> Result<CompiledQuery, crate::CompileError> {
    if tables.is_empty() {
        return Err(crate::CompileError::EmptyLockTables);
    }
    let mut sorted: Vec<(Option<&str>, &str)> = tables
        .iter()
        .map(|(s, t)| (s.as_deref(), t.as_str()))
        .collect();
    sorted.sort_unstable_by(|a, b| a.0.unwrap_or("").cmp(b.0.unwrap_or("")).then(a.1.cmp(b.1)));
    sorted.dedup();
    let targets = sorted
        .into_iter()
        .map(|(s, t)| qualify_table(s, t))
        .collect::<Vec<_>>()
        .join(", ");
    let nw = if nowait { " NOWAIT" } else { "" };
    let sql = format!("LOCK TABLE {targets} IN {} MODE{nw}", mode.as_sql());
    let shape_hash = crate::writer::compute_shape_hash(&sql, &[]);
    Ok(CompiledQuery::new(
        sql,
        shape_hash,
        Vec::new(),
        Vec::new(),
        false,
    ))
}

#[cfg(test)]
mod lock_table_tests {
    use super::{compile_lock_table, TableLockMode};

    #[test]
    fn emits_all_table_lock_modes_deterministically() {
        let modes = [
            ("access_share", "ACCESS SHARE"),
            ("row_share", "ROW SHARE"),
            ("row_exclusive", "ROW EXCLUSIVE"),
            ("share_update_exclusive", "SHARE UPDATE EXCLUSIVE"),
            ("share", "SHARE"),
            ("share_row_exclusive", "SHARE ROW EXCLUSIVE"),
            ("exclusive", "EXCLUSIVE"),
            ("access_exclusive", "ACCESS EXCLUSIVE"),
        ];
        for (raw, expected) in modes {
            let mode: TableLockMode = raw.parse().unwrap();
            let q = compile_lock_table(
                &[
                    (Some("ops".into()), "room".into()),
                    (Some("desk".into()), "booking".into()),
                    (Some("desk".into()), "booking".into()),
                ],
                mode,
                false,
            )
            .unwrap();
            assert_eq!(
                q.sql,
                format!("LOCK TABLE desk.booking, ops.room IN {expected} MODE")
            );
            assert!(!q.is_safe_to_cache_prepared);
        }
        let nw = compile_lock_table(
            &[(None, "order".into())],
            TableLockMode::ShareRowExclusive,
            true,
        )
        .unwrap();
        assert_eq!(
            nw.sql,
            "LOCK TABLE \"order\" IN SHARE ROW EXCLUSIVE MODE NOWAIT"
        );
        assert!(compile_lock_table(&[], TableLockMode::Share, false).is_err());
        assert!("bogus".parse::<TableLockMode>().is_err());
    }

    #[test]
    fn merge_unnest_emits_mixed_omission_column_defaults() {
        use super::compile_merge;
        use crate::ast::{
            MergeAction, MergeClause, MergeMatchKind, MergeSource, MergeStmt, MergeValue,
        };
        use pgdorm_ir::{PgType, Value};

        let q = compile_merge(&MergeStmt {
            target_schema: Some("dorm".into()),
            target_table: "room".into(),
            source: MergeSource::Unnest {
                table: Some("room".into()),
                columns: vec!["room_id".into(), "status".into()],
                column_types: vec![PgType::Int8, PgType::Text],
                column_arrays: vec![
                    vec![Value::Int8(1), Value::Int8(2)],
                    vec![Value::Text("vip".into()), Value::Null],
                ],
                column_defaults: vec![None, Some((vec![true, false], Some("'std'::text".into())))],
            },
            on: vec![("room_id".into(), "room_id".into())],
            on_never: false,
            target_filter: None,
            clauses: vec![MergeClause {
                kind: MergeMatchKind::NotMatchedByTarget,
                condition: None,
                action: MergeAction::Insert {
                    columns: vec![
                        ("room_id".into(), MergeValue::SourceCol("room_id".into())),
                        ("status".into(), MergeValue::SourceCol("status".into())),
                    ],
                },
            }],
            returning: vec![],
            tag: None,
        });
        assert!(
            q.sql
                .contains("CASE WHEN u.p1 THEN u.c1 ELSE ('std'::text) END AS status"),
            "unexpected sql:\n{}",
            q.sql
        );
        assert!(q.is_safe_to_cache_prepared);

        let q_vals = compile_merge(&MergeStmt {
            target_schema: Some("dorm".into()),
            target_table: "room".into(),
            source: MergeSource::Unnest {
                table: Some("room".into()),
                columns: vec!["room_id".into(), "tags".into(), "status".into()],
                column_types: vec![
                    PgType::Int8,
                    PgType::Array(Box::new(PgType::Text)),
                    PgType::Text,
                ],
                column_arrays: vec![
                    vec![Value::Int8(1), Value::Int8(2)],
                    vec![
                        Value::Array(PgType::Text, vec![]),
                        Value::Array(PgType::Text, vec![]),
                    ],
                    vec![Value::Text("vip".into()), Value::Null],
                ],
                column_defaults: vec![
                    None,
                    None,
                    Some((vec![true, false], Some("'std'::text".into()))),
                ],
            },
            on: vec![("room_id".into(), "room_id".into())],
            on_never: false,
            target_filter: None,
            clauses: vec![],
            returning: vec![],
            tag: None,
        });
        assert!(
            q_vals.sql.contains("('std'::text)::TEXT"),
            "unexpected sql:\n{}",
            q_vals.sql
        );
        assert!(!q_vals.is_safe_to_cache_prepared);
    }
}
