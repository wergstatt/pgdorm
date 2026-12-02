//! `search_path` formatting for direct startup options and transaction-pooler `set_config`.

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

pub(crate) fn apply_pooler_search_path(config: &PgConfig, options: &mut TxOptions) {
    if config.pool_mode != PoolMode::Transaction
        || options
            .local_settings
            .iter()
            .any(|(k, _)| k == "search_path")
    {
        return;
    }
    let guc = if !config.search_path_schemas.is_empty() {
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
    };
    if let Some(val) = guc {
        options
            .local_settings
            .insert(0, ("search_path".to_owned(), val));
    }
}
