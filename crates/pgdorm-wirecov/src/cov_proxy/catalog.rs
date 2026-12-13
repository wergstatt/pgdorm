//! Live `pg_catalog` `SchemaNullability` loader and DDL auto-refresh helpers.

use std::collections::HashMap;
use std::sync::Arc;

use bytes::BytesMut;
use pgdorm_compiler::{SchemaNullability, UserFuncMeta};
use pgdorm_ir::Value;
use tokio::io::{AsyncRead, AsyncWrite, AsyncWriteExt};

use crate::cov_proxy::frame::{
    parse_data_row_to_pg_row, parse_error_summary, parse_row_description_cols,
    push_proxy_control_stmt, push_proxy_query_stmt, push_sync, RawFrame,
};
use pgdorm_wire::config::PgConfig;
use pgdorm_wire::conn::PgConn;
use pgdorm_wire::error::WireError;
use pgdorm_wire::observer::FlushHooks;
use pgdorm_wire::row::{ColumnMeta, PgRow, QueryResult};
use pgdorm_wire::tx::control_query;

pub(crate) const PG_SYSTEM_NOT_NULL_COLS: [&str; 4] = ["ctid", "xmin", "xmax", "tableoid"];

pub(crate) const CATALOG_COLS_SQL: &str = "\
SELECT n.nspname::text, c.relname::text, pg_table_is_visible(c.oid), \
a.attname::text, a.attnotnull, \
COALESCE(i.indisprimary AND a.attnum = ANY(i.indkey), false) AS is_pk, \
(t.typtype IN ('r', 'm')) AS is_range \
FROM pg_catalog.pg_class c \
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace \
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid \
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid \
LEFT JOIN pg_catalog.pg_index i ON i.indrelid = c.oid AND i.indisprimary \
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') \
AND n.nspname NOT IN ('pg_catalog', 'information_schema') \
AND NOT a.attisdropped \
AND ((a.attnum > 0 AND (a.attnotnull OR t.typtype IN ('r', 'm'))) \
  OR a.attname IN ('ctid', 'xmin', 'xmax', 'tableoid')) \
ORDER BY n.nspname, c.relname, is_pk DESC, (a.attnum > 0) DESC, a.attnum ASC";

pub(crate) const CATALOG_COLS_WITH_SYS_SQL: &str = "\
SELECT n.nspname::text, c.relname::text, pg_table_is_visible(c.oid), \
a.attname::text, a.attnotnull, \
COALESCE(i.indisprimary AND a.attnum = ANY(i.indkey), false) AS is_pk, \
(t.typtype IN ('r', 'm')) AS is_range \
FROM pg_catalog.pg_class c \
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace \
JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid \
JOIN pg_catalog.pg_type t ON t.oid = a.atttypid \
LEFT JOIN pg_catalog.pg_index i ON i.indrelid = c.oid AND i.indisprimary \
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f') \
AND NOT a.attisdropped \
AND ((a.attnum > 0 AND (a.attnotnull OR t.typtype IN ('r', 'm'))) \
  OR a.attname IN ('ctid', 'xmin', 'xmax', 'tableoid')) \
ORDER BY n.nspname, c.relname, is_pk DESC, (a.attnum > 0) DESC, a.attnum ASC";

pub(crate) const fn catalog_cols_sql(include_pg_catalog: bool) -> &'static str {
    if include_pg_catalog {
        CATALOG_COLS_WITH_SYS_SQL
    } else {
        CATALOG_COLS_SQL
    }
}

pub(crate) const CATALOG_FUNCS_SQL: &str = "\
SELECT n.nspname::text, p.proname::text, pg_function_is_visible(p.oid), p.proisstrict \
FROM pg_catalog.pg_proc p \
JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace \
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') \
AND p.provolatile IN ('i', 's') \
AND NOT p.proretset";

const COV_SAVEPOINT: &str = "SAVEPOINT _pgdorm_cov";
const COV_RELEASE: &str = "RELEASE SAVEPOINT _pgdorm_cov";
const COV_ROLLBACK_TO: &str = "ROLLBACK TO SAVEPOINT _pgdorm_cov";

