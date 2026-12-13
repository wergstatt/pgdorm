//! Golden SQL, constant-shape, DuckLake lowering, and AST micro-extension tests for `wire_sql`.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use std::fmt::Write as _;

use pgdorm_compiler::{
    compile_coverage_probe, compile_ddl_expr, compile_select, BinOp, Expr, ProbeSkipReason,
    SelectColumn, SelectItem, SelectStmt,
};
use pgdorm_ir::types::oid;
use pgdorm_ir::{PgType, Value};
use pgdorm_wirecov::{
    parse_wire_sql, LoweredWireQuery, TxControlKind, UtilityKind, WireStmt, WireStmtKind,
};

fn ducklake_schema() -> pgdorm_compiler::SchemaNullability {
    pgdorm_compiler::SchemaNullability::from_pairs(
        [
            (
                "ducklake_data_file".into(),
                vec!["data_file_id".into(), "table_id".into()],
            ),
            (
                "ducklake_delete_file".into(),
                vec!["delete_file_id".into(), "data_file_id".into()],
            ),
            (
                "ducklake_file_column_stats".into(),
                vec!["data_file_id".into(), "column_id".into()],
            ),
            (
                "ducklake_table_column_stats".into(),
                vec!["table_id".into(), "column_id".into()],
            ),
            (
                "ducklake_column".into(),
                vec!["column_id".into(), "table_id".into()],
            ),
            (
                "ducklake_metadata".into(),
                vec!["key".into(), "value".into()],
            ),
            ("t".into(), vec!["id".into(), "status".into()]),
            ("target".into(), vec!["id".into()]),
            ("src".into(), vec!["id".into()]),
        ],
        Vec::<String>::new(),
    )
}

fn expect_query(stmts: &[WireStmt]) -> &LoweredWireQuery {
    assert_eq!(stmts.len(), 1, "expected 1 statement, got {}", stmts.len());
    match &stmts[0].kind {
        WireStmtKind::Query(q) => q,
        other => panic!("expected WireStmtKind::Query, got {other:?}"),
    }
}

fn expect_copy_out(stmts: &[WireStmt]) -> &LoweredWireQuery {
    assert_eq!(stmts.len(), 1, "expected 1 statement, got {}", stmts.len());
    match &stmts[0].kind {
        WireStmtKind::CopyOutQuery(q) => q,
        other => panic!("expected WireStmtKind::CopyOutQuery, got {other:?}"),
    }
}

fn render_golden_bundle(
    q: &LoweredWireQuery,
    schema: &pgdorm_compiler::SchemaNullability,
) -> String {
    let mut out = String::new();
    out.push_str("=== CANONICAL SQL ===\n");
    out.push_str(&q.canonical_sql);
    out.push_str("\n=== PARAM TYPES ===\n");
    let _ = write!(out, "{:?}", q.param_types);
    out.push_str("\n=== PROBE ===\n");
    match compile_coverage_probe(&q.ast, schema) {
        Ok(probe) => {
            if let Some(pq) = &probe.probe_query {
                out.push_str(&pq.sql);
            } else {
                out.push_str("<result-derived-only>");
            }
            out.push_str("\n=== BRANCHES ===\n");
            for b in &probe.branches {
                let _ = writeln!(
                    out,
                    "[{}] {}:{}:{} | {}",
                    b.index,
                    b.kind.as_str(),
                    b.outcome,
                    b.decision_id,
                    b.sql_fragment
                );
            }
        }
        Err(reason) => {
            let _ = write!(out, "SKIPPED: {}", reason.reason_string());
        }
    }
    out
}

#[test]
fn golden_ducklake_copy_out_and_temporal_stats_cast() {
    let schema = ducklake_schema();
    let sql = r#"COPY (
        WITH col_1_stats AS MATERIALIZED (
            SELECT data_file_id, min_value, max_value
            FROM ducklake_file_column_stats
            WHERE column_id = 1
        )
        SELECT f.data_file_id, f.path
        FROM ducklake_data_file AS f
        LEFT JOIN col_1_stats AS s USING (data_file_id)
        WHERE CASE
            WHEN s.min_value IN ('infinity', '-infinity') THEN NULL
            WHEN s.min_value ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}' THEN
                CASE
                    WHEN SUBSTRING(s.min_value FROM 6 FOR 2)::INTEGER IN (4, 6, 9, 11)
                        THEN s.min_value::TIMESTAMP + INTERVAL '1 microsecond'
                    ELSE s.min_value::TIMESTAMP
                END
            ELSE NULL
        END BETWEEN TIMESTAMP '2026-01-01 00:00:00' AND TIMESTAMP '2026-12-31 23:59:59'
    ) TO STDOUT (FORMAT "binary");"#;
    let stmts = parse_wire_sql(sql, &[]);
    let q = expect_copy_out(&stmts);
    assert!(!q.is_pg_catalog_only);
    assert_eq!(
        q.referenced_tables,
        vec![
            (None, "ducklake_file_column_stats".into()),
            (None, "ducklake_data_file".into()),
        ]
    );
    insta::assert_snapshot!(
        "ducklake_copy_out_temporal_stats_cast",
        render_golden_bundle(q, &schema)
    );
}

#[test]
fn golden_ducklake_derived_table_qualified_star_and_window_rank() {
    let schema = ducklake_schema();
    let sql = "SELECT f.*, v.begin_snapshot \
        FROM ducklake_data_file f \
        JOIN ( \
            SELECT data_file_id, MIN(CASE WHEN is_delete THEN NULL ELSE snapshot_id END) AS begin_snapshot \
            FROM ducklake_delete_file \
            GROUP BY data_file_id \
            HAVING COUNT(*) > 0 \
        ) v ON f.data_file_id = v.data_file_id";
    let stmts = parse_wire_sql(sql, &[]);
    let q = expect_query(&stmts);
    insta::assert_snapshot!(
        "ducklake_derived_table_qualified_star",
        render_golden_bundle(q, &schema)
    );

    let win_sql = "SELECT * FROM ( \
        SELECT del_src.*, ROW_NUMBER() OVER (PARTITION BY data_file_id ORDER BY begin_snapshot DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS delete_file_rank \
        FROM ducklake_delete_file AS del_src \
        WHERE end_snapshot IS NULL \
    ) ranked WHERE delete_file_rank = 1";
    let win_stmts = parse_wire_sql(win_sql, &[]);
    let win_q = expect_query(&win_stmts);
    insta::assert_snapshot!(
        "ducklake_nested_window_rank",
        render_golden_bundle(win_q, &schema)
    );
}

#[test]
fn golden_ducklake_lateral_distinct_on_and_update_alias() {
    let schema = ducklake_schema();
    let lat_sql = "SELECT f.data_file_id, previous_delete.delete_file_id \
        FROM ducklake_data_file AS f \
        LEFT JOIN LATERAL ( \
            SELECT DISTINCT ON (data_file_id) data_file_id, delete_file_id \
            FROM ducklake_delete_file \
            WHERE begin_snapshot <= 5 \
            ORDER BY data_file_id, begin_snapshot DESC \
        ) AS previous_delete USING (data_file_id)";
    let lat_stmts = parse_wire_sql(lat_sql, &[]);
    let lat_q = expect_query(&lat_stmts);
    insta::assert_snapshot!(
        "ducklake_lateral_distinct_on",
        render_golden_bundle(lat_q, &schema)
    );

    let upd_sql = "UPDATE ducklake_column AS renamed \
        SET end_snapshot = 7 \
        FROM ducklake_column AS original \
        WHERE renamed.parent_column IS NOT NULL \
          AND renamed.parent_column = original.column_id \
          AND NOT EXISTS (SELECT 1 FROM ducklake_data_file df WHERE df.table_id = renamed.table_id) \
        RETURNING renamed.column_id";
    let upd_stmts = parse_wire_sql(upd_sql, &[]);
    let upd_q = expect_query(&upd_stmts);
    insta::assert_snapshot!(
        "ducklake_update_as_alias_from",
        render_golden_bundle(upd_q, &schema)
    );
}

#[test]
fn golden_ducklake_multistatement_batch_values_cte_and_inserts() {
    let schema = ducklake_schema();
    let batch = "SET LOCAL extra_float_digits = 3;\n\
        INSERT INTO ducklake_snapshot VALUES (0, NOW(), 0, 1, 0);\n\
        INSERT INTO ducklake_metadata (key, value) VALUES ('version', '1.1'), ('created_by', 'duckdb');\n\
        WITH new_values(cid, has_null, has_nan, min_val, max_val) AS (\n\
            VALUES (1, CAST(false AS BOOLEAN), CAST(false AS BOOLEAN), 'a', 'z'),\n\
                   (2, CAST(true AS BOOLEAN), CAST(false AS BOOLEAN), NULL, 'm')\n\
        )\n\
        UPDATE ducklake_table_column_stats\n\
        SET contains_null = has_null, min_value = min_val\n\
        FROM new_values\n\
        WHERE table_id = 1 AND column_id = cid;";
    let stmts = parse_wire_sql(batch, &[]);
    assert_eq!(stmts.len(), 4);
    assert!(matches!(
        stmts[0].kind,
        WireStmtKind::Utility {
            kind: UtilityKind::Set,
            affects_search_path: false
        }
    ));
    let WireStmtKind::Query(ins_single) = &stmts[1].kind else {
        panic!("expected single INSERT");
    };
    assert!(ins_single
        .canonical_sql
        .contains("INSERT INTO ducklake_snapshot\nVALUES ($1, now()"));
    let WireStmtKind::Query(ins_many) = &stmts[2].kind else {
        panic!("expected InsertMany");
    };
    assert!(ins_many.canonical_sql.contains("FROM unnest("));
    let WireStmtKind::Query(with_upd) = &stmts[3].kind else {
        panic!("expected WITH VALUES UPDATE");
    };
    insta::assert_snapshot!(
        "ducklake_with_values_cte_update",
        render_golden_bundle(with_upd, &schema)
    );
}

#[test]
fn golden_pg_catalog_introspection_and_volatile_skip() {
    let schema = ducklake_schema();
    let cat_sql = "SELECT c.relname, a.attname \
        FROM pg_catalog.pg_class c \
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace \
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid \
        WHERE c.relkind IN ('r', 'v', 'm', 'f', 'p') AND n.nspname = 'public'";
    let cat_stmts = parse_wire_sql(cat_sql, &[]);
    let cat_q = expect_query(&cat_stmts);
    assert!(cat_q.is_pg_catalog_only);
    assert_eq!(
        cat_q.param_types,
        vec![PgType::Array(Box::new(PgType::Unknown)), PgType::Unknown,]
    );
    assert!(cat_q.canonical_sql.contains("c.relkind = ANY($1)"));
    assert!(!cat_q.canonical_sql.contains("UNKNOWN"));

    // Unqualified `pg_class` also counts as pg_catalog_only; `SELECT 1` does not.
    let unq_cat = parse_wire_sql("SELECT relname FROM pg_class", &[]);
    assert!(expect_query(&unq_cat).is_pg_catalog_only);
    let health = parse_wire_sql("SELECT 1", &[]);
    assert!(!expect_query(&health).is_pg_catalog_only);

    // Volatile function lowers cleanly and is skipped honestly by compile_coverage_probe.
    let vol_stmts = parse_wire_sql("SELECT clock_timestamp() FROM t WHERE id = 1", &[]);
    let vol_q = expect_query(&vol_stmts);
    assert_eq!(
        compile_coverage_probe(&vol_q.ast, &schema).unwrap_err(),
        ProbeSkipReason::VolatileFunction("clock_timestamp".into())
    );
}

