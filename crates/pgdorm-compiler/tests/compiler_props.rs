//! Property-based tests for SQL compiler placeholders, balanced syntax, and `ShapeHash` invariance.
#![allow(clippy::unwrap_used, clippy::too_many_lines)]

use pgdorm_compiler::{
    compile_ddl, compile_select, BinOp, DdlColumn, DdlFk, DdlStmt, Expr, GroupByItem, OrderBy,
    SelectColumn, SelectItem, SelectStmt,
};
use pgdorm_ir::{PgType, Value};

struct SplitMix64(u64);

impl SplitMix64 {
    const fn new(seed: u64) -> Self {
        Self(seed)
    }

    fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
        z ^ (z >> 31)
    }

    fn range(&mut self, max: usize) -> usize {
        (self.next_u64() as usize) % max
    }

    fn coin(&mut self) -> bool {
        (self.next_u64() & 1) == 1
    }
}

const COLS: &[&str] = &["id", "score", "name", "active", "created_at", "weird\"col"];

fn gen_expr(rng: &mut SplitMix64, depth: usize, value_salt: i64) -> Expr {
    if depth == 0 {
        return match rng.range(4) {
            0 => Expr::Column {
                table: if rng.coin() {
                    Some("items".into())
                } else {
                    None
                },
                name: COLS[rng.range(COLS.len())].into(),
            },
            1 => Expr::Param {
                value: Value::Int8((rng.range(1000) as i64).wrapping_add(value_salt)),
                pg_type: PgType::Int8,
            },
            2 => Expr::Param {
                value: Value::Text(format!("val_{}_{}", rng.range(500), value_salt)),
                pg_type: PgType::Text,
            },
            _ => Expr::Param {
                value: Value::Bool((rng.next_u64() ^ (value_salt as u64)) & 1 == 1),
                pg_type: PgType::Bool,
            },
        };
    }

    match rng.range(8) {
        0 => {
            let ops = [
                BinOp::Eq,
                BinOp::Ne,
                BinOp::Lt,
                BinOp::Gt,
                BinOp::And,
                BinOp::Or,
                BinOp::Add,
                BinOp::Sub,
            ];
            Expr::Binary {
                left: Box::new(gen_expr(rng, depth - 1, value_salt)),
                op: ops[rng.range(ops.len())].clone(),
                right: Box::new(gen_expr(rng, depth - 1, value_salt)),
            }
        }
        1 => Expr::Not(Box::new(gen_expr(rng, depth - 1, value_salt))),
        2 => Expr::IsNull(Box::new(gen_expr(rng, depth - 1, value_salt))),
        3 => Expr::IsNotNull(Box::new(gen_expr(rng, depth - 1, value_salt))),
        4 => Expr::Between {
            expr: Box::new(gen_expr(rng, depth - 1, value_salt)),
            low: Box::new(gen_expr(rng, 0, value_salt)),
            high: Box::new(gen_expr(rng, 0, value_salt.wrapping_add(1))),
            negated: rng.coin(),
        },
        5 => Expr::EqAny {
            expr: Box::new(Expr::Column {
                table: Some("items".into()),
                name: "id".into(),
            }),
            elem_type: PgType::Int8,
            values: vec![
                Value::Int8(1_i64.wrapping_add(value_salt)),
                Value::Int8(2_i64.wrapping_add(value_salt)),
            ],
        },
        6 => Expr::Case {
            whens: vec![(
                gen_expr(rng, depth - 1, value_salt),
                gen_expr(rng, 0, value_salt),
            )],
            else_expr: Some(Box::new(gen_expr(rng, 0, value_salt))),
        },
        _ => Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
            name: match pgdorm_compiler::FuncName::parse("coalesce") {
                Ok(n) => n,
                Err(e) => panic!("invalid test func name: {e}"),
            },
            args: vec![
                gen_expr(rng, depth - 1, value_salt),
                gen_expr(rng, 0, value_salt),
            ],
            distinct: false,
            order_by: vec![],
            within_group: vec![],
            filter: None,
            over: None,
        })),
    }
}