/// Raw row decoded from `CATALOG_COLS_SQL`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct CatalogColRow {
    pub(crate) schema: String,
    pub(crate) table: String,
    pub(crate) is_visible: bool,
    pub(crate) column: String,
    pub(crate) not_null: bool,
    pub(crate) is_range: bool,
}

/// Raw row decoded from `CATALOG_FUNCS_SQL`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct CatalogFuncRow {
    pub(crate) schema: String,
    pub(crate) name: String,
    pub(crate) is_visible: bool,
    pub(crate) strict: bool,
}

/// Assemble a `SchemaNullability` from catalog column/function rows plus optional user override.
pub(crate) fn build_schema_nullability(
    col_rows: &[CatalogColRow],
    func_rows: &[CatalogFuncRow],
    override_schema: Option<&SchemaNullability>,
) -> SchemaNullability {
    let mut not_null_cols: HashMap<String, Vec<String>> = HashMap::new();
    let mut range_cols: HashMap<String, Vec<String>> = HashMap::new();

    let mut seen_tables: Vec<(String, String, bool)> = Vec::new();
    for row in col_rows {
        let qualified = format!("{}.{}", row.schema, row.table);
        if !seen_tables
            .iter()
            .any(|(q, _, v)| q == &qualified && *v == row.is_visible)
        {
            seen_tables.push((qualified.clone(), row.table.clone(), row.is_visible));
        }
        if row.not_null {
            push_unique(
                not_null_cols.entry(qualified.clone()).or_default(),
                &row.column,
            );
            if row.is_visible {
                push_unique(
                    not_null_cols.entry(row.table.clone()).or_default(),
                    &row.column,
                );
            }
        }
        if row.is_range {
            push_unique(range_cols.entry(qualified).or_default(), &row.column);
            if row.is_visible {
                push_unique(
                    range_cols.entry(row.table.clone()).or_default(),
                    &row.column,
                );
            }
        }
    }
    for (qualified, bare, is_visible) in seen_tables {
        let q_entry = not_null_cols.entry(qualified).or_default();
        for sys_col in PG_SYSTEM_NOT_NULL_COLS {
            push_unique(q_entry, sys_col);
        }
        if is_visible {
            let b_entry = not_null_cols.entry(bare).or_default();
            for sys_col in PG_SYSTEM_NOT_NULL_COLS {
                push_unique(b_entry, sys_col);
            }
        }
    }

    let mut safe_funcs: HashMap<String, UserFuncMeta> = HashMap::new();
    for row in func_rows {
        let qualified = format!("{}.{}", row.schema, row.name).to_ascii_lowercase();
        merge_func(&mut safe_funcs, qualified, row.strict);
        if row.is_visible {
            let bare = row.name.to_ascii_lowercase();
            merge_func(&mut safe_funcs, bare, row.strict);
        }
    }

    let mut schema = SchemaNullability {
        not_null_cols,
        safe_funcs,
        range_cols,
    };
    if let Some(ov) = override_schema {
        for (k, v) in &ov.not_null_cols {
            schema.not_null_cols.insert(k.clone(), v.clone());
        }
        for (k, v) in &ov.safe_funcs {
            schema.safe_funcs.insert(k.clone(), *v);
        }
        for (k, v) in &ov.range_cols {
            schema.range_cols.insert(k.clone(), v.clone());
        }
    }
    schema
}

fn push_unique(target: &mut Vec<String>, col: &str) {
    if !target.iter().any(|existing| existing == col) {
        target.push(col.to_owned());
    }
}

fn merge_func(map: &mut HashMap<String, UserFuncMeta>, key: String, strict: bool) {
    map.entry(key)
        .and_modify(|meta| meta.strict &= strict)
        .or_insert(UserFuncMeta {
            strict,
            returns_nullable: true,
        });
}

fn decode_text_cell(row: &PgRow, idx: usize) -> Result<String, WireError> {
    match row.decode_col(idx)? {
        Value::Text(s) => Ok(s),
        other => Err(WireError::Codec(format!(
            "expected text in catalog col {idx}, got {other:?}"
        ))),
    }
}

fn decode_bool_cell(row: &PgRow, idx: usize) -> Result<bool, WireError> {
    match row.decode_col(idx)? {
        Value::Bool(b) => Ok(b),
        Value::Text(s) => Ok(s == "t" || s.eq_ignore_ascii_case("true")),
        other => Err(WireError::Codec(format!(
            "expected bool in catalog col {idx}, got {other:?}"
        ))),
    }
}