#[test]
fn constant_shape_invariance_across_literals_in_lists_values_and_inserts() {
    let q1 = expect_query(&parse_wire_sql("SELECT id FROM t WHERE id = 1", &[])).clone();
    let q2 = expect_query(&parse_wire_sql("SELECT id FROM t WHERE id = 99999", &[])).clone();
    assert_eq!(q1.canonical_sql, q2.canonical_sql);
    assert_eq!(q1.shape_hash, q2.shape_hash);

    let in1 = expect_query(&parse_wire_sql("SELECT id FROM t WHERE id IN (1, 2)", &[])).clone();
    let in2 = expect_query(&parse_wire_sql(
        "SELECT id FROM t WHERE id IN (10, 20, 30, 40, 50)",
        &[],
    ))
    .clone();
    assert_eq!(in1.canonical_sql, in2.canonical_sql);
    assert_eq!(in1.shape_hash, in2.shape_hash);
    assert!(in1.canonical_sql.contains("= ANY($1)"));

    let nin1 = expect_query(&parse_wire_sql(
        "SELECT id FROM t WHERE id NOT IN (1, 2)",
        &[],
    ))
    .clone();
    let nin2 = expect_query(&parse_wire_sql(
        "SELECT id FROM t WHERE id NOT IN (10, 20, 30)",
        &[],
    ))
    .clone();
    assert_eq!(nin1.canonical_sql, nin2.canonical_sql);
    assert_eq!(nin1.shape_hash, nin2.shape_hash);
    assert!(nin1.canonical_sql.contains("<> ALL($1)"));

    let v1 = expect_query(&parse_wire_sql(
        "WITH nv(a, b) AS (VALUES (1, 'x')) UPDATE t SET status = b FROM nv WHERE id = a",
        &[],
    ))
    .clone();
    let v5 = expect_query(&parse_wire_sql(
        "WITH nv(a, b) AS (VALUES (1, 'a'), (2, 'b'), (3, 'c'), (4, 'd'), (5, 'e')) UPDATE t SET status = b FROM nv WHERE id = a",
        &[],
    ))
    .clone();
    assert_eq!(v1.canonical_sql, v5.canonical_sql);
    assert_eq!(v1.shape_hash, v5.shape_hash);

    let im2 = expect_query(&parse_wire_sql(
        "INSERT INTO t (id, status) VALUES (1, 'a'), (2, 'b')",
        &[],
    ))
    .clone();
    let im4 = expect_query(&parse_wire_sql(
        "INSERT INTO t (id, status) VALUES (1, 'a'), (2, 'b'), (3, 'c'), (4, 'd')",
        &[],
    ))
    .clone();
    assert_eq!(im2.canonical_sql, im4.canonical_sql);
    assert_eq!(im2.shape_hash, im4.shape_hash);
}

#[test]
fn extended_query_param_slots_eq_any_slot_and_with_bound_limits() {
    let schema = ducklake_schema();
    let sql =
        "SELECT id FROM t WHERE id = $1 AND status = 'open' AND amount > $2 LIMIT $3 OFFSET $4";
    let oids = [oid::INT8, oid::INT4, oid::INT8, oid::INT8];
    let stmts = parse_wire_sql(sql, &oids);
    let q = expect_query(&stmts);
    assert_eq!(
        q.param_slots,
        vec![Some("$1".into()), None, Some("$2".into())]
    );
    assert_eq!(
        q.param_types,
        vec![PgType::Int8, PgType::Unknown, PgType::Int4]
    );
    assert_eq!(q.limit_slot, Some(3));
    assert_eq!(q.offset_slot, Some(4));

    let bound_ast = q.with_bound_limits(Some(25), Some(5));
    let probe = compile_coverage_probe(&bound_ast, &schema).unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    assert!(pq.param_slots.contains(&Some("$1".into())));
    assert!(pq.param_slots.contains(&Some("$2".into())));
    assert!(pq.sql.contains("LIMIT") || !probe.branches.is_empty());

    // `= ANY($1)` with known built-in array OID vs unknown OID.
    let any_known = parse_wire_sql("SELECT id FROM t WHERE id = ANY($1)", &[oid::INT8_ARRAY]);
    let qk = expect_query(&any_known);
    assert_eq!(qk.param_slots, vec![Some("$1".into())]);
    assert_eq!(qk.param_types, vec![PgType::Array(Box::new(PgType::Int8))]);

    let any_unk = parse_wire_sql("SELECT id FROM t WHERE status = ANY($1)", &[0]);
    let qu = expect_query(&any_unk);
    assert_eq!(qu.param_slots, vec![Some("$1".into())]);
    assert_eq!(
        qu.param_types,
        vec![PgType::Array(Box::new(PgType::Unknown))]
    );
    assert_eq!(
        qu.canonical_sql,
        "SELECT id\nFROM t\nWHERE status = ANY($1)"
    );
}

#[test]
fn str_literal_type_context_and_pg_integer_widths() {
    // Constrained string slots use PgType::Unknown (OID 0).
    let q_cmp = expect_query(&parse_wire_sql(
        "SELECT id FROM t WHERE created_at > '2026-01-01' AND status LIKE '%ok%' AND coalesce(note, 'x') = 'y' AND status BETWEEN 'a' AND 'z'",
        &[],
    ))
    .clone();
    assert!(q_cmp.param_types.iter().all(|t| *t == PgType::Unknown));

    // Unconstrained string slots use PgType::Text (OID 25).
    let q_unc = expect_query(&parse_wire_sql(
        "SELECT 'hello', CASE WHEN id > 0 THEN 'yes' ELSE 'no' END, CAST('1' AS INTEGER), lower('ABC') FROM t WHERE 'a' = 'b'",
        &[],
    ))
    .clone();
    assert_eq!(
        q_unc.param_types,
        vec![
            PgType::Text,
            PgType::Int4,
            PgType::Text,
            PgType::Text,
            PgType::Text,
            PgType::Text,
            PgType::Text,
            PgType::Text,
        ]
    );

    // Integer width inference: i32 -> Int4, i64 -> Int8, larger -> Numeric, decimal -> Numeric, unary minus folds.
    let q_num = expect_query(&parse_wire_sql(
        "SELECT -42, +7, 5000000000, -5000000000, 123456789012345678901234567890, 3.14, 1e300",
        &[],
    ))
    .clone();
    assert_eq!(
        q_num.param_types,
        vec![
            PgType::Int4,
            PgType::Int4,
            PgType::Int8,
            PgType::Int8,
            PgType::Numeric {
                precision: None,
                scale: None
            },
            PgType::Numeric {
                precision: None,
                scale: None
            },
            PgType::Numeric {
                precision: None,
                scale: None
            },
        ]
    );
    assert_eq!(q_num.params[0], Value::Int4(-42));
    assert_eq!(q_num.params[1], Value::Int4(7));
    assert_eq!(q_num.params[2], Value::Int8(5_000_000_000));
    assert_eq!(q_num.params[3], Value::Int8(-5_000_000_000));
}

