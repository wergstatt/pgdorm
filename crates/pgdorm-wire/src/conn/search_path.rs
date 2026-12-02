//! `search_path` formatting for direct startup options and transaction-pooler `set_config`.

use pgdorm_compiler::CompiledQuery;
use pgdorm_ir::{PgType, Value};

use crate::config::{PgConfig, PoolMode};
use crate::tx::TxOptions;

pub(crate) fn format_config_search_path_option(config: &PgConfig) -> Option<String> {
    if !config.search_path_schemas.is_empty() {
        let joined = config
            .search_path_schemas
            .iter()
            .map(|s| pgdorm_ir::quote_ident(s))
            .collect::<Vec<_>>()
            .join(", ");
        let escaped = joined.replace('\\', "\\\\").replace(' ', "\\ ");
        return Some(format!("-c search_path={escaped}"));
    }
    config.search_path.as_deref().map(format_search_path_option)
}

pub(crate) fn format_search_path_option(search_path: &str) -> String {
    let escaped = search_path.replace('\\', "\\\\").replace('"', "\"\"");
    format!("-c search_path=\"{escaped}\",public")
}

pub(crate) fn pooler_search_path_guc(config: &PgConfig) -> Option<String> {
    if config.pool_mode != PoolMode::Transaction {
        return None;
    }
    if !config.search_path_schemas.is_empty() {
        Some(
            config
                .search_path_schemas
                .iter()
                .map(|s| pgdorm_ir::quote_ident(s))
                .collect::<Vec<_>>()
                .join(", "),
        )
    } else {
        config.search_path.as_deref().map(pgdorm_ir::quote_ident)
    }
}

pub(crate) fn set_local_search_path_query(guc: String) -> CompiledQuery {
    CompiledQuery {
        sql: "SELECT set_config($1, $2, true)".to_string(),
        shape_hash: 0x5E7_C0AF_1600_0001,
        param_types: vec![PgType::Text, PgType::Text],
        params: vec![Value::Text("search_path".to_owned()), Value::Text(guc)],
        param_slots: Vec::new(),
        is_safe_to_cache_prepared: true,
        requires_pg19: false,
        temp_init_key: None,
        op_tag: None,
        result_formats: Vec::new(),
        statement_timeout_ms: None,
    }
}

pub(crate) fn needs_bare_simple_exec(sql: &str) -> bool {
    let trimmed = sql.trim();
    if trimmed.is_empty() {
        return true;
    }
    let upper = trimmed.to_ascii_uppercase();
    if matches!(upper.as_str(), "BEGIN" | "COMMIT" | "ROLLBACK")
        || upper.starts_with("BEGIN ")
        || upper.starts_with("BEGIN;")
        || upper.starts_with("COMMIT;")
        || upper.starts_with("ROLLBACK;")
    {
        return true;
    }
    upper.contains("CONCURRENTLY") || upper.contains("VACUUM")
}

pub(crate) fn apply_pooler_search_path(config: &PgConfig, options: &mut TxOptions) {
    if options
        .local_settings
        .iter()
        .any(|(k, _)| k == "search_path")
    {
        return;
    }
    if let Some(val) = pooler_search_path_guc(config) {
        options
            .local_settings
            .insert(0, ("search_path".to_owned(), val));
    }
}
