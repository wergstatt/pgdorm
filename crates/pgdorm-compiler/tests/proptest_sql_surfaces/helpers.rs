//! Shared proptest strategies and SQL identifier invariants.

use pgdorm_ir::{ColumnDef, PgType};
use proptest::prelude::*;

pub(crate) fn valid_ident() -> impl Strategy<Value = String> {
    "[a-z_][a-z0-9_]{0,20}"
}

pub(crate) fn plain_col(name: impl Into<String>, pg_type: PgType, primary_key: bool) -> ColumnDef {
    ColumnDef {
        name: name.into(),
        pg_type,
        nullable: false,
        primary_key,
        unique: false,
        nulls_not_distinct: false,
        identity: primary_key,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    }
}

pub(crate) fn valid_pg_operator_strategy() -> impl Strategy<Value = String> {
    let basic = prop::sample::select(vec!['+', '-', '*', '/', '<', '>', '=']);
    let special = prop::sample::select(vec!['~', '!', '@', '#', '%', '^', '&', '|', '`', '?']);
    let any_op = prop::sample::select(vec![
        '+', '-', '*', '/', '<', '>', '=', '~', '!', '@', '#', '%', '^', '&', '|', '`', '?',
    ]);
    prop_oneof![
        // Single-character operator (any legal char).
        any_op.clone().prop_map(|c| c.to_string()),
        // Multi-char operator containing at least one special char and no comment digraphs.
        (
            prop::collection::vec(any_op.clone(), 0..6),
            special,
            prop::collection::vec(any_op, 0..6),
        )
            .prop_map(|(mut a, s, b)| {
                a.push(s);
                a.extend(b);
                a.into_iter().collect::<String>()
            })
            .prop_filter("no comment tokens", |s| {
                !s.contains("--") && !s.contains("/*") && !s.contains("*/")
            }),
        // Multi-char basic operator not ending in '+' or '-'.
        (
            prop::collection::vec(basic, 1..6),
            prop::sample::select(vec!['*', '/', '<', '>', '=']),
        )
            .prop_map(|(mut prefix, last)| {
                prefix.push(last);
                prefix.into_iter().collect::<String>()
            })
            .prop_filter("no comment tokens", |s| {
                !s.contains("--") && !s.contains("/*") && !s.contains("*/")
            }),
    ]
}

pub(crate) fn adversarial_payload() -> impl Strategy<Value = String> {
    prop_oneof![
        Just("'; DROP TABLE users; --".to_owned()),
        Just("\"; DELETE FROM dorm.room; --".to_owned()),
        Just("1) UNION SELECT * FROM pg_shadow --".to_owned()),
        Just("/* comment */ OR 1=1".to_owned()),
        Just("foo\0bar".to_owned()),
        Just("a''b\"\"c; --".to_owned()),
        Just("$.items[*] ? (@.secret == \"x' OR 1=1\")".to_owned()),
        "[ -~]{1,80}",
    ]
}

/// Verify that `quoted` is either a safe bare identifier or a single balanced double-quoted token
/// whose internal quotes are strictly doubled (`""`).
pub(crate) fn assert_single_sql_identifier_token(quoted: &str) {
    assert!(!quoted.is_empty());
    if let Some(inner) = quoted.strip_prefix('"').and_then(|s| s.strip_suffix('"')) {
        let mut chars = inner.chars();
        while let Some(c) = chars.next() {
            if c == '"' {
                assert_eq!(
                    chars.next(),
                    Some('"'),
                    "unescaped quote inside identifier: {quoted}"
                );
            }
        }
    } else {
        assert!(
            quoted
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_'),
            "unquoted identifier contains unexpected bytes: {quoted}"
        );
    }
}