#[test]
fn classifies_all_tx_ddl_utility_copy_and_fallback_statements() {
    let tx_cases = [
        (
            "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ",
            TxControlKind::Begin,
        ),
        ("START TRANSACTION READ ONLY", TxControlKind::Begin),
        ("COMMIT", TxControlKind::Commit),
        ("ROLLBACK", TxControlKind::Rollback),
        ("SAVEPOINT sp1", TxControlKind::Savepoint),
        ("RELEASE SAVEPOINT sp1", TxControlKind::ReleaseSavepoint),
        (
            "ROLLBACK TO SAVEPOINT sp1",
            TxControlKind::RollbackToSavepoint,
        ),
        ("ABORT", TxControlKind::Rollback),
    ];
    for (sql, expected) in tx_cases {
        let stmts = parse_wire_sql(sql, &[]);
        assert_eq!(stmts.len(), 1, "sql={sql}");
        assert!(
            matches!(stmts[0].kind, WireStmtKind::TxControl(k) if k == expected),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
        assert!(!stmts[0].is_non_transactional());
    }

    let ddl_cases = [
        ("CREATE TABLE foo (id BIGINT PRIMARY KEY)", "CREATE", false),
        ("CREATE DATABASE mydb", "CREATE", true),
        ("DROP DATABASE IF EXISTS mydb", "DROP", true),
        ("CREATE INDEX CONCURRENTLY idx_a ON t (id)", "CREATE", true),
        ("DROP INDEX CONCURRENTLY idx_a", "DROP", true),
        ("CREATE TABLESPACE ts LOCATION '/tmp'", "CREATE", true),
        ("DROP TABLESPACE ts", "DROP", true),
        ("REINDEX INDEX CONCURRENTLY idx_a", "REINDEX", true),
        ("ALTER TABLE t ADD COLUMN c INT", "ALTER", false),
        ("ALTER INDEX IF EXISTS idx_a RENAME TO idx_b", "ALTER", false),
        ("TRUNCATE TABLE t", "TRUNCATE", false),
        ("GRANT SELECT ON t TO app", "GRANT", false),
        ("REVOKE SELECT ON t FROM app", "REVOKE", false),
        ("COMMENT ON TABLE t IS 'doc'", "COMMENT", false),
        ("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_a", "REFRESH", true),
        // Unparseable PG 18/19 DDL still classifies cleanly via fallback!
        (
            "CREATE TABLE bookings (id INT, during DATERANGE, PRIMARY KEY (id, during WITHOUT OVERLAPS))",
            "CREATE",
            false,
        ),
    ];
    for (sql, verb, non_tx) in ddl_cases {
        let stmts = parse_wire_sql(sql, &[]);
        assert_eq!(stmts.len(), 1, "sql={sql}");
        assert!(
            matches!(
                stmts[0].kind,
                WireStmtKind::Ddl {
                    verb: v,
                    non_transactional: nt
                } if v == verb && nt == non_tx
            ),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
        assert_eq!(stmts[0].is_non_transactional(), non_tx, "sql={sql}");
    }

    let util_cases: [(&str, UtilityKind, bool, bool); 16] = [
        (
            "SET LOCAL search_path = public, dorm",
            UtilityKind::Set,
            true,
            false,
        ),
        ("SET TimeZone = 'UTC'", UtilityKind::Set, false, false),
        ("RESET search_path", UtilityKind::Reset, true, false),
        ("RESET ALL", UtilityKind::Reset, true, false),
        ("RESET work_mem", UtilityKind::Reset, false, false),
        ("SHOW server_version", UtilityKind::Show, false, false),
        ("DISCARD ALL", UtilityKind::DiscardAll, true, true),
        ("DISCARD PLANS", UtilityKind::DiscardOther, false, false),
        ("DEALLOCATE ALL", UtilityKind::DeallocateAll, false, false),
        (
            "DEALLOCATE PREPARE s1",
            UtilityKind::DeallocateNamed("s1".into()),
            false,
            false,
        ),
        (
            "LOCK TABLE t IN ACCESS EXCLUSIVE MODE",
            UtilityKind::LockTable,
            false,
            false,
        ),
        ("ANALYZE t", UtilityKind::Analyze, false, false),
        ("VACUUM FULL t", UtilityKind::Vacuum, false, true),
        ("EXPLAIN SELECT 1", UtilityKind::Explain, false, false),
        (
            "DO $$ BEGIN PERFORM 1; END $$",
            UtilityKind::DoBlock,
            false,
            false,
        ),
        ("LISTEN chan_a", UtilityKind::ListenNotify, false, false),
    ];
    for (sql, expected_kind, expected_sp, expected_non_tx) in util_cases {
        let stmts = parse_wire_sql(sql, &[]);
        assert_eq!(stmts.len(), 1, "sql={sql}");
        assert!(
            matches!(
                &stmts[0].kind,
                WireStmtKind::Utility {
                    kind,
                    affects_search_path
                } if *kind == expected_kind && *affects_search_path == expected_sp
            ),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
        assert_eq!(
            stmts[0].is_non_transactional(),
            expected_non_tx,
            "sql={sql}"
        );
    }

    let copy_in = parse_wire_sql(
        "COPY public.ducklake_inlined_data_1 FROM STDIN (FORMAT BINARY)",
        &[],
    );
    assert!(matches!(
        copy_in[0].kind,
        WireStmtKind::CopyPassthrough {
            is_from_stdin: true
        }
    ));
    let copy_tbl_out = parse_wire_sql("COPY public.t TO STDOUT", &[]);
    assert!(matches!(
        copy_tbl_out[0].kind,
        WireStmtKind::CopyPassthrough {
            is_from_stdin: false
        }
    ));
}

#[test]
fn covers_dml_merge_expressions_types_ctes_and_skips() {
    let schema = ducklake_schema();

    // MERGE with extra target filter, UPDATE, INSERT, DELETE, DO NOTHING.
    let merge_sql = "MERGE INTO target AS t \
        USING src AS s ON t.id = s.id AND t.active = true \
        WHEN MATCHED THEN UPDATE SET val = s.val \
        WHEN NOT MATCHED THEN INSERT (id, val) VALUES (s.id, s.val)";
    let mq = expect_query(&parse_wire_sql(merge_sql, &[])).clone();
    assert!(mq.canonical_sql.contains("MERGE INTO target AS t"));
    assert!(compile_coverage_probe(&mq.ast, &schema).is_ok());

    // INSERT ... SELECT + ON CONFLICT DO UPDATE (with EXCLUDED) + RETURNING OLD/NEW/* + DELETE AS alias.
    let ins_sel = "INSERT INTO target (id, val) \
        SELECT id, status FROM t WHERE id > 0 \
        ON CONFLICT (id) DO UPDATE SET val = EXCLUDED.val WHERE target.val <> 'locked' \
        RETURNING OLD.val, NEW.val, *";
    let isq = expect_query(&parse_wire_sql(ins_sel, &[])).clone();
    assert!(isq.canonical_sql.contains("EXCLUDED.val"));
    assert!(isq.canonical_sql.contains("OLD.val, NEW.val"));

    let def_ins = expect_query(&parse_wire_sql("INSERT INTO t DEFAULT VALUES", &[])).clone();
    assert!(def_ins.canonical_sql.contains("DEFAULT VALUES"));

    let del_sql = "DELETE FROM target AS tgt USING src AS s WHERE tgt.id = s.id AND -tgt.score < 0 RETURNING tgt.id";
    let dq = expect_query(&parse_wire_sql(del_sql, &[])).clone();
    assert!(dq.canonical_sql.contains("DELETE FROM target AS tgt"));
    assert!(compile_coverage_probe(&dq.ast, &schema).is_ok());

    // WITH RECURSIVE + UNION ALL + INTERSECT + EXCEPT + COLLATE + AT TIME ZONE + EXTRACT + TRIM + POSITION + simple CASE + GROUPING SETS + FOR UPDATE/SKIP LOCKED + op_tag.
    let rich_sql = "/* op:audit.rich */\n\
        WITH RECURSIVE tree(id, lvl) AS (\n\
            SELECT id, 1 FROM t WHERE parent_id IS NULL\n\
            UNION ALL\n\
            SELECT c.id, tree.lvl + 1 FROM t c JOIN tree ON c.parent_id = tree.id\n\
        )\n\
        SELECT \
            CASE status WHEN 'a' THEN 1 ELSE 2 END AS code,\n\
            TRIM(LEADING '0' FROM name) AS trimmed,\n\
            POSITION('x' IN name) AS pos,\n\
            EXTRACT(YEAR FROM created_at) AS yr,\n\
            (name COLLATE \"C\") AS cname,\n\
            created_at AT TIME ZONE 'UTC' AS utc_ts,\n\
            COUNT(DISTINCT id) FILTER (WHERE id > 0) AS cnt,\n\
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY id DESC NULLS LAST) AS med,\n\
            ARRAY[1, 2]::INTEGER[],\n\
            DATE '2026-01-01',\n\
            UUID '00000000-0000-0000-0000-000000000000',\n\
            CAST(status AS VARCHAR(32)),\n\
            CAST(id AS NUMERIC(10, 2)),\n\
            CAST(id AS BIGINT),\n\
            CAST(id AS SMALLINT),\n\
            CAST(id AS REAL),\n\
            CAST(id AS DOUBLE PRECISION),\n\
            CAST(status AS BYTEA),\n\
            CAST(status AS JSON),\n\
            CAST(status AS JSONB),\n\
            CAST(status AS INET),\n\
            CAST(status AS CIDR),\n\
            CAST(status AS TIMESTAMPTZ),\n\
            CAST(status AS TIME),\n\
            CAST(status AS INT4RANGE),\n\
            CAST(status AS pg_catalog.text)\n\
        FROM t, src\n\
        WHERE id IN (1, NULL)\n\
          AND status IS DISTINCT FROM 'z'\n\
          AND flag IS TRUE\n\
          AND flag IS NOT UNKNOWN\n\
          AND name ILIKE '%a%'\n\
          AND id IN (SELECT id FROM src)\n\
        GROUP BY GROUPING SETS ((status), (name)), ROLLUP (id), CUBE (flag)\n\
        ORDER BY code DESC NULLS FIRST\n\
        LIMIT 10 OFFSET 2\n\
        FOR UPDATE OF t NOWAIT";
    // Note: `ARRAY[1, 2]` as bare expr is not lowered (we test `= ANY(ARRAY[1,2])` below); test the rich SQL without bare `ARRAY[1,2]`.
    let rich_sql_clean = rich_sql.replace("ARRAY[1, 2]::INTEGER[],\n", "");
    let rich_stmts = parse_wire_sql(&rich_sql_clean, &[]);
    assert_eq!(rich_stmts[0].op_tag.as_deref(), Some("audit.rich"));
    let rq = expect_query(&rich_stmts);
    assert!(rq.canonical_sql.contains("WITH RECURSIVE tree (id, lvl)"));
    assert!(rq.canonical_sql.contains("COLLATE \"C\""));
    assert!(rq.canonical_sql.contains("AT TIME ZONE"));
    assert!(rq.canonical_sql.contains("extract(YEAR FROM"));
    assert!(rq.canonical_sql.contains("ltrim("));
    assert!(rq.canonical_sql.contains("strpos("));
    assert!(rq.canonical_sql.contains("IN ($"));
    assert!(rq.canonical_sql.contains("FOR UPDATE OF t NOWAIT"));

    // Set operations & `= ANY(ARRAY[...])` & `<> ALL(ARRAY[...])` & `UNNEST(ARRAY[...])`.
    let set_op_sql = "SELECT id FROM t WHERE id = ANY(ARRAY[1, 2]) AND id <> ALL(ARRAY[3, 4]) \
        UNION SELECT id FROM src \
        INTERSECT SELECT id FROM target \
        EXCEPT SELECT id FROM t \
        ORDER BY id LIMIT 5";
    let soq = expect_query(&parse_wire_sql(set_op_sql, &[])).clone();
    assert!(soq.canonical_sql.contains("UNION"));
    assert!(soq.canonical_sql.contains("INTERSECT"));
    assert!(soq.canonical_sql.contains("EXCEPT"));

    let unnest_sql = "SELECT u.x FROM UNNEST(ARRAY[1, 2, 3]) WITH ORDINALITY AS u(x, ord)";
    let uq = expect_query(&parse_wire_sql(unnest_sql, &[])).clone();
    assert!(uq.canonical_sql.contains("unnest("));

    // Skip Locked & Writable CTE propagate cleanly to `compile_coverage_probe`.
    let sl = expect_query(&parse_wire_sql(
        "SELECT id FROM t FOR UPDATE SKIP LOCKED",
        &[],
    ))
    .clone();
    assert_eq!(
        compile_coverage_probe(&sl.ast, &schema).unwrap_err(),
        ProbeSkipReason::SkipLocked
    );
    let wcte = expect_query(&parse_wire_sql(
        "WITH d AS (DELETE FROM t WHERE id = 1 RETURNING id) SELECT id FROM d",
        &[],
    ))
    .clone();
    assert_eq!(
        compile_coverage_probe(&wcte.ast, &schema).unwrap_err(),
        ProbeSkipReason::WritableCte
    );
}

#[test]
fn covers_honest_parse_error_and_unsupported_sql_skips() {
    // Honest ParseError and UnsupportedSql skips.
    let bad = parse_wire_sql("SELECT FROM WHERE ???", &[]);
    assert!(matches!(
        bad[0].kind,
        WireStmtKind::Skipped {
            reason: ProbeSkipReason::ParseError(_)
        }
    ));
    let bad_copy = parse_wire_sql("COPY (SELECT FROM ???) TO STDOUT", &[]);
    assert!(matches!(
        bad_copy[0].kind,
        WireStmtKind::Skipped {
            reason: ProbeSkipReason::ParseError(_)
        }
    ));

    let unsupported_cases = [
        ("SELECT * FROM t TABLESAMPLE BERNOULLI(10)", "tablesample"),
        ("SELECT * FROM t NATURAL JOIN src", "natural_join"),
        ("SELECT * FROM generate_series(1, 10) g", "srf_in_from"),
        ("UPDATE t SET (a, b) = (1, 2)", "tuple_set_assignment"),
        (
            "INSERT INTO t (id) VALUES (1) ON CONFLICT ON CONSTRAINT pk DO NOTHING",
            "on_conflict_constraint",
        ),
        (
            "INSERT INTO t (id) VALUES (1) ON CONFLICT (id) WHERE id > 0 DO NOTHING",
            "on_conflict_target_expr",
        ),
        ("SELECT id FROM t LIMIT id + 1", "expr_limit_offset"),
        ("VALUES (1, now()), (2, now())", "multi_row_values_expr"),
        (
            "WITH v(a) AS (VALUES (1), ('text')) SELECT * FROM v",
            "heterogeneous_values_column",
        ),
        (
            "SELECT id FROM t WHERE EXISTS (SELECT 1 FROM (SELECT id FROM src) sub)",
            "derived_table_in_subquery",
        ),
        ("SELECT id FROM t GROUP BY ALL", "group_by_all"),
        ("SELECT id FROM t ORDER BY id USING <", "order_by_using"),
    ];
    for (sql, expected_tag) in unsupported_cases {
        let stmts = parse_wire_sql(sql, &[]);
        assert_eq!(stmts.len(), 1, "sql={sql}");
        assert!(
            matches!(
                &stmts[0].kind,
                WireStmtKind::Skipped {
                    reason: ProbeSkipReason::UnsupportedSql(tag)
                } if tag == expected_tag
            ),
            "sql={sql}, expected={expected_tag}, got={:?}",
            stmts[0].kind
        );
    }
}

#[test]
fn ast_micro_extensions_ir_ddl_and_probe_skip_reason() {
    // PgType::Unknown metadata & array format.
    assert_eq!(PgType::Unknown.pg_oid(), 0);
    assert_eq!(PgType::Unknown.array_oid(), 0);
    assert_eq!(PgType::Unknown.sql_name(), "UNKNOWN");
    assert!(PgType::Unknown.uses_text_param_format());
    let unk_arr = PgType::Array(Box::new(PgType::Unknown));
    assert_eq!(unk_arr.pg_oid(), 0);
    assert!(unk_arr.uses_text_param_format());

    // Expr::Null, UnaryMinus, InList in compile_ddl_expr & compile_select.
    let ddl_in = Expr::InList {
        expr: Box::new(Expr::UnaryMinus(Box::new(Expr::Column {
            table: None,
            name: "x".into(),
        }))),
        list: vec![
            Expr::Null,
            Expr::Param {
                value: Value::Int4(5),
                pg_type: PgType::Int4,
            },
        ],
        negated: true,
    };
    assert_eq!(compile_ddl_expr(&ddl_in).unwrap(), "-x NOT IN (NULL, 5)");
    assert!(compile_ddl_expr(&Expr::QualifiedStar("t".into())).is_err());

    let sel = SelectStmt {
        schema: None,
        table: "t".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        items: vec![
            SelectItem::Expr {
                expr: Expr::QualifiedStar("t".into()),
                alias: None,
            },
            SelectItem::Column(SelectColumn {
                table: None,
                name: "x".into(),
            }),
        ],
        joins: Vec::new(),
        filter: Some(Expr::Binary {
            left: Box::new(ddl_in),
            op: BinOp::And,
            right: Box::new(Expr::UnaryMinus(Box::new(Expr::UnaryMinus(Box::new(
                Expr::Column {
                    table: None,
                    name: "y".into(),
                },
            ))))),
        }),
        group_by: Vec::new(),
        having: None,
        qualify: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    };
    let compiled = compile_select(&sel);
    assert!(compiled.sql.contains("t.*, x"));
    assert!(compiled.sql.contains("-x NOT IN (NULL, $1)"));
    assert!(compiled.sql.contains("-(-y)"));

    // ProbeSkipReason formatting & sanitization.
    let long_err = format!("bad\n\tSQL {}", "x".repeat(200));
    let reason = ProbeSkipReason::ParseError(long_err).reason_string();
    assert!(reason.starts_with("parse_error:bad SQL "));
    assert!(!reason.contains('\n'));
    assert!(reason.len() <= "parse_error:".len() + 120);
    assert_eq!(
        ProbeSkipReason::UnsupportedSql("tablesample".into()).to_string(),
        "unsupported_sql:tablesample"
    );

    // Exercise InList & UnaryMinus through compile_coverage_probe + slot substitution + QUALIFY + CTE DML.
    let schema = ducklake_schema();
    let in_slot_q = expect_query(&parse_wire_sql(
        "SELECT SUM(CASE WHEN id IN ($1, 2) THEN -id ELSE 0 END), \
            ROW_NUMBER() OVER (ORDER BY id) AS rn \
         FROM t \
         WHERE id IN ($1, NULL) \
           AND EXISTS (SELECT 1 FROM src WHERE src.id IN (t.id, -t.id)) \
         QUALIFY (-rn) IN (1, 2, NULL)",
        &[oid::INT8],
    ))
    .clone();
    let mut slots = std::collections::HashMap::new();
    slots.insert("$1".to_owned(), Value::Int8(42));
    let probe = pgdorm_compiler::compile_coverage_probe_with_slots(&in_slot_q.ast, &schema, &slots)
        .unwrap();
    assert!(probe.probe_query.is_some());

    // Multi-stage CTE + UPDATE AS alias + RETURNING InList exercises probe_select DmlFilter alias & map_expr_leaves.
    let cte_upd = expect_query(&parse_wire_sql(
        "WITH c AS (SELECT id FROM src WHERE id > 0) \
         UPDATE target AS tgt \
         SET val = -tgt.val \
         FROM c \
         WHERE tgt.id = c.id \
         RETURNING CASE WHEN tgt.val IN (1, NULL) THEN 1 ELSE 0 END",
        &[],
    ))
    .clone();
    let upd_probe = compile_coverage_probe(&cte_upd.ast, &schema).unwrap();
    let upd_sql = &upd_probe.probe_query.unwrap().sql;
    assert!(upd_sql.contains("FROM target AS tgt"));
}

#[test]
fn covers_all_operators_types_values_coercions_and_subqueries() {
    // All binary operators, JSON/range/inet/tsvector ops, string funcs, window frames, types.
    let ops_sql = "SELECT \
        a + b - c * d / e % 2, \
        a || b, \
        j -> 'k', j ->> 'k', j #> '{a}', j #>> '{a}', j ? 'k', j ?| 'a', j ?& 'a', j #- '{a}', j @? '$.a', \
        r1 && r2, r1 @> r2, r1 <@ r2, ip << '10.0.0.0/8', ip >> '10.0.0.1', tsv @@ tsq, \
        s ~* 'a', s !~ 'b', s !~* 'c', s NOT LIKE 'x%', s NOT ILIKE 'y%', \
        SUBSTRING(s FROM 2), SUBSTRING(s FOR 3), \
        TRIM(s), TRIM(TRAILING 'x' FROM s), TRIM(BOTH 'y' FROM s), \
        ARRAY_AGG(id ORDER BY id DESC), \
        SUM(id) OVER (ORDER BY id RANGE BETWEEN 1 PRECEDING AND 2 FOLLOWING), \
        SUM(id) OVER (ORDER BY id GROUPS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING), \
        CURRENT_TIMESTAMP, \
        public.t.id, \
        (SELECT COUNT(*) FROM src), \
        E'escaped', $$dollar$$, \
        (a, b) = (1, 2), \
        CAST(x AS NUMERIC), CAST(x AS NUMERIC(8)), CAST(x AS VARCHAR), CAST(x AS CHAR(4)), \
        CAST(x AS INTEGER[]), CAST(x AS REGCLASS), CAST(x AS my_schema.my_enum), \
        CAST(x AS pg_catalog.bool), CAST(x AS pg_catalog.int2), CAST(x AS pg_catalog.int4), \
        CAST(x AS pg_catalog.int8), CAST(x AS pg_catalog.float4), CAST(x AS pg_catalog.float8), \
        CAST(x AS pg_catalog.bytea), CAST(x AS pg_catalog.uuid), CAST(x AS pg_catalog.date), \
        CAST(x AS pg_catalog.time), CAST(x AS pg_catalog.timestamp), CAST(x AS pg_catalog.timestamptz), \
        CAST(x AS pg_catalog.interval), CAST(x AS pg_catalog.numeric), CAST(x AS pg_catalog.json), \
        CAST(x AS pg_catalog.jsonb), CAST(x AS pg_catalog.jsonpath), CAST(x AS pg_catalog.tsvector), \
        CAST(x AS pg_catalog.tsquery), CAST(x AS pg_catalog.regconfig), CAST(x AS pg_catalog.inet), \
        CAST(x AS pg_catalog.cidr), CAST(x AS pg_catalog.xid), CAST(x AS pg_catalog.record), \
        CAST(x AS pg_catalog.int8range), CAST(x AS pg_catalog.tstzrange), CAST(x AS pg_catalog.daterange), \
        INTERVAL '1' DAY, INTERVAL '1 2' DAY TO HOUR \
        FROM t \
        RIGHT JOIN src AS s1 ON t.id = s1.id \
        FULL OUTER JOIN target AS s2 ON t.id = s2.id \
        CROSS JOIN ducklake_metadata \
        WHERE NOT (flag IS NOT TRUE OR flag IS FALSE OR flag IS NOT FALSE OR flag IS UNKNOWN) \
          AND status IS NOT DISTINCT FROM 'ok' \
          AND 'a' IN ('a', 'b') \
          AND id IN (1, 5000000000) \
          AND id IN (1, 2.5) \
          AND id = ANY(SELECT id FROM src) \
          AND id <> ALL(SELECT id FROM target) \
          AND EXISTS (SELECT 1 FROM src JOIN (SELECT id FROM target) sub ON src.id = sub.id) \
        FOR SHARE";
    let q = expect_query(&parse_wire_sql(ops_sql, &[])).clone();
    assert!(q.canonical_sql.contains("RIGHT JOIN"));
    assert!(q.canonical_sql.contains("FULL JOIN"));
    assert!(q.canonical_sql.contains("CROSS JOIN"));
    assert!(q.canonical_sql.contains("FOR SHARE"));
    assert!(q.canonical_sql.contains("IS NOT TRUE"));
    assert!(q.canonical_sql.contains("IS FALSE"));
    assert!(q.canonical_sql.contains("IS NOT FALSE"));
    assert!(q.canonical_sql.contains("IS NOT DISTINCT FROM"));

    // Typed VALUES coercions, mixed-width unification, single-row non-literal VALUES, SetOp + with_bound_limits.
    let vals_sql = "WITH v(b, i2, i4, i8, f4, f8, num, js, jb, txt) AS (\
        VALUES \
            (CAST('true' AS BOOLEAN), CAST('1' AS SMALLINT), CAST(1 AS SMALLINT), CAST(1 AS INTEGER), \
             CAST('1.5' AS REAL), CAST(1 AS DOUBLE PRECISION), CAST(1 AS NUMERIC), \
             CAST('{}' AS JSON), CAST('{}' AS JSONB), CAST('a' AS VARCHAR(4))), \
            (CAST('false' AS BOOLEAN), CAST(2 AS SMALLINT), 2, 5000000000, \
             CAST(2.5 AS REAL), CAST(2.5 AS DOUBLE PRECISION), 3.5, \
             NULL, CAST(NULL AS JSONB), 'bcdef') \
    ) SELECT DISTINCT * FROM v";
    let vq = expect_query(&parse_wire_sql(vals_sql, &[])).clone();
    assert!(vq.canonical_sql.contains("FROM unnest("));
    assert!(vq.canonical_sql.contains("SELECT DISTINCT *"));

    let single_val = expect_query(&parse_wire_sql("VALUES (1, now())", &[])).clone();
    assert!(single_val.canonical_sql.contains("SELECT $1, now()"));

    let setop_lim = expect_query(&parse_wire_sql(
        "WITH c AS (SELECT id FROM t) SELECT id FROM c UNION ALL SELECT id FROM src INTERSECT ALL SELECT id FROM target EXCEPT ALL SELECT id FROM t LIMIT $1",
        &[oid::INT8],
    ))
    .clone();
    assert_eq!(setop_lim.limit_slot, Some(1));
    let bound_so = setop_lim.with_bound_limits(Some(10), None);
    assert!(matches!(bound_so, pgdorm_compiler::QueryAst::With(_)));

    // DML variants: ParamSlot in INSERT, ON CONFLICT DO NOTHING, derived FROM/USING, MERGE with Select/pg_temp/Delete/DoNothing, UNNEST in JOIN.
    let ins_slot = expect_query(&parse_wire_sql(
        "INSERT INTO t (id, status) VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING id",
        &[oid::INT8, oid::TEXT],
    ))
    .clone();
    assert_eq!(
        ins_slot.param_slots,
        vec![Some("$1".into()), Some("$2".into())]
    );

    let upd_der = expect_query(&parse_wire_sql(
        "UPDATE t SET status = s.status FROM (SELECT id, status FROM src) AS s WHERE t.id = s.id",
        &[],
    ))
    .clone();
    assert!(upd_der
        .canonical_sql
        .contains("WITH _wire_sub_0 AS NOT MATERIALIZED"));

    let del_der = expect_query(&parse_wire_sql(
        "DELETE FROM t USING (SELECT id FROM src) AS s WHERE t.id = s.id RETURNING *",
        &[],
    ))
    .clone();
    assert!(del_der
        .canonical_sql
        .contains("WITH _wire_sub_0 AS NOT MATERIALIZED"));

    let merge_sel = expect_query(&parse_wire_sql(
        "MERGE INTO target USING (SELECT id, val FROM src) AS s ON s.id = target.id \
         WHEN MATCHED THEN DELETE WHEN NOT MATCHED THEN DO NOTHING",
        &[],
    ))
    .clone();
    assert!(merge_sel.canonical_sql.contains("DELETE"));
    assert!(merge_sel.canonical_sql.contains("DO NOTHING"));

    let merge_tmp = expect_query(&parse_wire_sql(
        "MERGE INTO target USING pg_temp.stage AS s ON target.id = s.id WHEN MATCHED THEN DO NOTHING",
        &[],
    ))
    .clone();
    assert!(merge_tmp.canonical_sql.contains("pg_temp.stage"));

    let join_unnest = expect_query(&parse_wire_sql(
        "SELECT t.id, u.x FROM t JOIN UNNEST(ARRAY[1, 2]) AS u(x) ON t.id = u.x",
        &[],
    ))
    .clone();
    assert!(join_unnest.canonical_sql.contains("JOIN unnest("));
}

#[test]
fn covers_additional_ddl_utility_and_skip_error_paths() {
    // Additional DDL & utility statements + keyword fallbacks.
    let more_ddl = [
        "CREATE VIEW v AS SELECT 1",
        "CREATE SCHEMA s1",
        "CREATE SEQUENCE seq1",
        "DROP FUNCTION IF EXISTS f1()",
        "DROP EXTENSION IF EXISTS hstore",
        "ALTER VIEW v RENAME TO v2",
        "CREATE POLICY p1 ON t FOR SELECT USING (true)",
    ];
    for sql in more_ddl {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            matches!(stmts[0].kind, WireStmtKind::Ddl { .. }),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
    }

    let more_util = [
        ("PREPARE p1 (INT) AS SELECT $1", UtilityKind::Prepare),
        ("EXECUTE p1(1)", UtilityKind::Execute),
        ("CALL my_proc(1)", UtilityKind::Call),
        ("NOTIFY ch, 'payload'", UtilityKind::ListenNotify),
        ("UNLISTEN ch", UtilityKind::ListenNotify),
        ("RESET SESSION AUTHORIZATION", UtilityKind::Reset),
        ("SET LOCAL search_path TO public, dorm", UtilityKind::Set),
        ("CLUSTER t USING idx_t", UtilityKind::Other),
        ("ANALYSE VERBOSE t", UtilityKind::Analyze),
        ("VACUUM (ANALYZE, VERBOSE) t", UtilityKind::Vacuum),
        ("DISCARD TEMP", UtilityKind::DiscardOther),
        (
            "DEALLOCATE my_stmt",
            UtilityKind::DeallocateNamed("my_stmt".into()),
        ),
        // Comment-prefixed fallback statements.
        (
            "/* lead */ -- line\nBEGIN ISOLATION LEVEL SERIALIZABLE, DEFERRABLE",
            UtilityKind::Other,
        ),
    ];
    for (sql, expected) in &more_util[..more_util.len() - 1] {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            matches!(&stmts[0].kind, WireStmtKind::Utility { kind, .. } if kind == expected),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
    }
    let commented_tx = parse_wire_sql(more_util[more_util.len() - 1].0, &[]);
    assert!(matches!(
        commented_tx[0].kind,
        WireStmtKind::TxControl(TxControlKind::Begin)
    ));

    // Additional UnsupportedSql tags.
    let more_skips = [
        ("SELECT $0 FROM t", "non_pg_placeholder"),
        ("SELECT id FROM t WHERE id <> ALL($1)", "ne_all_slot"),
        ("SELECT id FROM t WHERE id > ANY($1)", "any_op"),
        ("SELECT id FROM t WHERE id > ALL($1)", "all_op"),
        ("SELECT a.b.c.d FROM t", "compound_identifier"),
        ("SELECT CAST(x AS BIT(4)) FROM t", "data_type"),
        (
            "INSERT INTO t (a, b) VALUES (1), (2)",
            "insert_column_mismatch",
        ),
        (
            "INSERT INTO t VALUES (1), (2) ON CONFLICT (id) DO NOTHING",
            "multi_row_insert_expr",
        ),
        (
            "INSERT INTO t (a) VALUES (now()), (now())",
            "multi_row_insert_expr",
        ),
        (
            "SELECT id FROM t JOIN (src JOIN target ON src.id = target.id) ON t.id = src.id",
            "nested_join_tree",
        ),
        ("SELECT SUM(id) OVER w FROM t", "named_window"),
        ("SELECT func(a => 1) FROM t", "named_func_arg"),
        ("SELECT id FROM t FETCH FIRST 5 ROWS ONLY", "query_modifier"),
        (
            "SELECT id FROM t UNION SELECT id FROM src OFFSET 2",
            "set_op_offset",
        ),
        (
            "SELECT id FROM t UNION SELECT id FROM src FOR UPDATE",
            "set_op_lock",
        ),
    ];
    for (sql, expected_tag) in more_skips {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            matches!(
                &stmts[0].kind,
                WireStmtKind::Skipped {
                    reason: ProbeSkipReason::UnsupportedSql(tag)
                } if tag == expected_tag
            ),
            "sql={sql}, expected={expected_tag}, got={:?}",
            stmts[0].kind
        );
    }

    // Comment-only & empty inputs produce 0 statements.
    assert!(parse_wire_sql("  ; -- only comment\n /* block */ ; ", &[]).is_empty());
}

#[test]
fn covers_edge_queries_fallbacks_and_table_collection_paths() {
    let schema = ducklake_schema();

    // Parenthesized query, nested join in FROM, derived column alias, non-ALL recursive CTE,
    // SetOp with direct with_bound_limits, NULLIF, reverse literal comparisons, COUNT(t.*).
    let pq = expect_query(&parse_wire_sql("(SELECT id FROM t)", &[])).clone();
    assert!(pq.canonical_sql.contains("SELECT id\nFROM t"));

    let nested_from = expect_query(&parse_wire_sql(
        "SELECT t.id FROM (t JOIN src ON t.id = src.id) WHERE 'a' = t.status AND 'b' IS DISTINCT FROM t.status AND 'abc' LIKE 'a%' AND 5 BETWEEN 1 AND 10 AND CASE 'x' WHEN 'x' THEN true ELSE false END",
        &[],
    ))
    .clone();
    assert!(nested_from.canonical_sql.contains("JOIN src"));

    let der_cols = expect_query(&parse_wire_sql(
        "SELECT sub.x, COUNT(sub.*), NULLIF(sub.x, 'none') \
         FROM (SELECT status FROM t) AS sub(x) \
         GROUP BY sub.x \
         ORDER BY (SELECT COUNT(*) FROM src)",
        &[],
    ))
    .clone();
    assert!(der_cols.canonical_sql.contains("_wire_sub_0 (x)"));

    let rec_union = expect_query(&parse_wire_sql(
        "WITH RECURSIVE r(n) AS (SELECT 1 UNION SELECT n + 1 FROM r WHERE n < 5) SELECT n FROM r",
        &[],
    ))
    .clone();
    assert!(rec_union.canonical_sql.contains("UNION\n"));
    assert!(!rec_union.canonical_sql.contains("UNION ALL"));

    let setop_direct = expect_query(&parse_wire_sql(
        "SELECT id FROM t UNION SELECT id FROM src LIMIT $1",
        &[oid::INT8],
    ))
    .clone();
    assert!(matches!(
        setop_direct.with_bound_limits(Some(5), None),
        pgdorm_compiler::QueryAst::SetOp(_)
    ));

    let off_only =
        expect_query(&parse_wire_sql("SELECT id FROM t OFFSET $1", &[oid::INT8])).clone();
    assert_eq!(off_only.offset_slot, Some(1));
    assert!(matches!(
        off_only.with_bound_limits(None, Some(3)),
        pgdorm_compiler::QueryAst::Select(_)
    ));

    // Aggregate inner InList & window InList in QUALIFY + DML expression/subquery table collection.
    let agg_in = expect_query(&parse_wire_sql(
        "SELECT status, SUM(CASE WHEN id IN (1, NULL) THEN 1 ELSE 0 END) \
         FROM t \
         GROUP BY status \
         HAVING COUNT(*) > 0",
        &[],
    ))
    .clone();
    assert!(compile_coverage_probe(&agg_in.ast, &schema).is_ok());

    let qual_win_in = expect_query(&parse_wire_sql(
        "SELECT id FROM t QUALIFY (ROW_NUMBER() OVER (ORDER BY id) IN (1, 2, NULL))",
        &[],
    ))
    .clone();
    assert!(compile_coverage_probe(&qual_win_in.ast, &schema).is_ok());

    let upd_sub = expect_query(&parse_wire_sql(
        "UPDATE t SET status = (SELECT MAX(val) FROM src) WHERE id = 1 + 2",
        &[],
    ))
    .clone();
    assert_eq!(
        upd_sub.referenced_tables,
        vec![(None, "t".into()), (None, "src".into())]
    );

    let ins_expr = expect_query(&parse_wire_sql(
        "INSERT INTO t (id) VALUES ((SELECT MAX(id) FROM src)) RETURNING OLD.id, NEW.id, t.id AS tid, t.*",
        &[],
    ))
    .clone();
    assert_eq!(
        ins_expr.referenced_tables,
        vec![(None, "t".into()), (None, "src".into())]
    );

    // Additional UnsupportedSql paths.
    for (sql, tag) in [
        ("(SELECT id FROM t) LIMIT 1", "parenthesized_query_tail"),
        (
            "SELECT id FROM t WHERE id = ANY(ARRAY[id, 1])",
            "any_array_expr",
        ),
        (
            "SELECT id FROM t WHERE id <> ALL(ARRAY[id, 1])",
            "all_array_expr",
        ),
        (
            "SELECT id FROM t WHERE id = (SELECT id FROM src UNION SELECT id FROM target)",
            "complex_subquery",
        ),
        ("SELECT * FROM LATERAL (SELECT 1) AS x", "lateral_base_from"),
        (
            "SELECT * FROM UNNEST(ARRAY[1]) AS u(a, b, c)",
            "unnest_alias_cols",
        ),
        (
            "SELECT id FROM t JOIN src USING (id) AS u",
            "join_using_alias",
        ),
        (
            "MERGE INTO target t USING src s ON t.id > s.id WHEN MATCHED THEN DELETE",
            "merge_on_condition",
        ),
        (
            "SELECT id FROM t WHERE id IN (SELECT 1 FROM src) AND (1 + +id) > 0",
            "",
        ),
    ] {
        let stmts = parse_wire_sql(sql, &[]);
        if tag.is_empty() {
            assert!(matches!(stmts[0].kind, WireStmtKind::Query(_)), "sql={sql}");
        } else {
            assert!(
                matches!(
                    &stmts[0].kind,
                    WireStmtKind::Skipped { reason: ProbeSkipReason::UnsupportedSql(actual) } if actual == tag
                ),
                "sql={sql}, expected={tag}, got={:?}",
                stmts[0].kind
            );
        }
    }

    // Fallback paths for PG-specific syntax sqlparser does not parse natively.
    let fallback_cases = [
        "ROLLBACK WORK TO SAVEPOINT sp_x WITH INVALID",
        "SET LOCAL search_path = DEFAULT, $user, public INVALID",
        "RESET search_path EXTRA",
        "DISCARD ALL EXTRA",
        "DISCARD PLANS EXTRA",
        "DEALLOCATE PREPARE ALL EXTRA",
        "DEALLOCATE my_plan EXTRA",
        "COPY tbl FROM STDIN WITH (INVALID_OPT 1)",
    ];
    for sql in fallback_cases {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            !matches!(stmts[0].kind, WireStmtKind::Skipped { .. }),
            "expected non-skip fallback for {sql}, got {:?}",
            stmts[0].kind
        );
    }
}

fn parse_one_query(sql: &str, oids: &[u32]) -> LoweredWireQuery {
    let stmts = parse_wire_sql(sql, oids);
    expect_query(&stmts).clone()
}

#[test]
fn collate_at_time_zone_and_boolean_precedence_in_between_and_comparisons() {
    let schema = ducklake_schema();

    // COLLATE inside BETWEEN must parenthesize operands (PG b_expr grammar).
    let collate_sql = "SELECT id FROM t WHERE 'abc' COLLATE \"C\" BETWEEN note COLLATE \"C\" AND note COLLATE \"C\"";
    let q_col = parse_one_query(collate_sql, &[]);
    assert_eq!(
        q_col.canonical_sql,
        "SELECT id\nFROM t\nWHERE ($1 COLLATE \"C\") BETWEEN (note COLLATE \"C\") AND (note COLLATE \"C\")"
    );
    let p_col = compile_coverage_probe(&q_col.ast, &schema).unwrap();
    let probe_sql = &p_col.probe_query.as_ref().unwrap().sql;
    assert!(
        probe_sql.contains("COLLATE \"C\") BETWEEN (note COLLATE \"C\") AND (note COLLATE \"C\")"),
        "got:\n{probe_sql}"
    );

    // AT TIME ZONE inside BETWEEN must parenthesize operands too.
    let atz_sql = "SELECT id FROM t WHERE created_at AT TIME ZONE 'UTC' BETWEEN start_ts AT TIME ZONE 'UTC' AND end_ts AT TIME ZONE 'UTC'";
    let q_atz = parse_one_query(atz_sql, &[]);
    assert!(
        q_atz.canonical_sql.contains("(created_at AT TIME ZONE $1) BETWEEN (start_ts AT TIME ZONE $2) AND (end_ts AT TIME ZONE $3)"),
        "got: {}",
        q_atz.canonical_sql
    );

    // IS NULL and NOT inside higher-precedence binary comparisons preserve grouping.
    let q_prec = parse_one_query(
        "SELECT id FROM t WHERE (status IS NULL) = true AND (NOT active) = false",
        &[],
    );
    assert!(
        q_prec
            .canonical_sql
            .contains("(status IS NULL) = $1 AND (NOT (active)) = $2"),
        "got: {}",
        q_prec.canonical_sql
    );
}

#[test]
fn coalesce_null_check_probe_types_unknown_params_as_text() {
    let schema = ducklake_schema();
    // Constrained literal in COALESCE stays PgType::Unknown in canonical SQL,
    // while standalone ($k) IS [NOT] NULL probe binds PgType::Text (OID 25).
    let q = parse_one_query("SELECT coalesce(path, '') FROM ducklake_data_file", &[]);
    assert_eq!(q.param_types, vec![PgType::Unknown]);
    let probe = compile_coverage_probe(&q.ast, &schema).unwrap();
    let pq = probe.probe_query.as_ref().unwrap();
    assert!(
        pq.param_types.iter().all(|ty| *ty == PgType::Text),
        "probe params must never carry PgType::Unknown in IS [NOT] NULL: {:?}",
        pq.param_types
    );

    // Extended query ParamSlot with OID 0 inside COALESCE also resolves to PgType::Text in IS [NOT] NULL.
    let q_slot = parse_one_query("SELECT coalesce(path, $1) FROM ducklake_data_file", &[0]);
    assert_eq!(q_slot.param_types, vec![PgType::Unknown]);
    let p_slot = compile_coverage_probe(&q_slot.ast, &schema).unwrap();
    let pq_slot = p_slot.probe_query.as_ref().unwrap();
    assert!(
        pq_slot.param_types.iter().all(|ty| *ty == PgType::Text),
        "slot probe params must resolve PgType::Unknown to Text: {:?}",
        pq_slot.param_types
    );
}

#[test]
fn unqualified_correlated_outer_columns_stay_inline_in_subquery_probes() {
    let schema = pgdorm_compiler::SchemaNullability::from_pairs(
        [
            (
                "public.ducklake_snapshot".into(),
                vec!["snapshot_id".into()],
            ),
            ("public.ducklake_view".into(), vec!["view_id".into()]),
            ("t".into(), vec!["id".into()]),
            ("src".into(), vec!["id".into()]),
        ],
        Vec::<String>::new(),
    );

    // Unqualified outer columns `begin_snapshot` and `end_snapshot` inside NOT EXISTS
    // must NOT be hoisted into a standalone CTE where ducklake_view is out of scope.
    let del_sql = "DELETE FROM public.ducklake_view \
        WHERE end_snapshot IS NOT NULL \
          AND NOT EXISTS ( \
            SELECT 1 FROM public.ducklake_snapshot \
            WHERE snapshot_id >= begin_snapshot AND snapshot_id < end_snapshot \
          )";
    let q_del = parse_one_query(del_sql, &[]);
    let probe = compile_coverage_probe(&q_del.ast, &schema).unwrap();
    let pq_sql = &probe.probe_query.as_ref().unwrap().sql;
    assert!(
        !pq_sql.contains("_cov_p1"),
        "correlated unqualified NOT EXISTS must not hoist standalone CTE:\n{pq_sql}"
    );
    assert!(pq_sql.contains("NOT EXISTS"));

    // Unqualified inner NOT NULL column `id` in `src` IS provably inner -> hoisted standalone.
    let q_uncorr = parse_one_query(
        "SELECT id FROM t WHERE id IN (SELECT id FROM src WHERE id > 0 ORDER BY id)",
        &[],
    );
    let p_uncorr = compile_coverage_probe(&q_uncorr.ast, &schema).unwrap();
    let pq_uncorr = &p_uncorr.probe_query.as_ref().unwrap().sql;
    assert!(
        pq_uncorr.contains("_cov_p1"),
        "provably inner unqualified column should hoist standalone:\n{pq_uncorr}"
    );

    // Output alias in ORDER BY + UNNEST subquery + EXCLUDED inside ON CONFLICT DO UPDATE EXISTS.
    let q_alias = parse_one_query(
        "SELECT id FROM t WHERE EXISTS (SELECT id AS k FROM src WHERE id > 0 ORDER BY k)",
        &[],
    );
    let p_alias = compile_coverage_probe(&q_alias.ast, &schema).unwrap();
    assert!(p_alias
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("_cov_p1"));

    let q_unnest_sub = parse_one_query(
        "SELECT id FROM t WHERE EXISTS (SELECT 1 FROM UNNEST(ARRAY[1, 2]) AS u(v) WHERE v > 0)",
        &[],
    );
    let p_unnest_sub = compile_coverage_probe(&q_unnest_sub.ast, &schema).unwrap();
    assert!(p_unnest_sub
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("_cov_p1"));

    let q_excl = parse_one_query(
        "INSERT INTO t (id, status) VALUES (1, 'a') \
         ON CONFLICT (id) DO UPDATE SET status = \"excluded\".status \
         WHERE EXISTS (SELECT 1 FROM src WHERE src.id = EXCLUDED.id)",
        &[],
    );
    assert!(q_excl.canonical_sql.contains("EXCLUDED.status"));
    let p_excl = compile_coverage_probe(&q_excl.ast, &schema).unwrap();
    let pq_excl = &p_excl.probe_query.as_ref().unwrap().sql;
    assert!(
        !pq_excl.contains("_cov_p1"),
        "EXCLUDED ref is correlated:\n{pq_excl}"
    );
}

#[test]
fn three_valued_nulls_typed_literals_case_and_tuple_string_contexts() {
    let schema = ducklake_schema();

    // Typed literals (DATE, INTERVAL, INT, BOOL) constrain sibling bare string literals to Unknown.
    let q_date_cmp = parse_one_query(
        "SELECT id FROM t WHERE '2026-01-01' = DATE '2026-01-01' \
         AND DATE '2026-01-01' BETWEEN '2026-01-01' AND '2026-12-31' \
         AND DATE '2026-01-01' IN ('2026-01-01', '2026-01-02') \
         AND COALESCE(NULL, DATE '2026-01-01', '2026-01-02') IS NOT NULL",
        &[],
    );
    assert_eq!(q_date_cmp.param_types[0], PgType::Unknown);
    assert_eq!(q_date_cmp.param_types[3], PgType::Unknown);
    assert_eq!(q_date_cmp.param_types[4], PgType::Unknown);
    assert_eq!(
        q_date_cmp.param_types[6],
        PgType::Array(Box::new(PgType::Unknown))
    );
    assert_eq!(q_date_cmp.param_types[8], PgType::Unknown);

    // CASE result arms with a typed arm constrain sibling bare strings to PgType::Unknown,
    // while all-untyped CASE result arms stay PgType::Text.
    let q_case_typed = parse_one_query(
        "SELECT CASE WHEN id > 0 THEN '2026-01-01' ELSE created_at END, \
                CASE WHEN id > 0 THEN 'yes' ELSE NULL END, \
                CASE WHEN id > 0 THEN 1 END \
         FROM t",
        &[],
    );
    assert_eq!(
        q_case_typed.param_types,
        vec![
            PgType::Int4,
            PgType::Unknown,
            PgType::Int4,
            PgType::Text,
            PgType::Int4,
            PgType::Int4,
        ]
    );
    let p_case = compile_coverage_probe(&q_case_typed.ast, &schema).unwrap();
    assert!(!p_case.branches.is_empty());

    // 3-valued NULL comparisons vs 2-valued IS [NOT] DISTINCT FROM.
    let q_null_cmp = parse_one_query(
        "SELECT id FROM t WHERE id = NULL AND id IS DISTINCT FROM NULL",
        &[],
    );
    let p_null_cmp = compile_coverage_probe(&q_null_cmp.ast, &schema).unwrap();
    let has_eq_null_unknown = p_null_cmp
        .branches
        .iter()
        .any(|b| b.sql_fragment == "id = NULL" && b.outcome == "unknown");
    let has_distinct_unknown = p_null_cmp
        .branches
        .iter()
        .any(|b| b.sql_fragment == "id IS DISTINCT FROM NULL" && b.outcome == "unknown");
    assert!(has_eq_null_unknown, "id = NULL must retain unknown outcome");
    assert!(
        !has_distinct_unknown,
        "IS DISTINCT FROM NULL is strictly 2-valued"
    );

    // Row-value tuple comparison constrains bare string elements.
    let q_tuple = parse_one_query(
        "SELECT id FROM t WHERE (id, created_at) = (1, '2026-01-01') \
         AND (id, created_at) IN ((1, '2026-01-01'), (2, '2026-01-02'))",
        &[],
    );
    assert_eq!(
        q_tuple.param_types,
        vec![
            PgType::Int4,
            PgType::Unknown,
            PgType::Int4,
            PgType::Unknown,
            PgType::Int4,
            PgType::Unknown,
        ]
    );
}

#[test]
fn cte_topological_hoisting_recursive_edge_cases_and_comma_lateral() {
    // Derived table inside user CTE must be emitted BEFORE the user CTE.
    let q_cte_sub = parse_one_query(
        "WITH a AS (SELECT id FROM (SELECT id FROM src WHERE id > 1) sub) SELECT id FROM a",
        &[],
    );
    let pos_sub = q_cte_sub.canonical_sql.find("_wire_sub_0 AS").unwrap();
    let pos_a = q_cte_sub.canonical_sql.find("a AS (").unwrap();
    assert!(
        pos_sub < pos_a,
        "hoisted derived table must precede referencing CTE:\n{}",
        q_cte_sub.canonical_sql
    );

    // Derived table inside nested WITH stays scoped to the nested WITH.
    let q_nested_with = parse_one_query(
        "SELECT * FROM (WITH inner_c AS (SELECT id FROM src) SELECT * FROM (SELECT id FROM inner_c) s) outer_s",
        &[],
    );
    assert!(q_nested_with.canonical_sql.contains("WITH inner_c AS"));
    assert!(q_nested_with.canonical_sql.contains("_wire_sub_"));

    // Recursive CTE with LIMIT preserves WITH RECURSIVE; schema-qualified table does not falsely self-ref.
    let q_rec_lim = parse_one_query(
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5 LIMIT 3) SELECT * FROM r",
        &[],
    );
    assert!(q_rec_lim.canonical_sql.starts_with("WITH RECURSIVE r AS"));

    let q_non_rec_qual = parse_one_query(
        "WITH RECURSIVE t AS (SELECT id FROM public.t UNION ALL SELECT id FROM public.t) SELECT id FROM t",
        &[],
    );
    assert!(
        !q_non_rec_qual.canonical_sql.starts_with("WITH RECURSIVE"),
        "schema-qualified public.t is not a recursive reference to CTE t:\n{}",
        q_non_rec_qual.canonical_sql
    );

    // Derived table inside recursive CTE that self-references the recursive CTE skips honestly.
    let rec_derived = parse_wire_sql(
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM (SELECT n FROM r) sub WHERE n < 5) SELECT * FROM r",
        &[],
    );
    assert!(matches!(
        &rec_derived[0].kind,
        WireStmtKind::Skipped { reason: ProbeSkipReason::UnsupportedSql(tag) }
            if tag == "recursive_cte_derived_table"
    ));

    // Comma-joined LATERAL and parenthesized top-level COPY query with LIMIT $1.
    let q_comma_lat = parse_one_query(
        "SELECT t.id, sub.id FROM t, LATERAL (SELECT id FROM src WHERE src.id = t.id) AS sub",
        &[],
    );
    assert!(q_comma_lat.canonical_sql.contains("CROSS JOIN LATERAL"));

    let copy_stmts = parse_wire_sql(
        "COPY ((SELECT id FROM t LIMIT $1)) TO STDOUT (FORMAT csv)",
        &[oid::INT8],
    );
    let q_copy = expect_copy_out(&copy_stmts);
    assert_eq!(q_copy.limit_slot, Some(1));

    // Table alias column lists on non-hoisted factors skip honestly rather than dropping columns.
    for sql in [
        "SELECT a.x FROM t AS a(x)",
        "SELECT sub.x FROM t CROSS JOIN LATERAL (SELECT id FROM src) AS sub(x)",
        "UPDATE t AS a(x) SET status = 'ok'",
    ] {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            matches!(
                &stmts[0].kind,
                WireStmtKind::Skipped { reason: ProbeSkipReason::UnsupportedSql(tag) }
                    if tag == "table_alias_columns"
            ),
            "sql={sql}, got={:?}",
            stmts[0].kind
        );
    }
}

