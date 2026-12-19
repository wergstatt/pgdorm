//! SQL writers for DML-specific `CustomCte` and `CustomFrom` probe sources.

use pgdorm_ir::{PgType, Value};

use crate::ast::Expr;
use crate::ast::InsertManyStmt;
use crate::compose::write_query_ast;
use crate::coverage::probe_select::{strip_locks_in_ast, CustomCte, CustomFrom};
use crate::ddl::{qualify_table, quote_ident};
use crate::emit::{write_insert_value, write_merge_source};
use crate::writer::SqlWriter;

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
        CustomCte::NullsNotDistinctCheck {
            name,
            schema,
            table,
            target_columns,
        } => write_nulls_not_distinct_cte(w, name, schema.as_deref(), table, target_columns),
        CustomCte::DupDetect {
            name,
            src_name,
            target_columns,
            nnd_cte,
        } => write_dup_detect_cte(w, name, src_name, target_columns, nnd_cte.as_deref()),
        CustomCte::MergeSourceCte {
            name,
            source,
            include_marker,
        } => {
            w.push_str(name);
            w.push_str(if *include_marker {
                " AS (\n  SELECT true AS _cov_sp, _ms.* FROM "
            } else {
                " AS (\n  SELECT * FROM "
            });
            let _ = write_merge_source(w, source);
            w.push_str(" AS _ms\n)");
        }
    }
}

fn write_nulls_not_distinct_cte(
    w: &mut SqlWriter,
    name: &str,
    schema: Option<&str>,
    table: &str,
    target_columns: &[String],
) {
    let mut sorted_cols = target_columns.to_vec();
    sorted_cols.sort();
    let col_vals: Vec<Value> = sorted_cols.into_iter().map(Value::Text).collect();
    let qualified = qualify_table(schema, table);
    w.push_str(name);
    w.push_str(" AS (\n  SELECT EXISTS (\n    SELECT 1\n    FROM pg_catalog.pg_index AS _ix\n    WHERE _ix.indrelid = pg_catalog.to_regclass(");
    w.push_param(Value::Text(qualified), PgType::Text);
    w.push_str(")\n      AND _ix.indisunique\n      AND _ix.indnullsnotdistinct\n      AND _ix.indisvalid\n      AND (\n        SELECT array_agg(_a.attname::text ORDER BY _a.attname::text)\n        FROM unnest(_ix.indkey::int2[]) WITH ORDINALITY AS _u(attnum, ord)\n        JOIN pg_catalog.pg_attribute AS _a\n          ON _a.attrelid = _ix.indrelid AND _a.attnum = _u.attnum\n        WHERE _u.ord <= _ix.indnkeyatts\n      ) = ");
    w.push_array_bind(Value::Array(PgType::Text, col_vals), &PgType::Text, None);
    w.push_str("\n  ) AS nnd\n)");
}

fn write_dup_detect_cte(
    w: &mut SqlWriter,
    name: &str,
    src_name: &str,
    target_columns: &[String],
    nnd_cte: Option<&str>,
) {
    w.push_str(name);
    w.push_str(" AS (\n  SELECT s.*, (");
    if nnd_cte.is_some() {
        w.push_str("(_nnd.nnd OR (");
    }
    w.write_sep(target_columns, " AND ", |w, c| {
        w.push_str("s.");
        w.push_str(&quote_ident(c));
        w.push_str(" IS NOT NULL");
    });
    if nnd_cte.is_some() {
        w.push_str("))");
    }
    w.push_str(" AND row_number() OVER (PARTITION BY ");
    w.write_sep(target_columns, ", ", |w, c| {
        w.push_str("s.");
        w.push_str(&quote_ident(c));
    });
    w.push_str(" ORDER BY s._cov_ord) > 1) AS _cov_dup\n  FROM ");
    w.push_str(src_name);
    w.push_str(" AS s");
    if let Some(nnd) = nnd_cte {
        w.push_str("\n  CROSS JOIN ");
        w.push_str(nnd);
        w.push_str(" AS _nnd");
    }
    w.push_str("\n)");
}