fn decode_col_rows(res: &QueryResult) -> Result<Vec<CatalogColRow>, WireError> {
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        out.push(CatalogColRow {
            schema: decode_text_cell(row, 0)?,
            table: decode_text_cell(row, 1)?,
            is_visible: decode_bool_cell(row, 2)?,
            column: decode_text_cell(row, 3)?,
            not_null: decode_bool_cell(row, 4)?,
            is_range: decode_bool_cell(row, 6)?,
        });
    }
    Ok(out)
}

fn decode_func_rows(res: &QueryResult) -> Result<Vec<CatalogFuncRow>, WireError> {
    let mut out = Vec::with_capacity(res.rows.len());
    for row in &res.rows {
        out.push(CatalogFuncRow {
            schema: decode_text_cell(row, 0)?,
            name: decode_text_cell(row, 1)?,
            is_visible: decode_bool_cell(row, 2)?,
            strict: decode_bool_cell(row, 3)?,
        });
    }
    Ok(out)
}

/// Load initial `SchemaNullability` over a short-lived `PgConn` in 1 RTT.
pub(crate) async fn load_catalog_via_config(
    upstream: &PgConfig,
    override_schema: Option<&SchemaNullability>,
    include_pg_catalog: bool,
) -> Result<SchemaNullability, WireError> {
    let mut conn = PgConn::connect(upstream).await?;
    let queries = [
        control_query(catalog_cols_sql(include_pg_catalog).to_owned()),
        control_query(CATALOG_FUNCS_SQL.to_owned()),
    ];
    let results = conn
        .query_pipeline(&queries, &FlushHooks::default())
        .await?;
    let col_rows = results
        .first()
        .map(decode_col_rows)
        .transpose()?
        .unwrap_or_default();
    let func_rows = results
        .get(1)
        .map(decode_func_rows)
        .transpose()?
        .unwrap_or_default();
    Ok(build_schema_nullability(
        &col_rows,
        &func_rows,
        override_schema,
    ))
}

/// Split catalog rows into a session-visible schema (including `pg_temp_*`) and a
/// global committed schema (excluding `pg_temp_*`).
pub(crate) struct RefreshedCatalog {
    pub(crate) session: SchemaNullability,
    pub(crate) global: SchemaNullability,
}

/// Merge qualified (`schema.table` / `schema.func`) entries from `incoming` into `base`
/// without overwriting `base`'s default-`search_path` unqualified visibility.
pub(crate) fn merge_qualified_schema(
    base: &SchemaNullability,
    incoming: &SchemaNullability,
) -> SchemaNullability {
    let mut merged = base.clone();
    merged.not_null_cols.retain(|k, _| !k.contains('.'));
    for (k, v) in &incoming.not_null_cols {
        if k.contains('.') {
            merged.not_null_cols.insert(k.clone(), v.clone());
        }
    }
    merged.range_cols.retain(|k, _| !k.contains('.'));
    for (k, v) in &incoming.range_cols {
        if k.contains('.') {
            merged.range_cols.insert(k.clone(), v.clone());
        }
    }
    merged.safe_funcs.retain(|k, _| !k.contains('.'));
    for (k, v) in &incoming.safe_funcs {
        if k.contains('.') {
            merged.safe_funcs.insert(k.clone(), *v);
        }
    }
    merged
}

