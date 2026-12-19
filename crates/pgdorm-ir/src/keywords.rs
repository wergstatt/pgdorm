//! PostgreSQL 18 non-unreserved keywords (`pg_get_keywords() WHERE catcode IN ('R', 'T', 'C')`).
//!
//! Single source of truth shared by Rust smart identifier quoting and Python schema linting.

/// Sorted PostgreSQL 18 keywords with category `R` (reserved), `T` (type/func), or `C` (col_name).
pub const PG18_RESTRICTED_KEYWORDS: &[&str] = &[
    "all",
    "analyse",
    "analyze",
    "and",
    "any",
    "array",
    "as",
    "asc",
    "asymmetric",
    "authorization",
    "between",
    "bigint",
    "binary",
    "bit",
    "boolean",
    "both",
    "case",
    "cast",
    "char",
    "character",
    "check",
    "coalesce",
    "collate",
    "collation",
    "column",
    "concurrently",
    "constraint",
    "create",
    "cross",
    "current_catalog",
    "current_date",
    "current_role",
    "current_schema",
    "current_time",
    "current_timestamp",
    "current_user",
    "dec",
    "decimal",
    "default",
    "deferrable",
    "desc",
    "distinct",
    "do",
    "else",
    "end",
    "except",
    "exists",
    "extract",
    "false",
    "fetch",
    "float",
    "for",
    "foreign",
    "freeze",
    "from",
    "full",
    "grant",
    "greatest",
    "group",
    "grouping",
    "having",
    "ilike",
    "in",
    "initially",
    "inner",
    "inout",
    "int",
    "integer",
    "intersect",
    "interval",
    "into",
    "is",
    "isnull",
    "join",
    "json",
    "json_array",
    "json_arrayagg",
    "json_exists",
    "json_object",
    "json_objectagg",
    "json_query",
    "json_scalar",
    "json_serialize",
    "json_table",
    "json_value",
    "lateral",
    "leading",
    "least",
    "left",
    "like",
    "limit",
    "localtime",
    "localtimestamp",
    "merge_action",
    "national",
    "natural",
    "nchar",
    "none",
    "normalize",
    "not",
    "notnull",
    "null",
    "nullif",
    "numeric",
    "offset",
    "on",
    "only",
    "or",
    "order",
    "out",
    "outer",
    "overlaps",
    "overlay",
    "placing",
    "position",
    "precision",
    "primary",
    "real",
    "references",
    "returning",
    "right",
    "row",
    "select",
    "session_user",
    "setof",
    "similar",
    "smallint",
    "some",
    "substring",
    "symmetric",
    "system_user",
    "table",
    "tablesample",
    "then",
    "time",
    "timestamp",
    "to",
    "trailing",
    "treat",
    "trim",
    "true",
    "union",
    "unique",
    "user",
    "using",
    "values",
    "varchar",
    "variadic",
    "verbose",
    "when",
    "where",
    "window",
    "with",
    "xmlattributes",
    "xmlconcat",
    "xmlelement",
    "xmlexists",
    "xmlforest",
    "xmlnamespaces",
    "xmlparse",
    "xmlpi",
    "xmlroot",
    "xmlserialize",
    "xmltable",
];

/// Returns `true` if `name` (case-insensitive ASCII) is a PG 18 `R`, `T`, or `C` keyword.
pub fn is_pg_keyword(name: &str) -> bool {
    if name.len() > 24 || !name.is_ascii() {
        return false;
    }
    let mut buf = [0u8; 24];
    for (dst, &b) in buf.iter_mut().zip(name.as_bytes()) {
        *dst = b.to_ascii_lowercase();
    }
    let lower = std::str::from_utf8(&buf[..name.len()]).unwrap_or("");
    PG18_RESTRICTED_KEYWORDS.binary_search(&lower).is_ok()
}

/// Returns `true` if `name` is an ASCII lowercase identifier (`^[a-z][a-z0-9_]*$`, or with
/// leading `_` when `allow_leading_underscore` is `true`).
pub(crate) fn is_ascii_lower_ident(name: &str, allow_leading_underscore: bool) -> bool {
    let bytes = name.as_bytes();
    let Some(&first) = bytes.first() else {
        return false;
    };
    let valid_first = first.is_ascii_lowercase() || (allow_leading_underscore && first == b'_');
    valid_first
        && bytes
            .iter()
            .all(|&b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

/// Returns `true` if `name` can be emitted unquoted in PostgreSQL 18 SQL (`^[a-z_][a-z0-9_]*$`
/// and not a PG 18 `R`/`T`/`C` keyword).
pub fn is_safe_unquoted_ident(name: &str) -> bool {
    is_ascii_lower_ident(name, true) && !is_pg_keyword(name)
}

/// Returns `true` if `name` is a valid `pgdorm` user table or column identifier
/// (`^[a-z][a-z0-9_]*$` and not a PG 18 `R`/`T`/`C` keyword).
pub fn is_valid_pgdorm_ident(name: &str) -> bool {
    is_ascii_lower_ident(name, false) && !is_pg_keyword(name)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keyword_list_is_strictly_sorted_lowercase_ascii() {
        for pair in PG18_RESTRICTED_KEYWORDS.windows(2) {
            assert!(pair[0] < pair[1], "unsorted keyword pair: {pair:?}");
        }
        for &kw in PG18_RESTRICTED_KEYWORDS {
            assert!(kw.len() <= 24, "keyword exceeds stack buffer: {kw}");
            assert!(is_pg_keyword(kw));
            assert!(is_pg_keyword(&kw.to_ascii_uppercase()));
        }
        assert!(is_pg_keyword("order"));
        assert!(is_pg_keyword("user"));
        assert!(is_pg_keyword("time"));
        assert!(!is_pg_keyword("guest_id"));
        assert!(!is_pg_keyword("code"));
        assert!(!is_pg_keyword(
            "a_very_long_identifier_name_that_cannot_be_a_keyword"
        ));
    }

    #[test]
    fn safe_unquoted_and_valid_pgdorm_ident_checks() {
        assert!(is_safe_unquoted_ident("guest_id"));
        assert!(is_safe_unquoted_ident("_pgdorm"));
        assert!(!is_safe_unquoted_ident("order"));
        assert!(!is_safe_unquoted_ident("Order"));
        assert!(!is_safe_unquoted_ident("weird\"col"));
        assert!(!is_safe_unquoted_ident(""));

        assert!(is_valid_pgdorm_ident("guest_id"));
        assert!(!is_valid_pgdorm_ident("_leading"));
        assert!(!is_valid_pgdorm_ident("Order"));
        assert!(!is_valid_pgdorm_ident("order"));
        assert!(!is_valid_pgdorm_ident("values"));
    }
}
