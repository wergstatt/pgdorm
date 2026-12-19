//! Single-source metadata table for probe-safe PostgreSQL 18/19 built-in functions.
//!
//! Unifies volatility safety (`volatility.rs`), aggregate/SRF classification (`extract.rs`),
//! 3-valued nullability (`nullability.rs`), and Python-side built-in guardrails so none can drift.
//!
//! Deliberately excluded from `BUILTIN_FUNC_TABLE` (unsafe for shadow probes — marked `unprobeable`):
//! - `VOLATILE` functions (`random`, `random_normal`, `array_shuffle`, `array_sample`, `uuidv4`,
//!   `uuidv7`, `gen_random_uuid`, `clock_timestamp`, `timeofday`, `nextval`, `currval`, `setval`,
//!   `lastval`, `set_config`, `pg_notify`, `pg_sleep`, advisory locks, session mutators, etc.).
//! - `DECEPTIVE_STABLE_BUILTINS`: functions marked `STABLE` (or mixed `IMMUTABLE`/`VOLATILE`)
//!   in `pg_proc` that mutate state, allocate XIDs, advance between statements, or inspect
//!   probe-mutated session state.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BuiltinKind {
    Scalar,
    Aggregate,
    Window,
    SetReturning,
}

impl BuiltinKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Scalar => "scalar",
            Self::Aggregate => "aggregate",
            Self::Window => "window",
            Self::SetReturning => "set_returning",
        }
    }

    pub fn from_key(key: &str) -> Option<Self> {
        match key {
            "scalar" => Some(Self::Scalar),
            "aggregate" => Some(Self::Aggregate),
            "window" => Some(Self::Window),
            "set_returning" => Some(Self::SetReturning),
            _ => None,
        }
    }
}

/// 3-state volatility matching PostgreSQL `pg_proc.provolatile` across all non-internal overloads.
///
/// Every entry in `BUILTIN_FUNC_TABLE` has zero `VOLATILE` overloads. Distinguishing
/// `MixedImmutableStable` (e.g. `length(text)` vs `length(bytea, name)`, `to_tsvector(regconfig, text)`
/// vs `to_tsvector(text)`) avoids false rejections in `IMMUTABLE` routines while still rejecting
/// pure-`Stable` functions like `now()` or `current_setting()`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BuiltinVolatility {
    /// Every non-internal overload is `IMMUTABLE` (`provolatile = 'i'`).
    Immutable,
    /// Has both `IMMUTABLE` and `STABLE` overloads (zero `VOLATILE`).
    MixedImmutableStable,
    /// Every non-internal overload is `STABLE` (`provolatile = 's'`).
    Stable,
}

impl BuiltinVolatility {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Immutable => "immutable",
            Self::MixedImmutableStable => "mixed_immutable_stable",
            Self::Stable => "stable",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum NullabilityRule {
    /// Never returns `NULL` (even on empty input or `NULL` arguments).
    NeverNull,
    /// Strict scalar/window: returns `NULL` iff any argument can be `NULL`.
    Strict,
    /// Ignores `NULL`s: returns `NULL` iff ALL arguments can be `NULL` (`coalesce`, `greatest`, `least`, `array_cat`).
    AllArgsNullable,
    /// Returns `NULL` iff the first argument can be `NULL` (`concat_ws`, `format`, `string_to_array`).
    FirstArgNullable,
    /// Can return `NULL` even when all arguments are `NOT NULL` (aggregates, empty-array inspectors, catalog lookups, etc.).
    AlwaysCanBeNull,
}

impl NullabilityRule {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NeverNull => "never_null",
            Self::Strict => "strict",
            Self::AllArgsNullable => "all_args_nullable",
            Self::FirstArgNullable => "first_arg_nullable",
            Self::AlwaysCanBeNull => "always_can_be_null",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BuiltinFuncMeta {
    pub name: &'static str,
    pub kind: BuiltinKind,
    pub volatility: BuiltinVolatility,
    pub nullability: NullabilityRule,
}

const fn scalar(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Scalar,
        volatility,
        nullability,
    }
}

const fn agg(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Aggregate,
        volatility,
        nullability,
    }
}

const fn window(
    name: &'static str,
    volatility: BuiltinVolatility,
    nullability: NullabilityRule,
) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::Window,
        volatility,
        nullability,
    }
}

const fn srf(name: &'static str, volatility: BuiltinVolatility) -> BuiltinFuncMeta {
    BuiltinFuncMeta {
        name,
        kind: BuiltinKind::SetReturning,
        volatility,
        nullability: NullabilityRule::AlwaysCanBeNull,
    }
}

use BuiltinVolatility::{Immutable, MixedImmutableStable, Stable};
use NullabilityRule::{AllArgsNullable, AlwaysCanBeNull, FirstArgNullable, NeverNull, Strict};

/// Strictly sorted (`&str` ascending) PostgreSQL functions marked `STABLE` (or mixed `i`/`v`)
/// in `pg_proc` that are UNSAFE for shadow coverage probes because they mutate transaction state,
/// allocate XIDs, advance between statements, inspect probe-mutated session state, or have a
/// `VOLATILE` overload.
pub const DECEPTIVE_STABLE_BUILTINS: &[&str] = &[
    "pg_current_snapshot",
    "pg_current_xact_id",
    "pg_current_xact_id_if_assigned",
    "pg_cursor",
    "pg_prepared_statement",
    "statement_timestamp",
    "ts_rewrite",
    "txid_current",
    "txid_current_if_assigned",
    "txid_current_snapshot",
];

/// Strictly sorted (`&str` ascending) session-state-mutating functions forbidden in `pg.func()`
/// because pooled connections skip per-checkout `RESET ALL` / `DISCARD ALL`.
///
/// `is_session_mutating_builtin` also matches the `lo_` prefix (all large-object descriptors).
/// `set_config` is validated separately so transaction-local `set_config(k, v, true)` remains allowed.
pub const SESSION_MUTATING_BUILTINS: &[&str] = &[
    "dblink_connect",
    "dblink_connect_u",
    "dblink_disconnect",
    "loread",
    "lowrite",
    "pg_advisory_lock",
    "pg_advisory_lock_shared",
    "pg_advisory_unlock",
    "pg_advisory_unlock_all",
    "pg_advisory_unlock_shared",
    "pg_replication_origin_session_reset",
    "pg_replication_origin_session_setup",
    "pg_try_advisory_lock",
    "pg_try_advisory_lock_shared",
    "setseed",
];