fn gen_select(seed: u64, value_salt: i64) -> SelectStmt {
    let mut rng = SplitMix64::new(seed);
    let depth = 1 + rng.range(3);
    let filter = Some(gen_expr(&mut rng, depth, value_salt));
    let has_group = rng.coin();
    let group_by = if has_group {
        vec![GroupByItem::Expr(Expr::Column {
            table: Some("items".into()),
            name: "active".into(),
        })]
    } else {
        Vec::new()
    };
    let having = if has_group && rng.coin() {
        Some(gen_expr(&mut rng, 1, value_salt))
    } else {
        None
    };
    let limit = if rng.coin() {
        Some(1 + (rng.range(50) as i64))
    } else {
        None
    };

    SelectStmt {
        schema: Some("public".into()),
        table: "items".into(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: vec![
            SelectItem::Column(SelectColumn {
                table: Some("items".into()),
                name: "id".into(),
            }),
            SelectItem::Expr {
                expr: gen_expr(&mut rng, 1, value_salt),
                alias: Some("computed".into()),
            },
        ],
        joins: Vec::new(),
        filter,
        group_by,
        having,
        order_by: vec![OrderBy {
            table: Some("items".into()),
            column: "id".into(),
            descending: rng.coin(),
            nulls_first: false,
            nulls_last: false,
            expr: None,
        }],
        limit,
        offset: None,
        for_lock: None,
        tag: Some("prop.select".into()),
    }
}

fn assert_balanced_syntax_and_placeholders(sql: &str, expected_params: usize) {
    let mut paren_depth: i32 = 0;
    let mut in_single = false;
    let mut in_double = false;
    let mut placeholders: Vec<usize> = Vec::new();
    let bytes = sql.as_bytes();
    let mut i = 0;

    while i < bytes.len() {
        let b = bytes[i];
        if in_single {
            if b == b'\'' {
                if i + 1 < bytes.len() && bytes[i + 1] == b'\'' {
                    i += 1;
                } else {
                    in_single = false;
                }
            }
        } else if in_double {
            if b == b'"' {
                if i + 1 < bytes.len() && bytes[i + 1] == b'"' {
                    i += 1;
                } else {
                    in_double = false;
                }
            }
        } else {
            match b {
                b'\'' => in_single = true,
                b'"' => in_double = true,
                b'(' => paren_depth += 1,
                b')' => {
                    paren_depth -= 1;
                    assert!(paren_depth >= 0, "unbalanced ')' in SQL:\n{sql}");
                }
                b'$' => {
                    let start = i + 1;
                    let mut end = start;
                    while end < bytes.len() && bytes[end].is_ascii_digit() {
                        end += 1;
                    }
                    if end > start {
                        let idx: usize = sql[start..end].parse().unwrap();
                        placeholders.push(idx);
                        i = end - 1;
                    }
                }
                _ => {}
            }
        }
        i += 1;
    }

    assert!(!in_single, "unclosed single quote in SQL:\n{sql}");
    assert!(!in_double, "unclosed double quote in SQL:\n{sql}");
    assert_eq!(paren_depth, 0, "unbalanced parentheses in SQL:\n{sql}");
    assert_eq!(
        placeholders.len(),
        expected_params,
        "placeholder count mismatch in SQL:\n{sql}"
    );
    let expected: Vec<usize> = (1..=expected_params).collect();
    assert_eq!(
        placeholders, expected,
        "placeholders not contiguous $1..$N in SQL:\n{sql}"
    );
}

#[test]
fn select_compiler_invariants_and_shape_hash_500_cases() {
    for case_idx in 0..500_u64 {
        let seed = 0x51a0_0000_u64.wrapping_add(case_idx);
        let stmt_a = gen_select(seed, 10);
        let stmt_b = gen_select(seed, 9_999);

        let compiled_a = compile_select(&stmt_a);
        let compiled_b = compile_select(&stmt_b);

        assert_balanced_syntax_and_placeholders(&compiled_a.sql, compiled_a.params.len());
        assert_balanced_syntax_and_placeholders(&compiled_b.sql, compiled_b.params.len());
        assert_eq!(compiled_a.sql, compiled_b.sql, "SQL text must be identical");
        assert_eq!(
            compiled_a.shape_hash, compiled_b.shape_hash,
            "ShapeHash must be invariant to literal parameter values"
        );
        assert_eq!(compiled_a.param_types, compiled_b.param_types);
    }
}

#[test]
fn ddl_compiler_produces_balanced_sql_250_cases() {
    let mut rng = SplitMix64::new(0xdd10_2026);
    for idx in 0..250 {
        let schema = format!("s_{idx}");
        let table = format!("tbl_{}", rng.range(100));
        let col_name = COLS[rng.range(COLS.len())].to_string();
        let stmt = match rng.range(5) {
            0 => DdlStmt::CreateTable {
                schema,
                name: table,
                columns: vec![
                    DdlColumn {
                        name: "id".into(),
                        pg_type: "BIGINT".into(),
                        nullable: false,
                        identity: true,
                        default_sql: None,
                        generated_expr: None,
                        generated_stored: false,
                        collation: None,
                    },
                    DdlColumn {
                        name: col_name,
                        pg_type: "TEXT".into(),
                        nullable: rng.coin(),
                        identity: false,
                        default_sql: Some("'default_val'".into()),
                        generated_expr: None,
                        generated_stored: false,
                        collation: None,
                    },
                ],
                primary_key_name: None,
                pk_columns: vec!["id".into()],
                uniques: Vec::new(),
                temporals: Vec::new(),
                excludes: Vec::new(),
                fks: vec![DdlFk {
                    name: format!("fk_{idx}"),
                    columns: vec!["id".into()],
                    ref_schema: Some("public".into()),
                    ref_table: "parent".into(),
                    ref_columns: vec!["parent_id".into()],
                    on_delete: Some(pgdorm_ir::ReferentialAction::Cascade),
                    deferrable: false,
                    initially_deferred: false,
                    enforced: true,
                    period: false,
                }],
                checks: vec![(format!("chk_{idx}"), "\"id\" > 0".into(), true)],
                partition_by: None,
                unlogged: rng.coin(),
            },
            1 => DdlStmt::AddColumn {
                schema,
                table,
                column: DdlColumn {
                    name: col_name,
                    pg_type: "INTEGER".into(),
                    nullable: true,
                    identity: false,
                    default_sql: Some("0".into()),
                    generated_expr: None,
                    generated_stored: false,
                    collation: None,
                },
            },
            2 => DdlStmt::AlterColumnType {
                schema,
                table,
                column: col_name,
                new_type: "BIGINT".into(),
                using_sql: None,
            },
            3 => DdlStmt::RenameTable {
                schema,
                old_name: table,
                new_name: format!("tbl_new_{idx}"),
            },
            _ => DdlStmt::DropTable {
                schema: Some(schema),
                table,
                cascade: rng.coin(),
            },
        };

        let sql = compile_ddl(&stmt);
        assert!(!sql.is_empty());
        assert_balanced_syntax_and_placeholders(&sql, 0);
    }
}