#[test]
fn dml_with_ctes_columnless_insert_many_and_merge_aliases() {
    let schema = ducklake_schema();

    // WITH ... UPDATE / DELETE with derived table in FROM/USING emits a single WITH block
    // and preserves qualified RETURNING expressions.
    let q_with_upd = parse_one_query(
        "WITH c AS (SELECT id FROM src) \
         UPDATE target SET status = 'done' \
         FROM (SELECT id FROM c) sub \
         WHERE target.id = sub.id \
         RETURNING target.id + 1 AS next_id",
        &[],
    );
    assert_eq!(
        q_with_upd.canonical_sql.matches("WITH ").count(),
        1,
        "must emit single WITH:\n{}",
        q_with_upd.canonical_sql
    );
    assert!(
        q_with_upd
            .canonical_sql
            .contains("RETURNING target.id + $2 AS next_id"),
        "must keep target qualifier in multi-table RETURNING expr:\n{}",
        q_with_upd.canonical_sql
    );

    // Columnless multi-row INSERT INTO tbl VALUES (...), (...) lowers to constant-shape InsertMany.
    let q_ins2 = parse_one_query(
        "INSERT INTO public.ducklake_column VALUES (1, NULL, 'order_id', true), (2, NULL, 'total', false)",
        &[],
    );
    let q_ins3 = parse_one_query(
        "INSERT INTO public.ducklake_column VALUES (1, NULL, 'a', true), (2, NULL, 'b', false), (3, NULL, 'c', true)",
        &[],
    );
    assert_eq!(q_ins2.shape_hash, q_ins3.shape_hash);
    assert_eq!(q_ins2.canonical_sql, q_ins3.canonical_sql);
    assert!(q_ins2
        .canonical_sql
        .starts_with("INSERT INTO public.ducklake_column\nSELECT u.c0"));
    assert!(compile_coverage_probe(&q_ins2.ast, &schema).is_ok());

    // MERGE with custom target/source aliases rewrites aliases in ON filter and actions to t/s.
    let q_merge = parse_one_query(
        "MERGE INTO target AS tgt USING src AS src_alias \
         ON tgt.id = src_alias.id AND tgt.status = 'open' \
         WHEN MATCHED THEN UPDATE SET status = src_alias.status || tgt.status \
         WHEN NOT MATCHED THEN INSERT (id, status) VALUES (src_alias.id, src_alias.status)",
        &[],
    );
    assert!(
        !q_merge.canonical_sql.contains("tgt.") && !q_merge.canonical_sql.contains("src_alias."),
        "MERGE aliases must rewrite to t/s:\n{}",
        q_merge.canonical_sql
    );
    assert!(q_merge.canonical_sql.contains("t.status = $1"));
    assert!(q_merge.canonical_sql.contains("s.status || t.status"));
}