/// Strictly sorted (`name` ascending) metadata table for side-effect-free PostgreSQL 18/19 built-ins.
pub const BUILTIN_FUNC_TABLE: &[BuiltinFuncMeta] = &[
    scalar("abbrev", Immutable, Strict),
    scalar("abs", Immutable, Strict),
    srf("aclexplode", Stable),
    scalar("acos", Immutable, Strict),
    scalar("acosd", Immutable, Strict),
    scalar("acosh", Immutable, Strict),
    scalar("age", MixedImmutableStable, Strict),
    agg("any_value", Immutable, AlwaysCanBeNull),
    scalar("area", Immutable, Strict),
    agg("array_agg", Immutable, AlwaysCanBeNull),
    scalar("array_append", Immutable, NeverNull),
    scalar("array_cat", Immutable, AllArgsNullable),
    scalar("array_dims", Immutable, AlwaysCanBeNull),
    scalar("array_fill", Immutable, Strict),
    scalar("array_length", Immutable, AlwaysCanBeNull),
    scalar("array_lower", Immutable, AlwaysCanBeNull),
    scalar("array_ndims", Immutable, AlwaysCanBeNull),
    scalar("array_position", Immutable, AlwaysCanBeNull),
    scalar("array_positions", Immutable, Strict),
    scalar("array_prepend", Immutable, NeverNull),
    scalar("array_remove", Immutable, Strict),
    scalar("array_replace", Immutable, Strict),
    scalar("array_reverse", Immutable, Strict),
    scalar("array_sort", Immutable, Strict),
    scalar("array_to_json", Stable, Strict),
    scalar("array_to_string", Stable, Strict),
    scalar("array_to_tsvector", Immutable, Strict),
    scalar("array_upper", Immutable, AlwaysCanBeNull),
    scalar("ascii", Immutable, Strict),
    scalar("asin", Immutable, Strict),
    scalar("asind", Immutable, Strict),
    scalar("asinh", Immutable, Strict),
    scalar("atan", Immutable, Strict),
    scalar("atan2", Immutable, Strict),
    scalar("atan2d", Immutable, Strict),
    scalar("atand", Immutable, Strict),
    scalar("atanh", Immutable, Strict),
    agg("avg", Immutable, AlwaysCanBeNull),
    agg("bit_and", Immutable, AlwaysCanBeNull),
    scalar("bit_count", Immutable, Strict),
    scalar("bit_length", Immutable, Strict),
    agg("bit_or", Immutable, AlwaysCanBeNull),
    agg("bit_xor", Immutable, AlwaysCanBeNull),
    agg("bool_and", Immutable, AlwaysCanBeNull),
    agg("bool_or", Immutable, AlwaysCanBeNull),
    scalar("bound_box", Immutable, Strict),
    scalar("box", Immutable, Strict),
    scalar("broadcast", Immutable, Strict),
    scalar("btrim", Immutable, Strict),
    scalar("cardinality", Immutable, Strict),
    scalar("casefold", Immutable, Strict),
    scalar("cash_words", Immutable, Strict),
    scalar("cbrt", Immutable, Strict),
    scalar("ceil", Immutable, Strict),
    scalar("ceiling", Immutable, Strict),
    scalar("center", Immutable, Strict),
    scalar("char_length", Immutable, Strict),
    scalar("character_length", Immutable, Strict),
    scalar("chr", Immutable, Strict),
    scalar("circle", Immutable, Strict),
    scalar("coalesce", Immutable, AllArgsNullable),
    scalar("col_description", Stable, AlwaysCanBeNull),
    scalar("concat", Stable, NeverNull),
    scalar("concat_ws", Stable, FirstArgNullable),
    scalar("convert", Stable, Strict),
    scalar("convert_from", Stable, Strict),
    scalar("convert_to", Stable, Strict),
    agg("corr", Immutable, AlwaysCanBeNull),
    scalar("cos", Immutable, Strict),
    scalar("cosd", Immutable, Strict),
    scalar("cosh", Immutable, Strict),
    scalar("cot", Immutable, Strict),
    scalar("cotd", Immutable, Strict),
    agg("count", Immutable, NeverNull),
    agg("covar_pop", Immutable, AlwaysCanBeNull),
    agg("covar_samp", Immutable, AlwaysCanBeNull),
    scalar("crc32", Immutable, Strict),
    scalar("crc32c", Immutable, Strict),
    window("cume_dist", Immutable, NeverNull),
    scalar("current_catalog", Stable, NeverNull),
    scalar("current_database", Stable, NeverNull),
    scalar("current_date", Stable, NeverNull),
    scalar("current_role", Stable, NeverNull),
    scalar("current_schema", Stable, AlwaysCanBeNull),
    scalar("current_schemas", Stable, Strict),
    scalar("current_setting", Stable, AlwaysCanBeNull),
    scalar("current_time", Stable, NeverNull),
    scalar("current_timestamp", Stable, NeverNull),
    scalar("current_user", Stable, NeverNull),
    scalar("date_add", MixedImmutableStable, Strict),
    scalar("date_bin", Immutable, Strict),
    scalar("date_part", MixedImmutableStable, Strict),
    scalar("date_subtract", MixedImmutableStable, Strict),
    scalar("date_trunc", MixedImmutableStable, Strict),
    scalar("datemultirange", Immutable, Strict),
    scalar("daterange", Immutable, Strict),
    scalar("decode", Immutable, Strict),
    scalar("degrees", Immutable, Strict),
    window("dense_rank", Immutable, NeverNull),
    scalar("diagonal", Immutable, Strict),
    scalar("diameter", Immutable, Strict),
    scalar("div", Immutable, Strict),
    scalar("encode", Immutable, Strict),
    scalar("enum_first", Stable, AlwaysCanBeNull),
    scalar("enum_last", Stable, AlwaysCanBeNull),
    scalar("enum_range", Stable, AlwaysCanBeNull),
    scalar("erf", Immutable, Strict),
    scalar("erfc", Immutable, Strict),
    scalar("error_on_null", Immutable, NeverNull),
    agg("every", Immutable, AlwaysCanBeNull),
    scalar("exp", Immutable, Strict),
    scalar("extract", MixedImmutableStable, Strict),
    scalar("factorial", Immutable, Strict),
    scalar("family", Immutable, Strict),
    window("first_value", Immutable, AlwaysCanBeNull),
    scalar("floor", Immutable, Strict),
    scalar("format", Stable, FirstArgNullable),
    scalar("format_type", Stable, AlwaysCanBeNull),
    scalar("gamma", Immutable, Strict),
    scalar("gcd", Immutable, Strict),
    srf("generate_series", MixedImmutableStable),
    srf("generate_subscripts", Immutable),
    scalar("get_bit", Immutable, Strict),
    scalar("get_byte", Immutable, Strict),
    scalar("get_current_ts_config", Stable, NeverNull),
    scalar("getdatabaseencoding", Stable, NeverNull),
    scalar("getpgusername", Stable, NeverNull),
    scalar("greatest", Immutable, AllArgsNullable),
    scalar("grouping", Immutable, NeverNull),
    scalar("has_any_column_privilege", Stable, AlwaysCanBeNull),
    scalar("has_column_privilege", Stable, AlwaysCanBeNull),
    scalar("has_database_privilege", Stable, AlwaysCanBeNull),
    scalar(
        "has_foreign_data_wrapper_privilege",
        Stable,
        AlwaysCanBeNull,
    ),
    scalar("has_function_privilege", Stable, AlwaysCanBeNull),
    scalar("has_language_privilege", Stable, AlwaysCanBeNull),
    scalar("has_largeobject_privilege", Stable, AlwaysCanBeNull),
    scalar("has_parameter_privilege", Stable, Strict),
    scalar("has_schema_privilege", Stable, AlwaysCanBeNull),
    scalar("has_sequence_privilege", Stable, AlwaysCanBeNull),
    scalar("has_server_privilege", Stable, AlwaysCanBeNull),
    scalar("has_table_privilege", Stable, AlwaysCanBeNull),
    scalar("has_tablespace_privilege", Stable, AlwaysCanBeNull),
    scalar("has_type_privilege", Stable, AlwaysCanBeNull),
    scalar("hashtext", Immutable, Strict),
    scalar("hashtextextended", Immutable, Strict),
    scalar("height", Immutable, Strict),
    scalar("host", Immutable, Strict),
    scalar("hostmask", Immutable, Strict),
    scalar("icu_unicode_version", Immutable, AlwaysCanBeNull),
    scalar("inet_client_addr", Stable, AlwaysCanBeNull),
    scalar("inet_client_port", Stable, AlwaysCanBeNull),
    scalar("inet_merge", Immutable, Strict),
    scalar("inet_same_family", Immutable, Strict),
    scalar("inet_server_addr", Stable, AlwaysCanBeNull),
    scalar("inet_server_port", Stable, AlwaysCanBeNull),
    scalar("initcap", Immutable, Strict),
    scalar("int4multirange", Immutable, Strict),
    scalar("int4range", Immutable, Strict),
    scalar("int8multirange", Immutable, Strict),
    scalar("int8range", Immutable, Strict),
    scalar("is_normalized", Immutable, Strict),
    scalar("isclosed", Immutable, Strict),
    scalar("isempty", Immutable, Strict),
    scalar("isfinite", Immutable, Strict),
    scalar("ishorizontal", Immutable, Strict),
    scalar("isopen", Immutable, Strict),
    scalar("isparallel", Immutable, Strict),
    scalar("isperp", Immutable, Strict),
    scalar("isvertical", Immutable, Strict),
    agg("json_agg", Stable, AlwaysCanBeNull),
    agg("json_agg_strict", Stable, AlwaysCanBeNull),
    srf("json_array_elements", Immutable),
    srf("json_array_elements_text", Immutable),
    scalar("json_array_length", Immutable, Strict),
    scalar("json_build_array", Stable, NeverNull),
    scalar("json_build_object", Stable, NeverNull),
    srf("json_each", Immutable),
    srf("json_each_text", Immutable),
    scalar("json_extract_path", Immutable, AlwaysCanBeNull),
    scalar("json_extract_path_text", Immutable, AlwaysCanBeNull),
    scalar("json_object", Immutable, Strict),
    agg("json_object_agg", Stable, AlwaysCanBeNull),
    agg("json_object_agg_strict", Stable, AlwaysCanBeNull),
    agg("json_object_agg_unique", Stable, AlwaysCanBeNull),
    agg("json_object_agg_unique_strict", Stable, AlwaysCanBeNull),
    srf("json_object_keys", Immutable),
    scalar("json_populate_record", Stable, AlwaysCanBeNull),
    srf("json_populate_recordset", Stable),
    scalar("json_strip_nulls", Immutable, Strict),
    scalar("json_to_record", Stable, AlwaysCanBeNull),
    srf("json_to_recordset", Stable),
    scalar("json_to_tsvector", MixedImmutableStable, Strict),
    scalar("json_typeof", Immutable, Strict),
    agg("jsonb_agg", Stable, AlwaysCanBeNull),
    agg("jsonb_agg_strict", Stable, AlwaysCanBeNull),
    srf("jsonb_array_elements", Immutable),
    srf("jsonb_array_elements_text", Immutable),
    scalar("jsonb_array_length", Immutable, Strict),
    scalar("jsonb_build_array", Stable, NeverNull),
    scalar("jsonb_build_object", Stable, NeverNull),
    srf("jsonb_each", Immutable),
    srf("jsonb_each_text", Immutable),
    scalar("jsonb_extract_path", Immutable, AlwaysCanBeNull),
    scalar("jsonb_extract_path_text", Immutable, AlwaysCanBeNull),
    scalar("jsonb_insert", Immutable, Strict),
    scalar("jsonb_object", Immutable, Strict),
    agg("jsonb_object_agg", Immutable, AlwaysCanBeNull),
    agg("jsonb_object_agg_strict", Immutable, AlwaysCanBeNull),
    agg("jsonb_object_agg_unique", Immutable, AlwaysCanBeNull),
    agg("jsonb_object_agg_unique_strict", Immutable, AlwaysCanBeNull),
    srf("jsonb_object_keys", Immutable),
    scalar("jsonb_path_exists", Immutable, AlwaysCanBeNull),
    scalar("jsonb_path_exists_tz", Stable, AlwaysCanBeNull),
    scalar("jsonb_path_match", Immutable, AlwaysCanBeNull),
    scalar("jsonb_path_match_tz", Stable, AlwaysCanBeNull),
    srf("jsonb_path_query", Immutable),
    scalar("jsonb_path_query_array", Immutable, Strict),
    scalar("jsonb_path_query_array_tz", Stable, Strict),
    scalar("jsonb_path_query_first", Immutable, AlwaysCanBeNull),
    scalar("jsonb_path_query_first_tz", Stable, AlwaysCanBeNull),
    srf("jsonb_path_query_tz", Stable),
    scalar("jsonb_populate_record", Stable, AlwaysCanBeNull),
    scalar("jsonb_populate_record_valid", Stable, AlwaysCanBeNull),
    srf("jsonb_populate_recordset", Stable),
    scalar("jsonb_pretty", Immutable, Strict),
    scalar("jsonb_set", Immutable, Strict),
    scalar("jsonb_set_lax", Immutable, Strict),
    scalar("jsonb_strip_nulls", Immutable, Strict),
    scalar("jsonb_to_record", Stable, AlwaysCanBeNull),
    srf("jsonb_to_recordset", Stable),
    scalar("jsonb_to_tsvector", MixedImmutableStable, Strict),
    scalar("jsonb_typeof", Immutable, Strict),
    scalar("justify_days", Immutable, Strict),
    scalar("justify_hours", Immutable, Strict),
    scalar("justify_interval", Immutable, Strict),
    window("lag", Immutable, AlwaysCanBeNull),
    window("last_value", Immutable, AlwaysCanBeNull),
    scalar("lcm", Immutable, Strict),
    window("lead", Immutable, AlwaysCanBeNull),
    scalar("least", Immutable, AllArgsNullable),
    scalar("left", Immutable, Strict),
    scalar("length", MixedImmutableStable, Strict),
    scalar("lgamma", Immutable, Strict),
    scalar("like_escape", Immutable, Strict),
    scalar("line", Immutable, Strict),
    scalar("ln", Immutable, Strict),
    scalar("localtime", Stable, NeverNull),
    scalar("localtimestamp", Stable, NeverNull),
    scalar("log", Immutable, Strict),
    scalar("log10", Immutable, Strict),
    // `lower`/`upper` stay `Strict` for text; range overloads are handled in `nullability.rs`.
    scalar("lower", Immutable, Strict),
    scalar("lower_inc", Immutable, Strict),
    scalar("lower_inf", Immutable, Strict),
    scalar("lpad", Immutable, Strict),
    scalar("lseg", Immutable, Strict),
    scalar("ltrim", Immutable, Strict),
    scalar("macaddr8_set7bit", Immutable, Strict),
    scalar("make_date", Immutable, Strict),
    scalar("make_interval", Immutable, Strict),
    scalar("make_time", Immutable, Strict),
    scalar("make_timestamp", Immutable, Strict),
    scalar("make_timestamptz", Stable, Strict),
    scalar("masklen", Immutable, Strict),
    agg("max", Immutable, AlwaysCanBeNull),
    scalar("md5", Immutable, Strict),
    scalar("merge_action", Immutable, NeverNull),
    agg("min", Immutable, AlwaysCanBeNull),
    scalar("min_scale", Immutable, AlwaysCanBeNull),
    scalar("mod", Immutable, Strict),
    agg("mode", Immutable, AlwaysCanBeNull),
    scalar("multirange", Immutable, Strict),
    srf("multirange_minus_multi", Immutable),
    scalar("mxid_age", Stable, Strict),
    scalar("netmask", Immutable, Strict),
    scalar("network", Immutable, Strict),
    scalar("normalize", Immutable, Strict),
    scalar("now", Stable, NeverNull),
    scalar("npoints", Immutable, Strict),
    window("nth_value", Immutable, AlwaysCanBeNull),
    window("ntile", Immutable, Strict),
    scalar("nullif", Immutable, AlwaysCanBeNull),
    scalar("num_nonnulls", Immutable, NeverNull),
    scalar("num_nulls", Immutable, NeverNull),
    scalar("nummultirange", Immutable, Strict),
    scalar("numnode", Immutable, Strict),
    scalar("numrange", Immutable, Strict),
    scalar("obj_description", Stable, AlwaysCanBeNull),
    scalar("octet_length", Immutable, Strict),
    scalar("overlaps", MixedImmutableStable, Strict),
    scalar("overlay", Immutable, Strict),
    scalar("parse_ident", Immutable, Strict),
    scalar("pclose", Immutable, Strict),
    window("percent_rank", Immutable, NeverNull),
    agg("percentile_cont", Immutable, AlwaysCanBeNull),
    agg("percentile_disc", Immutable, AlwaysCanBeNull),
    srf("pg_available_extension_versions", Stable),
    srf("pg_available_extensions", Stable),
    scalar("pg_backend_pid", Stable, NeverNull),
    scalar("pg_basetype", Stable, AlwaysCanBeNull),
    scalar("pg_char_to_encoding", Stable, Strict),
    scalar("pg_client_encoding", Stable, NeverNull),
    scalar("pg_collation_for", Stable, AlwaysCanBeNull),
    scalar("pg_collation_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_column_compression", Stable, AlwaysCanBeNull),
    scalar("pg_column_is_updatable", Stable, Strict),
    scalar("pg_column_size", Stable, Strict),
    scalar("pg_column_toast_chunk_id", Stable, AlwaysCanBeNull),
    scalar("pg_conf_load_time", Stable, AlwaysCanBeNull),
    srf("pg_config", Stable),
    scalar("pg_conversion_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_describe_object", Stable, AlwaysCanBeNull),
    scalar("pg_encoding_max_length", Immutable, AlwaysCanBeNull),
    scalar("pg_encoding_to_char", Stable, Strict),
    srf("pg_extension_update_paths", Stable),
    scalar("pg_filenode_relation", Stable, AlwaysCanBeNull),
    scalar("pg_function_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_get_acl", Stable, AlwaysCanBeNull),
    srf("pg_get_catalog_foreign_keys", Stable),
    scalar("pg_get_constraintdef", Stable, AlwaysCanBeNull),
    scalar("pg_get_expr", Stable, AlwaysCanBeNull),
    scalar("pg_get_function_arg_default", Stable, AlwaysCanBeNull),
    scalar("pg_get_function_arguments", Stable, AlwaysCanBeNull),
    scalar(
        "pg_get_function_identity_arguments",
        Stable,
        AlwaysCanBeNull,
    ),
    scalar("pg_get_function_result", Stable, AlwaysCanBeNull),
    scalar("pg_get_function_sqlbody", Stable, AlwaysCanBeNull),
    scalar("pg_get_functiondef", Stable, AlwaysCanBeNull),
    scalar("pg_get_indexdef", Stable, AlwaysCanBeNull),
    srf("pg_get_keywords", Stable),
    scalar("pg_get_object_address", Stable, Strict),
    scalar("pg_get_partition_constraintdef", Stable, AlwaysCanBeNull),
    scalar("pg_get_partkeydef", Stable, AlwaysCanBeNull),
    srf("pg_get_publication_sequences", Stable),
    srf("pg_get_publication_tables", Stable),
    scalar("pg_get_replica_identity_index", Stable, AlwaysCanBeNull),
    srf("pg_get_replication_slots", Stable),
    scalar("pg_get_ruledef", Stable, AlwaysCanBeNull),
    scalar("pg_get_serial_sequence", Stable, AlwaysCanBeNull),
    scalar("pg_get_statisticsobjdef", Stable, AlwaysCanBeNull),
    scalar("pg_get_statisticsobjdef_columns", Stable, AlwaysCanBeNull),
    scalar(
        "pg_get_statisticsobjdef_expressions",
        Stable,
        AlwaysCanBeNull,
    ),
    scalar("pg_get_triggerdef", Stable, AlwaysCanBeNull),
    scalar("pg_get_userbyid", Stable, AlwaysCanBeNull),
    scalar("pg_get_viewdef", Stable, AlwaysCanBeNull),
    scalar("pg_has_role", Stable, Strict),
    scalar("pg_identify_object", Stable, Strict),
    scalar("pg_identify_object_as_address", Stable, Strict),
    scalar("pg_index_column_has_property", Stable, AlwaysCanBeNull),
    scalar("pg_index_has_property", Stable, AlwaysCanBeNull),
    scalar("pg_indexam_has_property", Stable, AlwaysCanBeNull),
    scalar("pg_indexam_progress_phasename", Immutable, AlwaysCanBeNull),
    scalar("pg_input_error_info", Stable, AlwaysCanBeNull),
    scalar("pg_input_is_valid", Stable, Strict),
    scalar("pg_is_other_temp_schema", Stable, Strict),
    srf("pg_listening_channels", Stable),
    scalar("pg_lsn", Immutable, Strict),
    srf("pg_mcv_list_items", Stable),
    scalar("pg_my_temp_schema", Stable, NeverNull),
    scalar("pg_numa_available", Stable, NeverNull),
    scalar("pg_opclass_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_operator_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_opfamily_is_visible", Stable, AlwaysCanBeNull),
    srf("pg_options_to_table", Stable),
    scalar("pg_partition_root", Immutable, AlwaysCanBeNull),
    scalar("pg_postmaster_start_time", Stable, NeverNull),
    scalar("pg_relation_filenode", Stable, AlwaysCanBeNull),
    scalar("pg_relation_filepath", Stable, AlwaysCanBeNull),
    scalar("pg_relation_is_publishable", Stable, AlwaysCanBeNull),
    scalar("pg_relation_is_updatable", Stable, Strict),
    scalar("pg_replication_origin_oid", Stable, AlwaysCanBeNull),
    scalar("pg_sequence_parameters", Stable, Strict),
    scalar("pg_settings_get_flags", Stable, AlwaysCanBeNull),
    srf("pg_show_all_settings", Stable),
    scalar("pg_size_bytes", Immutable, Strict),
    scalar("pg_size_pretty", Immutable, Strict),
    srf("pg_snapshot_xip", Immutable),
    scalar("pg_snapshot_xmax", Immutable, Strict),
    scalar("pg_snapshot_xmin", Immutable, Strict),
    scalar("pg_split_walfile_name", Stable, Strict),
    scalar("pg_statistics_obj_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_table_is_visible", Stable, AlwaysCanBeNull),
    srf("pg_tablespace_databases", Stable),
    scalar("pg_tablespace_location", Stable, AlwaysCanBeNull),
    srf("pg_timezone_abbrevs_abbrevs", Stable),
    srf("pg_timezone_abbrevs_zone", Stable),
    srf("pg_timezone_names", Stable),
    scalar("pg_trigger_depth", Stable, NeverNull),
    scalar("pg_ts_config_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_ts_dict_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_ts_parser_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_ts_template_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_type_is_visible", Stable, AlwaysCanBeNull),
    scalar("pg_typeof", Stable, NeverNull),
    scalar("pg_visible_in_snapshot", Immutable, Strict),
    scalar("pg_wal_lsn_diff", Immutable, Strict),
    scalar("pg_walfile_name", Immutable, Strict),
    scalar("pg_walfile_name_offset", Immutable, Strict),
    scalar("phraseto_tsquery", MixedImmutableStable, Strict),
    scalar("pi", Immutable, NeverNull),
    scalar("plainto_tsquery", MixedImmutableStable, Strict),
    scalar("point", Immutable, Strict),
    scalar("polygon", Immutable, Strict),
    scalar("popen", Immutable, Strict),
    scalar("position", Immutable, Strict),
    scalar("pow", Immutable, Strict),
    scalar("power", Immutable, Strict),
    scalar("querytree", Immutable, Strict),
    scalar("quote_ident", Immutable, Strict),
    scalar("quote_literal", MixedImmutableStable, Strict),
    scalar("quote_nullable", MixedImmutableStable, NeverNull),
    scalar("radians", Immutable, Strict),
    scalar("radius", Immutable, Strict),
    agg("range_agg", Immutable, AlwaysCanBeNull),
    agg("range_intersect_agg", Immutable, AlwaysCanBeNull),
    scalar("range_merge", Immutable, Strict),
    srf("range_minus_multi", Immutable),
    window("rank", Immutable, NeverNull),
    scalar("regexp_count", Immutable, Strict),
    scalar("regexp_instr", Immutable, Strict),
    scalar("regexp_like", Immutable, Strict),
    scalar("regexp_match", Immutable, AlwaysCanBeNull),
    srf("regexp_matches", Immutable),
    scalar("regexp_replace", Immutable, Strict),
    scalar("regexp_split_to_array", Immutable, Strict),
    srf("regexp_split_to_table", Immutable),
    scalar("regexp_substr", Immutable, AlwaysCanBeNull),
    agg("regr_avgx", Immutable, AlwaysCanBeNull),
    agg("regr_avgy", Immutable, AlwaysCanBeNull),
    agg("regr_count", Immutable, NeverNull),
    agg("regr_intercept", Immutable, AlwaysCanBeNull),
    agg("regr_r2", Immutable, AlwaysCanBeNull),
    agg("regr_slope", Immutable, AlwaysCanBeNull),
    agg("regr_sxx", Immutable, AlwaysCanBeNull),
    agg("regr_sxy", Immutable, AlwaysCanBeNull),
    agg("regr_syy", Immutable, AlwaysCanBeNull),
    scalar("repeat", Immutable, Strict),
    scalar("replace", Immutable, Strict),
    scalar("reverse", Immutable, Strict),
    scalar("right", Immutable, Strict),
    scalar("round", Immutable, Strict),
    window("row_number", Immutable, NeverNull),
    scalar("row_security_active", Stable, Strict),
    scalar("row_to_json", Stable, Strict),
    scalar("rpad", Immutable, Strict),
    scalar("rtrim", Immutable, Strict),
    scalar("satisfies_hash_partition", Immutable, AlwaysCanBeNull),
    scalar("scale", Immutable, AlwaysCanBeNull),
    scalar("session_user", Stable, NeverNull),
    scalar("set_bit", Immutable, Strict),
    scalar("set_byte", Immutable, Strict),
    scalar("set_masklen", Immutable, Strict),
    scalar("setweight", Immutable, Strict),
    scalar("sha224", Immutable, Strict),
    scalar("sha256", Immutable, Strict),
    scalar("sha384", Immutable, Strict),
    scalar("sha512", Immutable, Strict),
    scalar("shobj_description", Stable, AlwaysCanBeNull),
    scalar("sign", Immutable, Strict),
    scalar("similar_escape", Immutable, AlwaysCanBeNull),
    scalar("similar_to_escape", Immutable, Strict),
    scalar("sin", Immutable, Strict),
    scalar("sind", Immutable, Strict),
    scalar("sinh", Immutable, Strict),
    scalar("slope", Immutable, Strict),
    scalar("split_part", Immutable, Strict),
    scalar("sqrt", Immutable, Strict),
    scalar("starts_with", Immutable, Strict),
    agg("stddev", Immutable, AlwaysCanBeNull),
    agg("stddev_pop", Immutable, AlwaysCanBeNull),
    agg("stddev_samp", Immutable, AlwaysCanBeNull),
    agg("string_agg", Immutable, AlwaysCanBeNull),
    scalar("string_to_array", Immutable, FirstArgNullable),
    srf("string_to_table", Immutable),
    scalar("strip", Immutable, Strict),
    scalar("strpos", Immutable, Strict),
    scalar("substr", Immutable, Strict),
    scalar("substring", Immutable, AlwaysCanBeNull),
    agg("sum", Immutable, AlwaysCanBeNull),
    scalar("system_user", Stable, AlwaysCanBeNull),
    scalar("tan", Immutable, Strict),
    scalar("tand", Immutable, Strict),
    scalar("tanh", Immutable, Strict),
    scalar("text", Immutable, Strict),
    scalar("tid_block", Immutable, Strict),
    scalar("tid_offset", Immutable, Strict),
    scalar("timestamp", MixedImmutableStable, Strict),
    scalar("timestamptz", MixedImmutableStable, Strict),
    scalar("timezone", MixedImmutableStable, Strict),
    scalar("to_ascii", Immutable, Strict),
    scalar("to_bin", Immutable, Strict),
    scalar("to_char", Stable, AlwaysCanBeNull),
    scalar("to_date", Stable, Strict),
    scalar("to_hex", Immutable, Strict),
    scalar("to_json", Stable, Strict),
    scalar("to_jsonb", Stable, Strict),
    scalar("to_number", Stable, Strict),
    scalar("to_oct", Immutable, Strict),
    scalar("to_regclass", Stable, AlwaysCanBeNull),
    scalar("to_regcollation", Stable, AlwaysCanBeNull),
    scalar("to_regdatabase", Stable, AlwaysCanBeNull),
    scalar("to_regnamespace", Stable, AlwaysCanBeNull),
    scalar("to_regoper", Stable, AlwaysCanBeNull),
    scalar("to_regoperator", Stable, AlwaysCanBeNull),
    scalar("to_regproc", Stable, AlwaysCanBeNull),
    scalar("to_regprocedure", Stable, AlwaysCanBeNull),
    scalar("to_regrole", Stable, AlwaysCanBeNull),
    scalar("to_regtype", Stable, AlwaysCanBeNull),
    scalar("to_regtypemod", Stable, AlwaysCanBeNull),
    scalar("to_timestamp", MixedImmutableStable, Strict),
    scalar("to_tsquery", MixedImmutableStable, Strict),
    scalar("to_tsvector", MixedImmutableStable, Strict),
    scalar("transaction_timestamp", Stable, NeverNull),
    scalar("translate", Immutable, Strict),
    scalar("trim", Immutable, Strict),
    scalar("trim_array", Immutable, Strict),
    scalar("trim_scale", Immutable, Strict),
    scalar("trunc", Immutable, Strict),
    srf("ts_debug", Stable),
    scalar("ts_delete", Immutable, Strict),
    scalar("ts_filter", Immutable, Strict),
    scalar("ts_headline", MixedImmutableStable, Strict),
    scalar("ts_lexize", Immutable, AlwaysCanBeNull),
    srf("ts_parse", MixedImmutableStable),
    scalar("ts_rank", Immutable, Strict),
    scalar("ts_rank_cd", Immutable, Strict),
    srf("ts_token_type", MixedImmutableStable),
    scalar("tsmultirange", Immutable, Strict),
    scalar("tsquery_phrase", Immutable, Strict),
    scalar("tsrange", Immutable, Strict),
    scalar("tstzmultirange", Immutable, Strict),
    scalar("tstzrange", Immutable, Strict),
    scalar("tsvector_concat", Immutable, Strict),
    scalar("tsvector_to_array", Immutable, Strict),
    srf("txid_snapshot_xip", Immutable),
    scalar("txid_snapshot_xmax", Immutable, Strict),
    scalar("txid_snapshot_xmin", Immutable, Strict),
    scalar("txid_visible_in_snapshot", Immutable, Strict),
    scalar("unicode_assigned", Immutable, Strict),
    scalar("unicode_version", Immutable, NeverNull),
    scalar("unistr", Immutable, Strict),
    srf("unnest", Immutable),
    // `lower`/`upper` stay `Strict` for text; range overloads are handled in `nullability.rs`.
    scalar("upper", Immutable, Strict),
    scalar("upper_inc", Immutable, Strict),
    scalar("upper_inf", Immutable, Strict),
    scalar("uuid_extract_timestamp", Immutable, AlwaysCanBeNull),
    scalar("uuid_extract_version", Immutable, AlwaysCanBeNull),
    agg("var_pop", Immutable, AlwaysCanBeNull),
    agg("var_samp", Immutable, AlwaysCanBeNull),
    agg("variance", Immutable, AlwaysCanBeNull),
    scalar("version", Stable, NeverNull),
    scalar("websearch_to_tsquery", MixedImmutableStable, Strict),
    scalar("width", Immutable, Strict),
    scalar("width_bucket", Immutable, Strict),
    scalar("xml_is_well_formed", Stable, Strict),
    scalar("xml_is_well_formed_content", Immutable, Strict),
    scalar("xml_is_well_formed_document", Immutable, Strict),
    agg("xmlagg", Immutable, AlwaysCanBeNull),
    scalar("xmlcomment", Immutable, Strict),
    scalar("xmlexists", Immutable, Strict),
    scalar("xmltext", Immutable, Strict),
    scalar("xmlvalidate", Immutable, Strict),
    scalar("xpath", Immutable, Strict),
    scalar("xpath_exists", Immutable, Strict),
];

