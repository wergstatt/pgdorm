"""PostgreSQL 18/19 built-in function catalog, volatility, nullability, and session guardrails."""

from dataclasses import dataclass

from pgdorm.model._expr._errors import QueryBuildError

# Tuple of (kind, volatility, nullability, space-separated function names).
BUILTIN_GROUPS: tuple[tuple[str, str, str, str], ...] = (
    (
        "aggregate",
        "immutable",
        "always_can_be_null",
        "any_value array_agg avg bit_and bit_or bit_xor bool_and bool_or corr covar_pop "
        "covar_samp every jsonb_object_agg jsonb_object_agg_strict jsonb_object_agg_unique "
        "jsonb_object_agg_unique_strict max min mode percentile_cont percentile_disc range_agg "
        "range_intersect_agg regr_avgx regr_avgy regr_count regr_intercept regr_r2 regr_slope "
        "regr_sxx regr_sxy regr_syy stddev stddev_pop stddev_samp string_agg sum var_pop "
        "var_samp variance xmlagg",
    ),
    ("aggregate", "immutable", "never_null", "count"),
    (
        "aggregate",
        "stable",
        "always_can_be_null",
        "json_agg json_agg_strict json_object_agg json_object_agg_strict json_object_agg_unique "
        "json_object_agg_unique_strict jsonb_agg jsonb_agg_strict",
    ),
    ("scalar", "immutable", "all_args_nullable", "coalesce greatest least"),
    (
        "scalar",
        "immutable",
        "always_can_be_null",
        "abbrev acos acosd acosh area array_dims array_fill array_length array_lower "
        "array_ndims array_position array_positions array_reverse array_sort array_to_tsvector "
        "array_upper ascii asin asind asinh atan atan2 atan2d atand atanh bit_count bit_length "
        "box broadcast cardinality casefold cash_words cbrt center chr circle cos cosd cosh cot "
        "cotd crc32 crc32c date_bin datemultirange daterange decode degrees diagonal diameter "
        "div encode erf erfc error_on_null exp factorial family gamma gcd get_bit get_byte "
        "height host hostmask icu_unicode_version initcap int4multirange int4range "
        "int8multirange int8range is_normalized isclosed isempty isfinite ishorizontal isopen "
        "isparallel isperp isvertical json_array_length json_object json_strip_nulls "
        "json_typeof jsonb_array_length jsonb_insert jsonb_object jsonb_path_exists "
        "jsonb_path_match jsonb_path_query_array jsonb_path_query_first jsonb_pretty jsonb_set "
        "jsonb_set_lax jsonb_strip_nulls jsonb_typeof justify_days justify_hours "
        "justify_interval lcm lgamma like_escape line ln log log10 lower_inc lower_inf lpad "
        "lseg macaddr8_set7bit make_date make_interval make_time make_timestamp masklen "
        "min_scale mod multirange netmask network normalize npoints nullif num_nonnulls "
        "num_nulls nummultirange numnode numrange overlay parse_ident pclose "
        "pg_encoding_max_length pg_indexam_progress_phasename pg_lsn pg_partition_root "
        "pg_size_bytes pg_size_pretty pg_snapshot_xmax pg_snapshot_xmin pg_visible_in_snapshot "
        "pg_wal_lsn_diff pg_walfile_name pg_walfile_name_offset pi point polygon popen position "
        "pow querytree quote_ident radians radius range_merge regexp_count regexp_instr "
        "regexp_like regexp_match regexp_split_to_array regexp_substr repeat reverse rpad "
        "satisfies_hash_partition scale set_bit set_byte set_masklen sha224 sha256 sha384 "
        "sha512 sign similar_escape similar_to_escape sin sind sinh slope split_part "
        "string_to_array strip strpos substring tan tand tanh text tid_block tid_offset "
        "to_ascii to_bin to_hex to_oct translate trim_array trim_scale ts_delete ts_filter "
        "ts_lexize tsmultirange tsquery_phrase tsrange tstzmultirange tstzrange "
        "tsvector_to_array txid_snapshot_xmax txid_snapshot_xmin txid_visible_in_snapshot "
        "unicode_assigned unicode_version unistr upper_inc upper_inf uuid_extract_timestamp "
        "uuid_extract_version width width_bucket xml_is_well_formed_content "
        "xml_is_well_formed_document xmlcomment xmlexists xmltext xmlvalidate xpath "
        "xpath_exists",
    ),
    ("scalar", "immutable", "first_arg_nullable", "array_remove array_replace"),
    ("scalar", "immutable", "never_null", "grouping"),
    (
        "scalar",
        "immutable",
        "strict_any_arg_null",
        "abs btrim ceil ceiling char_length character_length floor left lower ltrim md5 "
        "octet_length power regexp_replace replace right round rtrim setweight sqrt substr trim "
        "trunc ts_rank ts_rank_cd upper",
    ),
    (
        "scalar",
        "mixed_immutable_stable",
        "always_can_be_null",
        "age date_add date_part date_subtract extract json_to_tsvector jsonb_to_tsvector "
        "overlaps quote_literal quote_nullable timestamp timestamptz timezone ts_headline",
    ),
    (
        "scalar",
        "mixed_immutable_stable",
        "strict_any_arg_null",
        "date_trunc length phraseto_tsquery plainto_tsquery to_timestamp to_tsquery to_tsvector "
        "websearch_to_tsquery",
    ),
    (
        "scalar",
        "stable",
        "always_can_be_null",
        "array_to_json array_to_string col_description convert convert_from convert_to "
        "current_database current_schema current_schemas current_setting current_user "
        "enum_first enum_last enum_range format format_type get_current_ts_config "
        "getdatabaseencoding getpgusername has_any_column_privilege has_column_privilege "
        "has_database_privilege has_foreign_data_wrapper_privilege has_function_privilege "
        "has_language_privilege has_largeobject_privilege has_parameter_privilege "
        "has_schema_privilege has_sequence_privilege has_server_privilege has_table_privilege "
        "has_tablespace_privilege has_type_privilege inet_client_addr inet_client_port "
        "inet_server_addr inet_server_port json_build_array json_populate_record json_to_record "
        "jsonb_path_exists_tz jsonb_path_match_tz jsonb_path_query_array_tz "
        "jsonb_path_query_first_tz jsonb_populate_record jsonb_populate_record_valid "
        "jsonb_to_record make_timestamptz mxid_age obj_description pg_backend_pid pg_basetype "
        "pg_char_to_encoding pg_client_encoding pg_collation_for pg_collation_is_visible "
        "pg_column_compression pg_column_is_updatable pg_column_size pg_column_toast_chunk_id "
        "pg_conf_load_time pg_conversion_is_visible pg_current_snapshot pg_current_xact_id "
        "pg_describe_object pg_encoding_to_char pg_filenode_relation pg_function_is_visible "
        "pg_get_acl pg_get_constraintdef pg_get_expr pg_get_function_arg_default "
        "pg_get_function_arguments pg_get_function_identity_arguments pg_get_function_result "
        "pg_get_function_sqlbody pg_get_functiondef pg_get_indexdef pg_get_object_address "
        "pg_get_partition_constraintdef pg_get_partkeydef pg_get_replica_identity_index "
        "pg_get_ruledef pg_get_serial_sequence pg_get_statisticsobjdef "
        "pg_get_statisticsobjdef_columns pg_get_statisticsobjdef_expressions pg_get_triggerdef "
        "pg_get_userbyid pg_get_viewdef pg_has_role pg_identify_object "
        "pg_identify_object_as_address pg_index_column_has_property pg_index_has_property "
        "pg_indexam_has_property pg_input_error_info pg_input_is_valid pg_is_other_temp_schema "
        "pg_my_temp_schema pg_numa_available pg_opclass_is_visible pg_operator_is_visible "
        "pg_opfamily_is_visible pg_postmaster_start_time pg_relation_filenode "
        "pg_relation_filepath pg_relation_is_publishable pg_relation_is_updatable "
        "pg_replication_origin_oid pg_sequence_parameters pg_settings_get_flags "
        "pg_split_walfile_name pg_statistics_obj_is_visible pg_table_is_visible "
        "pg_tablespace_location pg_trigger_depth pg_ts_config_is_visible pg_ts_dict_is_visible "
        "pg_ts_parser_is_visible pg_ts_template_is_visible pg_type_is_visible pg_typeof "
        "row_security_active session_user shobj_description statement_timestamp system_user "
        "to_char to_date to_json to_number to_regclass to_regcollation to_regdatabase "
        "to_regnamespace to_regoper to_regoperator to_regproc to_regprocedure to_regrole "
        "to_regtype to_regtypemod transaction_timestamp txid_current txid_current_snapshot "
        "version xml_is_well_formed",
    ),
    ("scalar", "stable", "first_arg_nullable", "concat_ws"),
    (
        "scalar",
        "stable",
        "never_null",
        "concat current_catalog current_date current_role current_time current_timestamp "
        "json_build_object jsonb_build_array jsonb_build_object localtime localtimestamp "
        "merge_action now",
    ),
    ("scalar", "stable", "strict_any_arg_null", "row_to_json to_jsonb"),
    (
        "set_returning",
        "immutable",
        "always_can_be_null",
        "generate_subscripts json_array_elements json_array_elements_text json_each "
        "json_each_text json_object_keys jsonb_array_elements jsonb_array_elements_text "
        "jsonb_each jsonb_each_text jsonb_object_keys jsonb_path_query multirange_minus_multi "
        "pg_snapshot_xip range_minus_multi regexp_matches regexp_split_to_table string_to_table "
        "txid_snapshot_xip unnest",
    ),
    (
        "set_returning",
        "mixed_immutable_stable",
        "always_can_be_null",
        "generate_series ts_parse ts_token_type",
    ),
    (
        "set_returning",
        "stable",
        "always_can_be_null",
        "aclexplode json_populate_recordset json_to_recordset jsonb_path_query_tz "
        "jsonb_populate_recordset jsonb_to_recordset pg_available_extension_versions "
        "pg_available_extensions pg_config pg_cursor pg_extension_update_paths "
        "pg_get_catalog_foreign_keys pg_get_keywords pg_get_publication_sequences "
        "pg_get_publication_tables pg_get_replication_slots pg_listening_channels "
        "pg_mcv_list_items pg_options_to_table pg_prepared_statement pg_show_all_settings "
        "pg_tablespace_databases pg_timezone_abbrevs_abbrevs pg_timezone_abbrevs_zone "
        "pg_timezone_names ts_debug",
    ),
    (
        "window",
        "immutable",
        "always_can_be_null",
        "first_value lag last_value lead nth_value ntile",
    ),
    ("window", "immutable", "never_null", "cume_dist dense_rank percent_rank rank row_number"),
)