#[test]
fn array_literals_large_in_lists_volatile_skips_and_utf8_splitter() {
    let schema = ducklake_schema();

    // Standalone ARRAY[...] literals, empty ARRAY[]::T[], cast ANY/ALL arrays, float/timetz casts,
    // regex SUBSTRING(... FROM 'pat' FOR '#'), and numeric/float coercion.
    let q_arr = parse_one_query(
        "SELECT ARRAY[1, NULL, 2], ARRAY[]::int[], ARRAY[]::my_enum[], ARRAY['a'::my_enum], \
                CAST(id AS FLOAT), CAST(id AS FLOAT(20)), CAST(ts AS TIME WITH TIME ZONE), \
                SUBSTRING(status FROM '%#\"o_b#\"%' FOR '#') \
         FROM t \
         WHERE tags && ARRAY['a', 'b'] \
           AND id = ANY(ARRAY[1, 2]::bigint[]) \
           AND status <> ALL(ARRAY['x', 'y']::text[]) \
           AND score IN (1::smallint::int4, 2::smallint::bigint, 1.5::numeric(4,1), 2.5::numeric(6,2), 3.0::float4) \
           AND status IN ('a', 'b'::text)",
        &[],
    );
    assert!(q_arr.canonical_sql.contains("substring(status,"));
    assert!(q_arr.canonical_sql.contains("AS DOUBLE PRECISION)"));
    assert!(q_arr.canonical_sql.contains("AS REAL)"));
    assert!(q_arr.canonical_sql.contains("AS timetz)"));
    assert!(q_arr.canonical_sql.contains("= ANY("));
    assert!(q_arr.canonical_sql.contains("<> ALL("));

    // Large IN (...) lists preserve constant shape.
    let big_in = format!(
        "SELECT id FROM t WHERE id IN ({})",
        (1..=250)
            .map(|n| n.to_string())
            .collect::<Vec<_>>()
            .join(", ")
    );
    let q_small = parse_one_query("SELECT id FROM t WHERE id IN (1, 2)", &[]);
    let q_big = parse_one_query(&big_in, &[]);
    assert_eq!(q_small.shape_hash, q_big.shape_hash);
    assert_eq!(q_small.canonical_sql, q_big.canonical_sql);

    // Volatile functions skip cleanly in compile_coverage_probe.
    for (sql, fn_name) in [
        ("SELECT random() FROM t", "random"),
        ("SELECT nextval('t_id_seq') FROM t", "nextval"),
        ("SELECT clock_timestamp() FROM t", "clock_timestamp"),
    ] {
        let q = parse_one_query(sql, &[]);
        assert!(
            matches!(
                compile_coverage_probe(&q.ast, &schema),
                Err(ProbeSkipReason::VolatileFunction(ref n)) if n == fn_name
            ),
            "expected VolatileFunction({fn_name}) for {sql}"
        );
    }

    // Splitter respects UTF-8 identifiers and tagged dollar quotes, plus table collection covers DML clauses.
    let slices = pgdorm_wirecov::wire_sql::split_sql_statements(
        "SELECT $täg$;$täg$; SELECT /* /* ; */ */ E'a\\';b'; SELECT 'x'",
    );
    assert_eq!(slices.len(), 3);

    let q_refs = parse_one_query(
        "INSERT INTO t (id, status) VALUES (1, 'a') \
         ON CONFLICT (id) DO UPDATE SET status = (SELECT status FROM src LIMIT 1) \
         WHERE EXISTS (SELECT 1 FROM target) \
         RETURNING (SELECT COUNT(*) FROM ducklake_metadata)",
        &[],
    );
    assert!(q_refs.referenced_tables.contains(&(None, "src".into())));
    assert!(q_refs.referenced_tables.contains(&(None, "target".into())));
    assert!(q_refs
        .referenced_tables
        .contains(&(None, "ducklake_metadata".into())));
}