fn normalize_pg_catalog_name(raw_name: &str) -> Option<std::borrow::Cow<'_, str>> {
    let lower = if raw_name.bytes().any(|b| b.is_ascii_uppercase()) {
        std::borrow::Cow::Owned(raw_name.to_ascii_lowercase())
    } else {
        std::borrow::Cow::Borrowed(raw_name)
    };
    let stripped = match &lower {
        std::borrow::Cow::Borrowed(s) => {
            let base = s.strip_prefix("pg_catalog.").unwrap_or(s);
            if base.contains('.') {
                return None;
            }
            std::borrow::Cow::Borrowed(base)
        }
        std::borrow::Cow::Owned(s) => {
            let base = s.strip_prefix("pg_catalog.").unwrap_or(s.as_str());
            if base.contains('.') {
                return None;
            }
            std::borrow::Cow::Owned(base.to_owned())
        }
    };
    Some(stripped)
}

/// Binary-search `BUILTIN_FUNC_TABLE` for an unqualified or `pg_catalog.`-qualified built-in name.
pub fn lookup_builtin(raw_name: &str) -> Option<&'static BuiltinFuncMeta> {
    let base = normalize_pg_catalog_name(raw_name)?;
    BUILTIN_FUNC_TABLE
        .binary_search_by_key(&base.as_ref(), |m| m.name)
        .ok()
        .map(|idx| &BUILTIN_FUNC_TABLE[idx])
}

