//! `CREATE [UNIQUE] INDEX ... USING <method> (...)` SQL formatting.

use crate::ddl::{qualify_table, quote_ident};

pub(crate) fn format_index_col_list(
    cols: &[String],
    orders: &[pgdorm_ir::IndexColumnOrder],
    exprs: &[Option<String>],
    opclass: Option<&str>,
) -> String {
    let op = opclass.map(str::trim).filter(|s| !s.is_empty());
    let key_count = cols.len().max(exprs.len());
    (0..key_count)
        .map(|i| {
            let mut key = match exprs.get(i).and_then(|e| e.as_deref()) {
                Some(expr) => format!("({expr})"),
                None => quote_ident(cols.get(i).map_or("", String::as_str)),
            };
            if let Some(oc) = op {
                key.push(' ');
                key.push_str(oc);
            }
            if let Some(ord) = orders.get(i).map(|o| o.as_sql()).filter(|s| !s.is_empty()) {
                key.push(' ');
                key.push_str(ord);
            }
            key
        })
        .collect::<Vec<_>>()
        .join(", ")
}

pub struct CreateIndexSqlSpec<'a> {
    pub unique: bool,
    pub nulls_not_distinct: bool,
    pub concurrently: bool,
    pub name: &'a str,
    pub schema: Option<&'a str>,
    pub table: &'a str,
    pub cols: &'a [String],
    pub column_orders: &'a [pgdorm_ir::IndexColumnOrder],
    pub where_sql: Option<&'a str>,
    pub method: pgdorm_ir::IndexMethod,
    pub opclass: Option<&'a str>,
    pub exprs: &'a [Option<String>],
}

pub fn format_create_index_sql(spec: &CreateIndexSqlSpec<'_>) -> String {
    let uniq = if spec.unique { "UNIQUE " } else { "" };
    let conc = if spec.concurrently {
        "CONCURRENTLY "
    } else {
        ""
    };
    let using = match spec.method {
        pgdorm_ir::IndexMethod::Btree => String::new(),
        other => format!(" USING {}", other.as_sql()),
    };
    let mut sql = format!(
        "CREATE {uniq}INDEX {conc}IF NOT EXISTS {}\n  ON {}{using} ({})",
        quote_ident(spec.name),
        qualify_table(spec.schema, spec.table),
        format_index_col_list(spec.cols, spec.column_orders, spec.exprs, spec.opclass)
    );
    if spec.unique && spec.nulls_not_distinct {
        sql.push_str(" NULLS NOT DISTINCT");
    }
    if let Some(w) = spec.where_sql {
        sql.push_str("\n  WHERE ");
        sql.push_str(w);
    }
    sql
}