#[test]
fn typed_array_skips_synthetic_lateral_aliases_and_with_dml_variants() {
    let schema = ducklake_schema();

    // Typed NULL inside ARRAY[...], Int2->Int2 cast, and honest skips on untyped/NULL cast ANY arrays.
    let q_typed_null_arr = parse_one_query(
        "SELECT ARRAY[NULL::int, 1], ARRAY[1::smallint::smallint, 2::smallint]",
        &[],
    );
    assert_eq!(
        q_typed_null_arr.param_types,
        vec![
            PgType::Array(Box::new(PgType::Int4)),
            PgType::Array(Box::new(PgType::Int2)),
        ]
    );
    for (sql, tag) in [
        ("SELECT ARRAY[] FROM t", "array_expr"),
        (
            "SELECT id FROM t WHERE id = ANY(ARRAY[1, NULL]::bigint[])",
            "any_array_expr",
        ),
        (
            "SELECT id FROM t WHERE id <> ALL(ARRAY[1, NULL]::bigint[])",
            "all_array_expr",
        ),
        ("SELECT id FROM t WHERE id = ANY((1)::int)", "any_op"),
        (
            "SELECT id FROM t WHERE id = ANY(ARRAY[1]::int)",
            "any_array_expr",
        ),
    ] {
        let stmts = parse_wire_sql(sql, &[]);
        assert!(
            matches!(
                &stmts[0].kind,
                WireStmtKind::Skipped { reason: ProbeSkipReason::UnsupportedSql(actual) } if actual == tag
            ),
            "sql={sql}, expected={tag}, got={:?}",
            stmts[0].kind
        );
    }

    // Outer tableless SELECT with EXISTS (outer_has_rels == false) + nested LATERAL SetOp/With in EXISTS.
    let q_no_outer = parse_one_query(
        "SELECT 1 WHERE EXISTS (SELECT id FROM src WHERE id > 0)",
        &[],
    );
    assert!(compile_coverage_probe(&q_no_outer.ast, &schema).is_ok());

    let q_lat_setop = parse_one_query(
        "SELECT id FROM t WHERE EXISTS (\
            SELECT 1 FROM src \
            CROSS JOIN LATERAL (SELECT id FROM target WHERE target.id = t.id UNION SELECT id FROM target) AS u\
        )",
        &[],
    );
    let p_lat_setop = compile_coverage_probe(&q_lat_setop.ast, &schema).unwrap();
    assert!(!p_lat_setop
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("_cov_p1"));

    let q_lat_with = parse_one_query(
        "SELECT id FROM t WHERE EXISTS (\
            SELECT 1 FROM src \
            CROSS JOIN LATERAL (WITH w AS (SELECT id FROM target WHERE target.id = t.id) SELECT id FROM w) AS u\
        )",
        &[],
    );
    let p_lat_with = compile_coverage_probe(&q_lat_with.ast, &schema).unwrap();
    assert!(!p_lat_with
        .probe_query
        .as_ref()
        .unwrap()
        .sql
        .contains("_cov_p1"));

    // Recursive CTE referencing itself through LATERAL + unaliased lateral synthetic names increment.
    let q_rec_lat = parse_one_query(
        "WITH RECURSIVE r AS (\
            SELECT 1 AS n \
            UNION ALL \
            SELECT x.n FROM src CROSS JOIN LATERAL (SELECT n + 1 AS n FROM r WHERE n < 5) AS x\
        ) SELECT * FROM r",
        &[],
    );
    assert!(q_rec_lat.canonical_sql.starts_with("WITH RECURSIVE r AS"));

    let q_unaliased_lat = parse_one_query(
        "SELECT t.id FROM t \
         CROSS JOIN LATERAL (SELECT 1) \
         CROSS JOIN LATERAL (SELECT 2)",
        &[],
    );
    assert!(q_unaliased_lat.canonical_sql.contains("AS _lat_0"));
    assert!(q_unaliased_lat.canonical_sql.contains("AS _lat_1"));

    // WITH ... INSERT / DELETE / MERGE emit a single WITH block, and GROUP BY subqueries register tables.
    for sql in [
        "WITH c AS (SELECT id FROM src) INSERT INTO target (id) SELECT id FROM (SELECT id FROM c) sub",
        "WITH c AS (SELECT id FROM src) DELETE FROM target USING (SELECT id FROM c) sub WHERE target.id = sub.id",
        "WITH c AS (SELECT id FROM src) MERGE INTO target USING src ON target.id = src.id WHEN MATCHED THEN DELETE",
    ] {
        let q = parse_one_query(sql, &[]);
        assert_eq!(q.canonical_sql.matches("WITH ").count(), 1, "sql={sql}");
    }

    let q_gb_refs = parse_one_query(
        "SELECT id FROM t \
         GROUP BY id, ROLLUP(((SELECT MAX(id) FROM src))), GROUPING SETS ((((SELECT MIN(id) FROM target))))",
        &[],
    );
    assert!(q_gb_refs.referenced_tables.contains(&(None, "src".into())));
    assert!(q_gb_refs
        .referenced_tables
        .contains(&(None, "target".into())));
}