/// Returns `true` if `raw_name` is a deceptively `STABLE` (or mixed `i`/`v`) PG built-in trap.
pub fn is_deceptive_stable_builtin(raw_name: &str) -> bool {
    let Some(base) = normalize_pg_catalog_name(raw_name) else {
        return false;
    };
    DECEPTIVE_STABLE_BUILTINS
        .binary_search(&base.as_ref())
        .is_ok()
}

/// Returns `true` if `raw_name` mutates session state across pooled connections.
///
/// Matches the final bare identifier after any schema prefix (so contrib `public.dblink_connect`
/// or `extensions.dblink_connect` are caught) as well as all `lo_*` large-object descriptors.
pub fn is_session_mutating_builtin(raw_name: &str) -> bool {
    let base = raw_name
        .rsplit('.')
        .next()
        .unwrap_or(raw_name)
        .to_ascii_lowercase();
    base.starts_with("lo_")
        || SESSION_MUTATING_BUILTINS
            .binary_search(&base.as_str())
            .is_ok()
}

#[cfg(test)]
mod tests {
    use super::{
        agg, is_deceptive_stable_builtin, is_session_mutating_builtin, lookup_builtin, scalar, srf,
        window, BuiltinKind, BuiltinVolatility, NullabilityRule, BUILTIN_FUNC_TABLE,
        DECEPTIVE_STABLE_BUILTINS, SESSION_MUTATING_BUILTINS,
    };