@dataclass(frozen=True, kw_only=True, slots=True)
class BuiltinFunc:
    """Metadata for a PostgreSQL built-in function (pg_catalog.pg_proc parity)."""

    name: str
    kind: str  # "scalar" | "aggregate" | "window" | "set_returning"
    volatility: str  # "immutable" | "stable" | "mixed_immutable_stable"
    nullability: str  # "never_null" | "always_can_be_null" | "strict_any_arg_null" | ...


SESSION_MUTATING_BUILTINS: frozenset[str] = frozenset(
    {
        "dblink_connect",
        "dblink_connect_u",
        "dblink_disconnect",
        "dblink_open",
        "dblink_close",
        "lo_close",
        "lo_creat",
        "lo_create",
        "lo_export",
        "lo_from_bytea",
        "lo_import",
        "lo_lseek",
        "lo_lseek64",
        "lo_open",
        "lo_put",
        "lo_truncate",
        "lo_truncate64",
        "lo_unlink",
        "lo_write",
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
        "set_config",
        "setseed",
    }
)

DECEPTIVE_STABLE_BUILTINS: frozenset[str] = frozenset(
    {
        "pg_current_xact_id_if_assigned",
        "txid_current_if_assigned",
        "ts_rewrite",
    }
)

_BUILTIN_MAP: dict[str, BuiltinFunc] = {
    name: BuiltinFunc(name=name, kind=kind, volatility=vol, nullability=null)
    for kind, vol, null, packed in BUILTIN_GROUPS
    for name in packed.split()
}