#[test]
fn wire_coverage_probe_preserves_unqualified_pg_temp_tables() {
    let schema = pgdorm_compiler::SchemaNullability::default();
    let q_upd = parse_one_query(
        "UPDATE public.dml_target SET qty = \"update_data_tmp\".qty \
         FROM \"update_data_tmp\" \
         WHERE dml_target.id = \"update_data_tmp\".id AND dml_target.qty > 0",
        &[],
    );
    let p_upd = pgdorm_compiler::compile_wire_coverage_probe(&q_upd.ast, &schema).unwrap();
    let upd_sql = &p_upd.probe_query.as_ref().unwrap().sql;
    assert!(
        upd_sql.contains("FROM public.dml_target, update_data_tmp"),
        "{upd_sql}"
    );
    assert!(!upd_sql.contains("public.update_data_tmp"), "{upd_sql}");

    let q_del = parse_one_query(
        "DELETE FROM public.dml_target USING delete_data_tmp WHERE dml_target.id = delete_data_tmp.id",
        &[],
    );
    let p_del = pgdorm_compiler::compile_wire_coverage_probe(&q_del.ast, &schema).unwrap();
    let del_sql = &p_del.probe_query.as_ref().unwrap().sql;
    assert!(
        del_sql.contains("FROM public.dml_target, delete_data_tmp"),
        "{del_sql}"
    );
    assert!(!del_sql.contains("public.delete_data_tmp"), "{del_sql}");

    let q_join = parse_one_query(
        "SELECT dml_target.id FROM public.dml_target LEFT JOIN temp_stage ON dml_target.id = temp_stage.id WHERE dml_target.qty > 0",
        &[],
    );
    let p_join = pgdorm_compiler::compile_wire_coverage_probe(&q_join.ast, &schema).unwrap();
    let join_sql = &p_join.probe_query.as_ref().unwrap().sql;
    assert!(!join_sql.contains("public.temp_stage"), "{join_sql}");

    let q_merge = parse_one_query(
        "MERGE INTO public.dml_target AS t USING temp_stage AS s ON t.id = s.id WHEN MATCHED THEN DELETE",
        &[],
    );
    assert!(
        !q_merge.canonical_sql.contains("public.temp_stage"),
        "{}",
        q_merge.canonical_sql
    );
    let p_merge = pgdorm_compiler::compile_wire_coverage_probe(&q_merge.ast, &schema).unwrap();
    let merge_sql = &p_merge.probe_query.as_ref().unwrap().sql;
    assert!(!merge_sql.contains("public.temp_stage"), "{merge_sql}");
}