/// Refresh `SchemaNullability` on an existing proxy backend stream using dedicated `"_pgdorm_cov_p"`.
///
/// When `in_tx` is `true`, wraps the two catalog queries in `SAVEPOINT _pgdorm_cov` and heals any
/// error via `ROLLBACK TO SAVEPOINT _pgdorm_cov` so the user's transaction is never harmed.
pub(crate) async fn refresh_catalog_on_stream<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
    override_schema: Option<&SchemaNullability>,
    include_pg_catalog: bool,
) -> Result<RefreshedCatalog, WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    let in_tx = *tx_status == b'T';
    let mut buf = BytesMut::with_capacity(1024);
    if in_tx {
        push_proxy_control_stmt(&mut buf, COV_SAVEPOINT);
    }
    push_proxy_query_stmt(
        &mut buf,
        catalog_cols_sql(include_pg_catalog),
        &[],
        &[],
        &[],
        true,
        true,
    );
    push_proxy_query_stmt(&mut buf, CATALOG_FUNCS_SQL, &[], &[], &[], true, true);
    if in_tx {
        push_proxy_control_stmt(&mut buf, COV_RELEASE);
    }
    push_sync(&mut buf);
    backend.write_all(&buf).await?;
    backend.flush().await?;

    let (results, err_msg) = read_silent_results(backend, client, tx_status).await?;
    if let Some(msg) = err_msg {
        if in_tx {
            recover_savepoint_on_stream(backend, client, tx_status).await?;
        }
        return Err(WireError::Protocol(format!(
            "catalog refresh failed: {msg}"
        )));
    }
    let col_idx = usize::from(in_tx);
    let func_idx = col_idx + 1;
    let col_rows = results
        .get(col_idx)
        .map(decode_col_rows)
        .transpose()?
        .unwrap_or_default();
    let func_rows = results
        .get(func_idx)
        .map(decode_func_rows)
        .transpose()?
        .unwrap_or_default();
    let session = build_schema_nullability(&col_rows, &func_rows, override_schema);
    let non_temp_cols: Vec<CatalogColRow> = col_rows
        .into_iter()
        .filter(|r| !r.schema.starts_with("pg_temp_"))
        .collect();
    let non_temp_funcs: Vec<CatalogFuncRow> = func_rows
        .into_iter()
        .filter(|r| !r.schema.starts_with("pg_temp_"))
        .collect();
    let global = build_schema_nullability(&non_temp_cols, &non_temp_funcs, override_schema);
    Ok(RefreshedCatalog { session, global })
}

/// Drain backend responses for a silent proxy pipeline until `ReadyForQuery`, forwarding `'A'`
/// (`NotificationResponse`) to the client so `LISTEN`/`NOTIFY` never drops messages.
pub(crate) async fn read_silent_results<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
) -> Result<(Vec<QueryResult>, Option<String>), WireError>
where
    S: AsyncRead + Unpin,
    C: AsyncWrite + Unpin,
{
    let mut results = Vec::new();
    let mut cur_cols: Arc<Vec<ColumnMeta>> = Arc::new(Vec::new());
    let mut cur_rows: Vec<PgRow> = Vec::new();
    let mut first_err: Option<String> = None;

    loop {
        let Some(frame) = RawFrame::read_from(backend).await? else {
            return Err(WireError::Protocol(
                "upstream closed unexpectedly during silent proxy query".into(),
            ));
        };
        match frame.tag {
            b'T' => {
                let cols = parse_row_description_cols(&frame.payload)?;
                cur_cols = Arc::new(cols);
                cur_rows.clear();
            }
            b'n' => {
                cur_cols = Arc::new(Vec::new());
                cur_rows.clear();
            }
            b'D' => {
                cur_rows.push(parse_data_row_to_pg_row(&frame.payload, &cur_cols)?);
            }
            b'C' => {
                results.push(QueryResult {
                    columns: Arc::clone(&cur_cols),
                    rows: std::mem::take(&mut cur_rows),
                    rows_affected: 0,
                });
            }
            b'E' => {
                if first_err.is_none() {
                    first_err = Some(parse_error_summary(&frame.payload));
                }
            }
            b'A' => {
                let encoded = frame.encode();
                client.write_all(&encoded).await?;
                client.flush().await?;
            }
            b'Z' => {
                if let Some(&status) = frame.payload.first() {
                    *tx_status = status;
                }
                break;
            }
            // Swallow ParseComplete ('1'), BindComplete ('2'), CloseComplete ('3'),
            // NoticeResponse ('N'), ParameterStatus ('S'), EmptyQueryResponse ('I').
            _ => {}
        }
    }
    Ok((results, first_err))
}