def builtin_functions() -> tuple[BuiltinFunc, ...]:
    return tuple(_BUILTIN_MAP.values())


def lookup_builtin_func(name: str) -> BuiltinFunc | None:
    bare = name.rsplit(".", 1)[-1].lower()
    return _BUILTIN_MAP.get(bare)


def deceptive_stable_builtins() -> frozenset[str]:
    return DECEPTIVE_STABLE_BUILTINS


def session_mutating_builtins() -> frozenset[str]:
    return SESSION_MUTATING_BUILTINS


def is_session_mutating_builtin(name: str) -> bool:
    bare = name.rsplit(".", 1)[-1].lower()
    return bare in SESSION_MUTATING_BUILTINS


def validate_session_safe_func(name: str, args: tuple[object, ...]) -> None:
    bare = name.rsplit(".", 1)[-1].lower()
    if bare == "set_config":
        if len(args) >= 3 and args[2] is True:
            return
        raise QueryBuildError(
            "Session-scoped set_config(...) is forbidden (breaks connection pooling); "
            "pass is_local=True or use TxOptions(local_settings=...)."
        )
    if bare in SESSION_MUTATING_BUILTINS:
        raise QueryBuildError(
            f"Function {name!r} mutates session state and is forbidden inside pg.func(); "
            "use transaction-scoped alternatives (e.g. pg_advisory_xact_lock)."
        )


__all__ = [
    "BUILTIN_GROUPS",
    "DECEPTIVE_STABLE_BUILTINS",
    "SESSION_MUTATING_BUILTINS",
    "BuiltinFunc",
    "builtin_functions",
    "deceptive_stable_builtins",
    "is_session_mutating_builtin",
    "lookup_builtin_func",
    "session_mutating_builtins",
    "validate_session_safe_func",
]
