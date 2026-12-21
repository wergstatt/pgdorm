#![allow(clippy::unwrap_used, clippy::too_many_lines)]

mod common;

use common::{
    base_select, bin, cte_def, func, join_table, merge_clause, merge_stmt, p_bool, p_i32, p_text,
    qcol, select_col, src_col, ucol,
};
use pgdorm_compiler::{
    compile_ddl_expr, compile_merge, compile_raw, compile_select, compile_with_ctes, BinOp, Expr,
    ExtractField, FrameUnits, FuncName, JoinCondition, JoinKind, LockMode, MergeAction,
    MergeMatchKind, MergeReturningItem, MergeSource, MergeStmt, QueryAst, SelectItem, SelectStmt,
    WithStmt,
};
use pgdorm_ir::{PgRange, PgType, RangeSubType, Value};

fn bare_select(table: &str) -> SelectStmt {
    let mut stmt = base_select(Some("public"), table, &[]);
    stmt.items = vec![select_col(None, "id")];
    stmt
}

#[test]
fn all_sql_enum_variants_roundtrip() {
    for f in [
        "century",
        "day",
        "decade",
        "dow",
        "doy",
        "epoch",
        "hour",
        "isodow",
        "isoyear",
        "julian",
        "microseconds",
        "millennium",
        "milliseconds",
        "minute",
        "month",
        "quarter",
        "second",
        "timezone",
        "timezone_hour",
        "timezone_minute",
        "week",
        "year",
    ] {
        let parsed: ExtractField = f.parse().unwrap();
        assert_eq!(parsed.as_sql(), f.to_ascii_uppercase());
    }
    for j in ["inner", "left", "right", "full", "cross"] {
        assert!(!JoinKind::from_key(j).unwrap().as_sql().is_empty());
    }
    for l in ["update", "no_key_update", "share", "key_share"] {
        assert!(!LockMode::from_key(l).unwrap().as_sql().is_empty());
    }
    for op in [
        "=",
        "<>",
        "IS DISTINCT FROM",
        "IS NOT DISTINCT FROM",
        "<",
        "<=",
        ">",
        ">=",
        "LIKE",
        "NOT LIKE",
        "ILIKE",
        "NOT ILIKE",
        "~",
        "~*",
        "!~",
        "!~*",
        "AND",
        "OR",
        "&&",
        "@>",
        "<@",
        "<<",
        "<<=",
        ">>",
        ">>=",
        "||",
        "@@",
        "+",
        "-",
        "*",
        "/",
        "%",
    ] {
        assert!(!BinOp::from_key(op).unwrap().as_sql().is_empty());
    }
    assert!("not_a_field".parse::<ExtractField>().is_err());
}

#[test]
fn enum_from_key_and_shape_hash_and_tag_sanitization() {
    assert_eq!(FrameUnits::from_key("rows"), Some(FrameUnits::Rows));
    assert_eq!(FrameUnits::from_key("range"), Some(FrameUnits::Range));
    assert_eq!(FrameUnits::from_key("groups"), Some(FrameUnits::Groups));
    assert_eq!(FrameUnits::from_key("bad"), None);
    assert_eq!(JoinKind::from_key("inner"), Some(JoinKind::Inner));
    assert_eq!(JoinKind::from_key("cross"), Some(JoinKind::Cross));
    assert_eq!(JoinKind::from_key("bad"), None);
    assert_eq!(BinOp::from_key("="), Some(BinOp::Eq));
    assert_eq!(BinOp::from_key("bad"), None);
    assert_eq!(LockMode::from_key("update"), Some(LockMode::ForUpdate));
    assert_eq!(LockMode::from_key("bad"), None);
    let fn_name: FuncName = "lower".parse().unwrap();
    assert_eq!(fn_name.to_string(), "lower");
    assert!("a.".parse::<FuncName>().is_err());
    assert_eq!(BinOp::Mul.precedence(), 8);

    // Distinct custom PG types and arrays must hash distinctly
    let hash_for =
        |ty: PgType| compile_raw("SELECT $1".into(), vec![Value::Null], vec![ty], true).shape_hash;
    let h1 = hash_for(PgType::Custom("citext".into()));
    let h2 = hash_for(PgType::Custom("ltree".into()));
    let h3 = hash_for(PgType::Array(Box::new(PgType::Custom("citext".into()))));
    let h4 = hash_for(PgType::Array(Box::new(PgType::Custom("ltree".into()))));
    assert_ne!(h1, h2);
    assert_ne!(h3, h4);
    assert_ne!(h1, h3);

    // Iterative tag sanitization eliminates nested comment breakouts
    let mut s = bare_select("guest");
    s.tag = Some("a**//b/*c*/\nd\0e".into());
    let compiled = compile_select(&s);
    let comment = compiled.sql.rsplit_once("/* op:").unwrap().1;
    let tag_body = comment.strip_suffix(" */").unwrap();
    assert!(!tag_body.contains("*/") && !tag_body.contains("/*") && !tag_body.contains('\n'));
}