    #[test]
    fn builtin_tables_are_strictly_sorted_disjoint_and_consistent() {
        // Exercise const constructors at runtime so llvm-cov instruments them.
        assert_eq!(
            scalar("abs", BuiltinVolatility::Immutable, NullabilityRule::Strict).kind,
            BuiltinKind::Scalar
        );
        assert_eq!(
            agg(
                "count",
                BuiltinVolatility::Immutable,
                NullabilityRule::NeverNull
            )
            .kind,
            BuiltinKind::Aggregate
        );
        assert_eq!(
            window(
                "ntile",
                BuiltinVolatility::Immutable,
                NullabilityRule::Strict
            )
            .kind,
            BuiltinKind::Window
        );
        assert_eq!(
            srf("unnest", BuiltinVolatility::Immutable).nullability,
            NullabilityRule::AlwaysCanBeNull
        );

        assert_eq!(BUILTIN_FUNC_TABLE.len(), 562);
        assert_eq!(DECEPTIVE_STABLE_BUILTINS.len(), 10);
        assert_eq!(SESSION_MUTATING_BUILTINS.len(), 15);

        for pair in BUILTIN_FUNC_TABLE.windows(2) {
            assert!(
                pair[0].name < pair[1].name,
                "BUILTIN_FUNC_TABLE out of order or duplicate: {:?} >= {:?}",
                pair[0].name,
                pair[1].name
            );
        }
        for pair in DECEPTIVE_STABLE_BUILTINS.windows(2) {
            assert!(
                pair[0] < pair[1],
                "DECEPTIVE_STABLE_BUILTINS out of order or duplicate: {:?} >= {:?}",
                pair[0],
                pair[1]
            );
        }
        for pair in SESSION_MUTATING_BUILTINS.windows(2) {
            assert!(
                pair[0] < pair[1],
                "SESSION_MUTATING_BUILTINS out of order or duplicate: {:?} >= {:?}",
                pair[0],
                pair[1]
            );
        }

        // Pairwise disjointness across all three tables.
        for &name in DECEPTIVE_STABLE_BUILTINS {
            assert!(
                lookup_builtin(name).is_none(),
                "deceptive stable `{name}` must not be in BUILTIN_FUNC_TABLE"
            );
            assert!(
                !is_session_mutating_builtin(name),
                "deceptive stable `{name}` must not be in SESSION_MUTATING_BUILTINS"
            );
        }
        for &name in SESSION_MUTATING_BUILTINS {
            assert!(
                lookup_builtin(name).is_none(),
                "session mutator `{name}` must not be in BUILTIN_FUNC_TABLE"
            );
            assert!(
                !is_deceptive_stable_builtin(name),
                "session mutator `{name}` must not be in DECEPTIVE_STABLE_BUILTINS"
            );
        }

        // Aggregate and SRF nullability invariants.
        for meta in BUILTIN_FUNC_TABLE {
            match meta.kind {
                BuiltinKind::Aggregate => assert!(
                    matches!(
                        meta.nullability,
                        NullabilityRule::NeverNull | NullabilityRule::AlwaysCanBeNull
                    ),
                    "aggregate `{}` must be NeverNull or AlwaysCanBeNull",
                    meta.name
                ),
                BuiltinKind::SetReturning => assert_eq!(
                    meta.nullability,
                    NullabilityRule::AlwaysCanBeNull,
                    "SRF `{}` must be AlwaysCanBeNull",
                    meta.name
                ),
                BuiltinKind::Scalar | BuiltinKind::Window => {}
            }
        }

        // `ntile` soundness fix (proisstrict = true, pronargs = 1).
        let ntile = lookup_builtin("ntile").unwrap();
        assert_eq!(ntile.kind, BuiltinKind::Window);
        assert_eq!(ntile.volatility, BuiltinVolatility::Immutable);
        assert_eq!(ntile.nullability, NullabilityRule::Strict);

        // Dead `isnan` stays excluded.
        assert!(lookup_builtin("isnan").is_none());
    }