fn write_insert_many_source_cte(w: &mut SqlWriter, name: &str, stmt: &InsertManyStmt) {
    let src = crate::emit::insert::ColumnarSource {
        columns: &stmt.columns,
        column_types: &stmt.column_types,
        column_arrays: &stmt.column_arrays,
        column_defaults: &stmt.column_defaults,
    };
    w.push_str(name);
    w.push_str(" AS ");
    w.with_indented_parens(|w| {
        if src.needs_values() {
            crate::emit::insert::write_columnar_values(
                w,
                src,
                crate::emit::insert::ColumnarMode::ProbeCte,
            );
        } else {
            crate::emit::insert::write_columnar_unnest(
                w,
                src,
                crate::emit::insert::ColumnarMode::ProbeCte,
            );
        }
    });
}

pub(crate) fn write_custom_from(w: &mut SqlWriter, from: &CustomFrom) {
    match from {
        CustomFrom::CteAlias { cte, alias } => {
            w.push_str("\nFROM ");
            w.push_str(cte);
            w.push_str(" AS ");
            w.push_str(&quote_ident(alias));
        }
        CustomFrom::SrcLeftJoinTarget {
            src_cte,
            target_schema,
            target_table,
            target_alias,
            on_pairs,
            on_never,
            target_filter,
            nnd_cte,
            full_outer,
        } => write_src_left_join_target(
            w,
            (src_cte, nnd_cte.as_deref()),
            (target_schema.as_deref(), target_table, target_alias),
            on_pairs,
            target_filter.as_ref(),
            (*full_outer, *on_never),
        ),
        CustomFrom::Subquery { ast, alias } => {
            w.push_str("\nFROM ");
            w.with_indented_parens(|w| write_query_ast(w, ast));
            w.push_str(" AS ");
            w.push_str(alias);
        }
    }
}

fn write_src_left_join_target(
    w: &mut SqlWriter,
    src: (&str, Option<&str>),
    target: (Option<&str>, &str, &str),
    on_pairs: &[(String, String)],
    target_filter: Option<&Expr>,
    flags: (bool, bool),
) {
    let (src_cte, nnd_cte) = src;
    let (target_schema, target_table, target_alias) = target;
    let (full_outer, on_never) = flags;
    w.push_str("\nFROM ");
    w.push_str(src_cte);
    w.push_str(" AS s");
    if let Some(nnd) = nnd_cte {
        w.push_str("\nCROSS JOIN ");
        w.push_str(nnd);
        w.push_str(" AS _nnd");
    }
    w.push_str(if full_outer {
        "\nFULL OUTER JOIN "
    } else {
        "\nLEFT JOIN "
    });
    w.push_str(&qualify_table(target_schema, target_table));
    w.push_str(" AS ");
    w.push_str(&quote_ident(target_alias));
    w.push_str(" ON ");
    if on_never {
        w.push_str("FALSE");
    } else if nnd_cte.is_some() {
        w.push_str("((_nnd.nnd AND (");
        write_on_pairs(w, target_alias, on_pairs, " IS NOT DISTINCT FROM ");
        w.push_str(")) OR (NOT _nnd.nnd AND (");
        write_on_pairs(w, target_alias, on_pairs, " = ");
        w.push_str(")))");
    } else {
        write_on_pairs(w, target_alias, on_pairs, " = ");
    }
    if !on_never {
        if let Some(tf) = target_filter {
            w.push_str(" AND (");
            w.write_expr(tf, 0, true);
            w.push_str(")");
        }
    }
}

fn write_on_pairs(w: &mut SqlWriter, target_alias: &str, pairs: &[(String, String)], op: &str) {
    w.write_sep(pairs, " AND ", |w, (tcol, scol)| {
        w.push_str(&quote_ident(target_alias));
        w.push_str(".");
        w.push_str(&quote_ident(tcol));
        w.push_str(op);
        w.push_str("s.");
        w.push_str(&quote_ident(scol));
    });
}