/// Recover an aborted `_pgdorm_cov` savepoint silently on the backend stream.
pub(crate) async fn recover_savepoint_on_stream<S, C>(
    backend: &mut S,
    client: &mut C,
    tx_status: &mut u8,
) -> Result<(), WireError>
where
    S: AsyncRead + AsyncWrite + Unpin,
    C: AsyncWrite + Unpin,
{
    let mut buf = BytesMut::with_capacity(256);
    push_proxy_control_stmt(&mut buf, COV_ROLLBACK_TO);
    push_proxy_control_stmt(&mut buf, COV_RELEASE);
    push_sync(&mut buf);
    backend.write_all(&buf).await?;
    backend.flush().await?;
    let (_, err_msg) = read_silent_results(backend, client, tx_status).await?;
    if let Some(msg) = err_msg {
        return Err(WireError::Protocol(format!(
            "failed to recover coverage savepoint: {msg}"
        )));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn build_schema_nullability_preserves_pk_order_visibility_ranges_and_overload_strictness() {
        let col_rows = vec![
            CatalogColRow {
                schema: "public".into(),
                table: "booking".into(),
                is_visible: true,
                column: "booking_id".into(),
                not_null: true,
                is_range: false,
            },
            CatalogColRow {
                schema: "public".into(),
                table: "booking".into(),
                is_visible: true,
                column: "stay_period".into(),
                not_null: false,
                is_range: true,
            },
            CatalogColRow {
                schema: "hidden".into(),
                table: "secret".into(),
                is_visible: false,
                column: "secret_id".into(),
                not_null: true,
                is_range: false,
            },
        ];
        let func_rows = vec![
            CatalogFuncRow {
                schema: "public".into(),
                name: "calc".into(),
                is_visible: true,
                strict: true,
            },
            CatalogFuncRow {
                schema: "public".into(),
                name: "calc".into(),
                is_visible: true,
                strict: false,
            },
        ];
        let ov = SchemaNullability::from_specs(
            [],
            [(
                "public.calc".to_owned(),
                UserFuncMeta {
                    strict: true,
                    returns_nullable: false,
                },
            )],
        );
        let nn = build_schema_nullability(&col_rows, &func_rows, Some(&ov));
        assert_eq!(nn.first_not_null_col(None, "booking"), Some("booking_id"));
        for sys_col in PG_SYSTEM_NOT_NULL_COLS {
            assert!(nn.is_col_not_null(None, "booking", sys_col));
            assert!(nn.is_col_not_null(Some("public"), "booking", sys_col));
            assert!(nn.is_col_not_null(Some("hidden"), "secret", sys_col));
            assert!(!nn.is_col_not_null(None, "secret", sys_col));
        }
        assert!(nn.is_col_range(None, "booking", "stay_period"));
        assert!(nn.is_col_not_null(Some("hidden"), "secret", "secret_id"));
        assert!(!nn.is_col_not_null(None, "secret", "secret_id"));
        assert_eq!(
            nn.lookup_user_safe_func("calc"),
            Some(UserFuncMeta {
                strict: false,
                returns_nullable: true,
            })
        );
        assert_eq!(
            nn.lookup_user_safe_func("public.calc"),
            Some(UserFuncMeta {
                strict: true,
                returns_nullable: false,
            })
        );

        let extra_cols = vec![CatalogColRow {
            schema: "s2".into(),
            table: "extra".into(),
            is_visible: true,
            column: "extra_id".into(),
            not_null: true,
            is_range: true,
        }];
        let extra_funcs = vec![CatalogFuncRow {
            schema: "s2".into(),
            name: "f2".into(),
            is_visible: true,
            strict: true,
        }];
        let incoming = build_schema_nullability(&extra_cols, &extra_funcs, None);
        let merged = merge_qualified_schema(&nn, &incoming);
        // Bare visibility from base is preserved; qualified entries come from incoming.
        assert_eq!(
            merged.first_not_null_col(None, "booking"),
            Some("booking_id")
        );
        assert!(merged.is_col_not_null(Some("s2"), "extra", "extra_id"));
        assert!(merged.is_col_range(Some("s2"), "extra", "extra_id"));
        assert!(!merged.is_col_not_null(None, "extra", "extra_id"));
        assert!(merged.lookup_user_safe_func("s2.f2").is_some());
        assert!(catalog_cols_sql(false).contains("NOT IN ('pg_catalog', 'information_schema')"));
        assert!(!catalog_cols_sql(true).contains("NOT IN ('pg_catalog', 'information_schema')"));
    }
}
