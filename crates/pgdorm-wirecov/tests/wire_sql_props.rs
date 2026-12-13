//! Property-based tests for `wire_sql::split_sql_statements` and `parse_wire_sql`.
#![allow(clippy::unwrap_used)]

use proptest::prelude::*;

use pgdorm_wirecov::{parse_wire_sql, split_sql_statements, WireStmtKind};

proptest! {
    #[test]
    fn splitter_and_parser_never_panic_on_arbitrary_utf8(input in "\\PC{0,256}") {
        let slices = split_sql_statements(&input);
        for s in &slices {
            prop_assert!(!s.sql.is_empty());
        }
        let _ = parse_wire_sql(&input, &[]);
    }

    #[test]
    fn splitter_never_splits_inside_quotes_comments_dollar_tags_or_parens(
        body in "[A-Za-z0-9 _;()/*\\-]{0,40}",
        tag in "[a-z_][a-z0-9_]{0,6}",
    ) {
        let sq = body.replace('\'', "''");
        let dq = body.replace('"', "\"\"");
        let esc = body.replace('\\', "\\\\").replace('\'', "\\'");
        let safe_dollar = body.replace('$', "_");
        let safe_line = body.replace('\n', " ");
        let safe_block = body.replace("/*", " ").replace("*/", " ");

        let single_quoted = format!("SELECT '{sq}; still string'; SELECT 2");
        prop_assert_eq!(split_sql_statements(&single_quoted).len(), 2);

        let escaped = format!("SELECT E'{esc}; still escaped'; SELECT 2");
        prop_assert_eq!(split_sql_statements(&escaped).len(), 2);

        let ident = format!("SELECT \"{dq}; col\" FROM t; SELECT 2");
        prop_assert_eq!(split_sql_statements(&ident).len(), 2);

        let dollar = format!("SELECT ${tag}${safe_dollar}; inner${tag}$; SELECT 2");
        prop_assert_eq!(split_sql_statements(&dollar).len(), 2);

        let line_comment = format!("SELECT 1 -- {safe_line}; ignored\n; SELECT 2");
        prop_assert_eq!(split_sql_statements(&line_comment).len(), 2);

        let nested_comment = format!("SELECT /* outer /* {safe_block}; */ ; */ 1; SELECT 2");
        prop_assert_eq!(split_sql_statements(&nested_comment).len(), 2);

        let safe_paren = body.replace(['(', ')', '\'', '"', '$', '-', '/'], "_");
        let parens = format!("SELECT ({safe_paren};2); SELECT 3");
        prop_assert_eq!(split_sql_statements(&parens).len(), 2);
    }

    #[test]
    fn constant_shape_for_arbitrary_integer_in_list_lengths(
        vals in prop::collection::vec(-100_000i32..100_000i32, 1..20),
    ) {
        let base_stmts = parse_wire_sql("SELECT id FROM t WHERE id IN (1)", &[]);
        let WireStmtKind::Query(base) = &base_stmts[0].kind else {
            prop_assert!(false, "expected Query");
            unreachable!();
        };
        let list_sql: Vec<String> = vals.iter().map(i32::to_string).collect();
        let sql = format!("SELECT id FROM t WHERE id IN ({})", list_sql.join(", "));
        let stmts = parse_wire_sql(&sql, &[]);
        let WireStmtKind::Query(lowered) = &stmts[0].kind else {
            prop_assert!(false, "expected Query");
            unreachable!();
        };
        prop_assert_eq!(&lowered.canonical_sql, &base.canonical_sql);
        prop_assert_eq!(lowered.shape_hash, base.shape_hash);
    }
}