#[test]
fn like_escape_conditional_merge_not_matched_by_source_and_system_cols() {
    let schema = pgdorm_compiler::SchemaNullability::from_pairs(
        [
            (
                "t".into(),
                vec![
                    "id".into(),
                    "name".into(),
                    "ctid".into(),
                    "xmin".into(),
                    "xmax".into(),
                    "tableoid".into(),
                ],
            ),
            ("src".into(), vec!["id".into(), "val".into()]),
        ],
        Vec::<String>::new(),
    );

    // 1) LIKE / NOT LIKE / ILIKE / NOT ILIKE ... ESCAPE lowers cleanly & probes without skip.
    for (sql, expected_frag) in [
        (
            "SELECT id FROM t WHERE name LIKE '%x' ESCAPE '!'",
            "LIKE $1 ESCAPE $2",
        ),
        (
            "SELECT id FROM t WHERE name NOT LIKE '%x' ESCAPE '!'",
            "NOT LIKE $1 ESCAPE $2",
        ),
        (
            "SELECT id FROM t WHERE name ILIKE '%x' ESCAPE '!'",
            "ILIKE $1 ESCAPE $2",
        ),
        (
            "SELECT id FROM t WHERE name NOT ILIKE '%x' ESCAPE '!'",
            "NOT ILIKE $1 ESCAPE $2",
        ),
    ] {
        let q = parse_one_query(sql, &[]);
        assert!(
            q.canonical_sql.contains(expected_frag),
            "got:\n{}",
            q.canonical_sql
        );
        let p = compile_coverage_probe(&q.ast, &schema).unwrap();
        assert_eq!(
            p.branches.len(),
            2,
            "NOT NULL name -> 2 branches (true/false)"
        );
    }

    // 2) Conditional MERGE AND <cond> + WHEN NOT MATCHED BY SOURCE lowers & probes via FULL OUTER JOIN.
    let q_merge = parse_one_query(
        "MERGE INTO t USING src s ON t.id = s.id \
         WHEN MATCHED AND s.val > 0 THEN UPDATE SET name = 'ok' \
         WHEN NOT MATCHED BY SOURCE AND t.name = 'old' THEN DELETE",
        &[],
    );
    assert!(q_merge
        .canonical_sql
        .contains("WHEN MATCHED AND s.val > $1 THEN"));
    assert!(q_merge
        .canonical_sql
        .contains("WHEN NOT MATCHED BY SOURCE AND t.name = $3 THEN\n  DELETE"));
    let p_merge = compile_coverage_probe(&q_merge.ast, &schema).unwrap();
    let pm_sql = &p_merge.probe_query.as_ref().unwrap().sql;
    assert!(pm_sql.contains("FULL OUTER JOIN"), "{pm_sql}");
    assert!(
        pm_sql.contains("SELECT true AS _cov_sp, _ms.* FROM"),
        "{pm_sql}"
    );
    assert!(p_merge
        .branches
        .iter()
        .any(|b| b.outcome == "matched_fallthrough"));
    assert!(p_merge
        .branches
        .iter()
        .any(|b| b.outcome == "not_matched_by_source_fallthrough"));

    // 3) PG system columns (ctid, xmin, xmax, tableoid) are NOT NULL -> no unknown outcome.
    let q_sys = parse_one_query(
        "SELECT id FROM t WHERE ctid = '(0,1)'::tid AND xmin = 1 AND xmax = 0 AND tableoid = 1234",
        &[],
    );
    let p_sys = compile_coverage_probe(&q_sys.ast, &schema).unwrap();
    assert!(
        p_sys.branches.iter().all(|b| b.outcome != "unknown"),
        "system columns must not emit unknown: {:?}",
        p_sys.branches
    );
}
