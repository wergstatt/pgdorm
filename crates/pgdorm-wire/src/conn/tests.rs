//! Unit tests for simple-SQL classification, PG 19 REPACK gating, and host ordering.

use super::simple_exec::{
    classify_simple_exec, host_connect_order, requires_pg19_simple_sql, SimpleExecMode,
};
use crate::config::LoadBalanceHosts;

#[test]
fn classifies_concurrently_and_repack_bare_and_gates_repack_pg19() {
    assert_eq!(
        classify_simple_exec("CREATE INDEX CONCURRENTLY ix ON dorm.room (code)"),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec("REPACK (CONCURRENTLY) dorm.room"),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec("REPACK dorm.room"),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec(r#"REPACK "s"."t""#),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec(r#"REPACK (CONCURRENTLY) "s"."t""#),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec(r#"REPACK (CONCURRENTLY, ANALYZE) "s"."t" USING INDEX "ix""#),
        SimpleExecMode::Bare
    );
    assert_eq!(
        classify_simple_exec("CREATE TABLE dorm.t (id int)"),
        SimpleExecMode::Normal
    );
    assert!(requires_pg19_simple_sql("REPACK (CONCURRENTLY) dorm.room"));
    assert!(requires_pg19_simple_sql(r#"REPACK "s"."t""#));
    assert!(requires_pg19_simple_sql(r#"REPACK (CONCURRENTLY) "s"."t""#));
    assert!(requires_pg19_simple_sql(
        r#"REPACK (CONCURRENTLY, ANALYZE) "s"."t" USING INDEX "ix""#
    ));
    assert!(requires_pg19_simple_sql("  repack(analyze) dorm.room"));
    assert!(!requires_pg19_simple_sql(
        "CREATE INDEX CONCURRENTLY ix ON dorm.room (id)"
    ));
}

#[test]
fn classifies_simple_exec_with_comments_whitespace_and_word_boundaries() {
    // Positive cases: tabs, newlines, leading line/nested-block comments, parentheses.
    for sql in [
        "",
        "   \t\n",
        "-- comment only",
        "/* nested /* comment */ only */",
        "BEGIN",
        "BEGIN;",
        "/* lead */ BEGIN\tISOLATION LEVEL SERIALIZABLE",
        "COMMIT;",
        "-- note\nCOMMIT\t",
        "ROLLBACK",
        "ROLLBACK;",
        "ROLLBACK\nTO SAVEPOINT sp",
        "CREATE\tDATABASE\tapp_db",
        "/* c */ DROP\nDATABASE app_db",
        "VACUUM",
        "VACUUM\t(FULL, ANALYZE)\tdorm.room",
        "-- lead\nVACUUM dorm.room",
        "/* outer /* inner */ */ VACUUM dorm.room",
        "SELECT 1; VACUUM dorm.room",
        "CREATE\tINDEX\nCONCURRENTLY\tix ON dorm.room (code)",
        "DROP INDEX CONCURRENTLY ix",
        "REPACK",
        "REPACK;",
        "REPACK\tdorm.room",
        "-- lead\nREPACK\n(CONCURRENTLY) dorm.room",
    ] {
        assert_eq!(classify_simple_exec(sql), SimpleExecMode::Bare, "{sql:?}");
    }

    // Negative cases: identifier substrings, quoted identifiers, literals, comments.
    for sql in [
        "CREATE TABLE vacuum_log (id int)",
        "CREATE TABLE repack_jobs (id int)",
        "CREATE TABLE concurrently_audit (id int)",
        "CREATE TABLE begin_events (id int)",
        "CREATE TABLE commit_log (id int)",
        "CREATE TABLE rollback_state (id int)",
        "CREATE TABLE create_database_notes (id int)",
        r#"CREATE TABLE "VACUUM" (id int)"#,
        r#"CREATE TABLE "CONCURRENTLY" (id int)"#,
        r#"CREATE TABLE "REPACK" (id int)"#,
        "SELECT 'VACUUM'",
        "SELECT E'escaped\\' VACUUM'",
        "SELECT $$CONCURRENTLY$$",
        "SELECT $tag$VACUUM$tag$",
        "/* VACUUM */ SELECT 1",
        "-- REPACK\nSELECT 1",
        r#"CREATE "DATABASE" foo"#,
        "CREATE TABLE t (id int)",
    ] {
        assert_eq!(classify_simple_exec(sql), SimpleExecMode::Normal, "{sql:?}");
    }
}

#[test]
fn gates_repack_pg19_with_comments_whitespace_and_word_boundaries() {
    for sql in [
        "REPACK",
        "REPACK;",
        "REPACK\tdorm.room",
        "REPACK\n(CONCURRENTLY) dorm.room",
        "-- lead\nREPACK dorm.room",
        "/* outer /* inner */ */ repack(analyze) dorm.room",
    ] {
        assert!(requires_pg19_simple_sql(sql), "{sql:?}");
    }
    for sql in [
        "REPACK_jobs",
        "CREATE TABLE repack_jobs (id int)",
        r#""REPACK" dorm.room"#,
        "SELECT 'REPACK'",
        "/* REPACK */ SELECT 1",
        "-- REPACK\nSELECT 1",
        "",
    ] {
        assert!(!requires_pg19_simple_sql(sql), "{sql:?}");
    }
}

#[test]
fn host_connect_order_preserves_or_permutes_hosts() {
    assert_eq!(
        host_connect_order(3, LoadBalanceHosts::Disable),
        vec![0, 1, 2]
    );
    assert_eq!(host_connect_order(1, LoadBalanceHosts::Random), vec![0]);
    let mut saw_non_identity = false;
    for _ in 0..32 {
        let ord = host_connect_order(4, LoadBalanceHosts::Random);
        let mut sorted = ord.clone();
        sorted.sort_unstable();
        assert_eq!(sorted, vec![0, 1, 2, 3]);
        if ord != vec![0, 1, 2, 3] {
            saw_non_identity = true;
        }
    }
    assert!(saw_non_identity);
}