    #[test]
    fn lookup_and_classification_helpers_handle_schemas_case_and_as_str() {
        assert_eq!(BuiltinKind::Scalar.as_str(), "scalar");
        assert_eq!(BuiltinKind::Aggregate.as_str(), "aggregate");
        assert_eq!(BuiltinKind::Window.as_str(), "window");
        assert_eq!(BuiltinKind::SetReturning.as_str(), "set_returning");

        assert_eq!(BuiltinVolatility::Immutable.as_str(), "immutable");
        assert_eq!(
            BuiltinVolatility::MixedImmutableStable.as_str(),
            "mixed_immutable_stable"
        );
        assert_eq!(BuiltinVolatility::Stable.as_str(), "stable");

        assert_eq!(NullabilityRule::NeverNull.as_str(), "never_null");
        assert_eq!(NullabilityRule::Strict.as_str(), "strict");
        assert_eq!(
            NullabilityRule::AllArgsNullable.as_str(),
            "all_args_nullable"
        );
        assert_eq!(
            NullabilityRule::FirstArgNullable.as_str(),
            "first_arg_nullable"
        );
        assert_eq!(
            NullabilityRule::AlwaysCanBeNull.as_str(),
            "always_can_be_null"
        );

        assert!(lookup_builtin("PG_CATALOG.LOWER").is_some());
        assert!(lookup_builtin("has_database_privilege").is_some());
        assert!(lookup_builtin("other_schema.lower").is_none());

        assert!(is_deceptive_stable_builtin("statement_timestamp"));
        assert!(is_deceptive_stable_builtin(
            "PG_CATALOG.TXID_CURRENT_SNAPSHOT"
        ));
        assert!(!is_deceptive_stable_builtin("custom.statement_timestamp"));
        assert!(!is_deceptive_stable_builtin("now"));

        assert!(is_session_mutating_builtin("loread"));
        assert!(is_session_mutating_builtin("LOWRITE"));
        assert!(is_session_mutating_builtin("lo_open"));
        assert!(is_session_mutating_builtin("pg_catalog.lo_unlink"));
        assert!(is_session_mutating_builtin("public.dblink_connect"));
        assert!(is_session_mutating_builtin("extensions.dblink_connect_u"));
        assert!(is_session_mutating_builtin(
            "pg_replication_origin_session_setup"
        ));
        assert!(is_session_mutating_builtin("setseed"));
        assert!(!is_session_mutating_builtin("lower"));
        assert!(!is_session_mutating_builtin("set_config"));
    }
}