#[test]
fn ddl_expr_handles_complex_expressions_and_inf_ranges() {
    let complex_expr = bin(
        Expr::Not(Box::new(Expr::IsNull(Box::new(ucol("email"))))),
        BinOp::And,
        bin(
            Expr::IsNotNull(Box::new(ucol("backup_email"))),
            BinOp::And,
            bin(
                Expr::Between {
                    expr: Box::new(Expr::Extract {
                        field: ExtractField::Year,
                        source: Box::new(Expr::Cast {
                            expr: Box::new(ucol("created_at")),
                            pg_type: PgType::Date,
                        }),
                    }),
                    low: Box::new(p_i32(2020)),
                    high: Box::new(p_i32(2030)),
                    negated: false,
                },
                BinOp::And,
                bin(
                    Expr::Case {
                        whens: vec![(
                            Expr::IsBool {
                                expr: Box::new(ucol("active")),
                                expected: true,
                                negated: false,
                            },
                            func("lower", vec![ucol("code")]),
                        )],
                        else_expr: Some(Box::new(ucol("fallback_code"))),
                    },
                    BinOp::Eq,
                    Expr::Collate {
                        expr: Box::new(Expr::AtTimeZone {
                            expr: Box::new(ucol("ts")),
                            tz: Box::new(p_text("UTC")),
                        }),
                        collation: "C".into(),
                    },
                ),
            ),
        ),
    );
    let sql = compile_ddl_expr(&complex_expr).unwrap();
    assert!(
        sql.contains("email IS NULL")
            && sql.contains("backup_email IS NOT NULL")
            && sql.contains("lower(code)")
    );

    let any_sql = compile_ddl_expr(&Expr::EqAny {
        expr: Box::new(ucol("id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(1), Value::Int4(2)],
    })
    .unwrap();
    assert!(any_sql.contains("id") && any_sql.contains("ANY"));

    let ne_all_sql = compile_ddl_expr(&Expr::NeAll {
        expr: Box::new(ucol("id")),
        elem_type: PgType::Int4,
        values: vec![Value::Int4(3)],
    })
    .unwrap();
    assert!(ne_all_sql.contains("id") && ne_all_sql.contains("ALL"));
    assert_eq!(
        compile_ddl_expr(&Expr::Tuple(vec![ucol("a"), ucol("b")])).unwrap(),
        "(a, b)"
    );

    let ddl_param = |value, pg_type| compile_ddl_expr(&Expr::Param { value, pg_type }).unwrap();
    assert_eq!(
        ddl_param(
            Value::Range(
                RangeSubType::Date,
                PgRange {
                    empty: false,
                    lower: Some(Box::new(Value::DateDays(i32::MIN))),
                    upper: Some(Box::new(Value::DateDays(i32::MAX))),
                    lower_inc: true,
                    upper_inc: false,
                }
            ),
            PgType::Range(RangeSubType::Date)
        ),
        "'[-infinity,infinity)'::daterange"
    );
    assert_eq!(
        ddl_param(
            Value::Range(
                RangeSubType::Timestamptz,
                PgRange {
                    empty: false,
                    lower: Some(Box::new(Value::TimestamptzMicros(i64::MIN))),
                    upper: Some(Box::new(Value::TimestamptzMicros(i64::MAX))),
                    lower_inc: false,
                    upper_inc: true,
                }
            ),
            PgType::Range(RangeSubType::Timestamptz)
        ),
        "'(-infinity,infinity]'::tstzrange"
    );
    assert_eq!(
        ddl_param(
            Value::Interval {
                micros: i64::MAX,
                days: i32::MAX,
                months: i32::MAX,
            },
            PgType::Interval
        ),
        "'infinity'::interval"
    );
    assert_eq!(
        ddl_param(
            Value::Interval {
                micros: i64::MIN,
                days: i32::MIN,
                months: i32::MIN,
            },
            PgType::Interval
        ),
        "'-infinity'::interval"
    );
}

#[test]
fn join_extra_filter_qualify_dedup_merge_array_and_with_merge_and_lateral() {
    let mut s = bare_select("a");
    let mut jb = join_table(
        JoinKind::Cross,
        Some("public"),
        "b",
        None,
        JoinCondition::None,
    );
    jb.extra_filter = Some(bin(qcol("a", "x"), BinOp::Eq, qcol("b", "x")));
    let mut jc = join_table(
        JoinKind::Left,
        Some("public"),
        "c",
        None,
        JoinCondition::OnExpr(bin(
            bin(qcol("a", "id"), BinOp::Eq, qcol("c", "a_id")),
            BinOp::Or,
            bin(qcol("a", "id"), BinOp::Eq, qcol("c", "b_id")),
        )),
    );
    jc.extra_filter = Some(bin(qcol("c", "ok"), BinOp::Eq, p_bool(true)));
    s.joins = vec![jb, jc];
    let sql = compile_select(&s).sql;
    assert!(sql.contains("JOIN public.b ON a.x = b.x"));
    assert!(sql.contains("LEFT JOIN public.c ON (a.id = c.a_id OR a.id = c.b_id) AND c.ok = $1"));

    let mut merge_arr = merge_stmt(
        Some("public"),
        "item",
        MergeSource::Unnest {
            table: Some("item".into()),
            columns: vec!["id".into(), "tags".into()],
            column_types: vec![PgType::Int4, PgType::Array(Box::new(PgType::Text))],
            column_arrays: vec![
                vec![Value::Int4(1), Value::Int4(2)],
                vec![
                    Value::Array(PgType::Text, vec![Value::Text("a".into())]),
                    Value::Array(PgType::Text, vec![Value::Text("b".into())]),
                ],
            ],
            column_defaults: vec![],
        },
        &[("id", "id")],
        vec![merge_clause(
            MergeMatchKind::Matched,
            None,
            MergeAction::Update {
                sets: vec![src_col("tags")],
            },
        )],
    );
    merge_arr.target_filter = Some(bin(qcol("item", "active"), BinOp::Eq, p_bool(true)));
    merge_arr.returning = vec![MergeReturningItem::TargetCol("id".into())];
    let m_sql = compile_merge(&merge_arr).sql;
    assert!(m_sql.contains("VALUES") && m_sql.contains("t.active = "));

    let self_merge = MergeStmt {
        source: MergeSource::Table {
            schema: Some("public".into()),
            table: "item".into(),
            is_temp: false,
        },
        ..merge_arr.clone()
    };
    assert!(compile_merge(&self_merge).sql.contains("t.active = "));

    let with_merge = compile_with_ctes(&WithStmt {
        ctes: vec![cte_def(
            "seed",
            QueryAst::Select(Box::new(bare_select("item"))),
        )],
        main: QueryAst::Merge(Box::new(merge_arr)),
        tag: None,
    });
    assert!(
        with_merge.sql.contains("WITH seed AS")
            && with_merge.sql.contains("MERGE INTO public.item")
    );
}

#[test]
fn unary_minus_precedence_and_double_negation() {
    let neg = |e: Expr| Expr::UnaryMinus(Box::new(e));
    let exprs = [
        (neg(ucol("amount")), "-amount"),
        (neg(bin(ucol("a"), BinOp::Add, ucol("b"))), "-(a + b)"),
        (
            func("coalesce", vec![ucol("a"), neg(ucol("b"))]),
            "coalesce(a, -b)",
        ),
        (neg(neg(ucol("amount"))), "-(-amount)"),
    ];
    let mut stmt = bare_select("charge");
    stmt.items = exprs
        .iter()
        .map(|(expr, _)| SelectItem::Expr {
            expr: expr.clone(),
            alias: None,
        })
        .collect();
    let sql = compile_select(&stmt).sql;
    for (expr, expected) in &exprs {
        assert!(sql.contains(expected), "expected `{expected}` in {sql}");
        assert_eq!(compile_ddl_expr(expr).unwrap(), *expected);
    }
}
