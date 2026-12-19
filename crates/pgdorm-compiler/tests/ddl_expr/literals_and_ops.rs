//! Unqualified predicates, operators, escaping, rich PG literals, and DDL rejection tests.

use pgdorm_compiler::{compile_ddl_expr, compile_policy_expr, BinOp, Expr, SelectStmt, WindowSpec};
use pgdorm_ir::{IrError, PgNumeric, PgRange, PgType, RangeSubType, Value};

use crate::helpers::{col, empty_select, int8, text};

#[test]
fn compiles_unqualified_predicates_and_arithmetic() {
    let check = Expr::Binary {
        left: Box::new(col("job", "retries")),
        op: BinOp::Ge,
        right: Box::new(int8(0)),
    };
    assert_eq!(compile_ddl_expr(&check).unwrap(), r#"retries >= 0"#);

    let compound = Expr::Binary {
        left: Box::new(check),
        op: BinOp::And,
        right: Box::new(Expr::IsNull(Box::new(col("job", "deleted_at")))),
    };
    assert_eq!(
        compile_ddl_expr(&compound).unwrap(),
        r#"(retries >= 0) AND (deleted_at IS NULL)"#
    );

    let gen = Expr::Binary {
        left: Box::new(col("invoice", "subtotal")),
        op: BinOp::Add,
        right: Box::new(col("invoice", "tax")),
    };
    assert_eq!(compile_ddl_expr(&gen).unwrap(), r#"subtotal + tax"#);
}

#[test]
fn compiles_text_escaping_and_any_all_and_funcs() {
    let eq_str = Expr::Binary {
        left: Box::new(col("room", "label")),
        op: BinOp::Eq,
        right: Box::new(text("o'hare")),
    };
    assert_eq!(compile_ddl_expr(&eq_str).unwrap(), r#"label = 'o''hare'"#);

    let eq_any = Expr::EqAny {
        expr: Box::new(col("room", "status")),
        elem_type: PgType::Text,
        values: vec![
            Value::Text("open".to_string()),
            Value::Text("closed".to_string()),
        ],
    };
    assert_eq!(
        compile_ddl_expr(&eq_any).unwrap(),
        r#"status = ANY (ARRAY['open', 'closed']::TEXT[])"#
    );

    let lower = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: pgdorm_compiler::FuncName::parse("lower").unwrap(),
        args: vec![col("resident", "email")],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: None,
    }));
    assert_eq!(compile_ddl_expr(&lower).unwrap(), r#"lower(email)"#);
}

#[test]
fn compiles_rich_pg_literals() {
    let e_num = Expr::Param {
        value: Value::Numeric("12.50".parse::<PgNumeric>().unwrap()),
        pg_type: PgType::Numeric {
            precision: None,
            scale: None,
        },
    };
    assert_eq!(compile_ddl_expr(&e_num).unwrap(), "12.50");

    let e_date = Expr::Param {
        value: Value::DateDays(0),
        pg_type: PgType::Date,
    };
    assert_eq!(compile_ddl_expr(&e_date).unwrap(), "'2000-01-01'::date");

    let e_bytes = Expr::Param {
        value: Value::Bytea(vec![0xde, 0xad]),
        pg_type: PgType::Bytea,
    };
    assert_eq!(compile_ddl_expr(&e_bytes).unwrap(), r"'\xdead'::bytea");

    let e_inet = Expr::Param {
        value: Value::Inet {
            family: 2,
            bits: 24,
            addr: vec![10, 0, 0, 1],
        },
        pg_type: PgType::Inet,
    };
    assert_eq!(compile_ddl_expr(&e_inet).unwrap(), "'10.0.0.1/24'::inet");

    let e_range = Expr::Param {
        value: Value::Range(
            RangeSubType::Int4,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Int4(1))),
                upper: Some(Box::new(Value::Int4(10))),
                lower_inc: true,
                upper_inc: false,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Int4),
    };
    assert_eq!(compile_ddl_expr(&e_range).unwrap(), "'[1,10)'::int4range");

    let e_numrange = Expr::Param {
        value: Value::Range(
            RangeSubType::Numeric,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::Numeric("1.5".parse().unwrap()))),
                upper: Some(Box::new(Value::Numeric("9.25".parse().unwrap()))),
                lower_inc: true,
                upper_inc: false,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Numeric),
    };
    assert_eq!(
        compile_ddl_expr(&e_numrange).unwrap(),
        "'[1.5,9.25)'::numrange"
    );

    let e_tsrange = Expr::Param {
        value: Value::Range(
            RangeSubType::Timestamp,
            PgRange {
                empty: false,
                lower: Some(Box::new(Value::TimestampMicros(0))),
                upper: Some(Box::new(Value::TimestampMicros(86_400_000_000))),
                lower_inc: true,
                upper_inc: true,
            },
        ),
        pg_type: PgType::Range(RangeSubType::Timestamp),
    };
    assert_eq!(
        compile_ddl_expr(&e_tsrange).unwrap(),
        "'[2000-01-01 00:00:00,2000-01-02 00:00:00]'::tsrange"
    );
}

#[test]
fn compiles_pg_infinity_and_cidr_ddl_literals() {
    let cases: &[(Value, PgType, &str)] = &[
        (Value::DateDays(i32::MAX), PgType::Date, "'infinity'::date"),
        (Value::DateDays(i32::MIN), PgType::Date, "'-infinity'::date"),
        (
            Value::TimestampMicros(i64::MAX),
            PgType::Timestamp,
            "'infinity'::timestamp",
        ),
        (
            Value::TimestampMicros(i64::MIN),
            PgType::Timestamp,
            "'-infinity'::timestamp",
        ),
        (
            Value::TimestampMicros(0),
            PgType::Timestamp,
            "'2000-01-01 00:00:00'::timestamp",
        ),
        (
            Value::TimestamptzMicros(i64::MAX),
            PgType::Timestamptz,
            "'infinity'::timestamptz",
        ),
        (
            Value::TimestamptzMicros(i64::MIN),
            PgType::Timestamptz,
            "'-infinity'::timestamptz",
        ),
        (
            Value::TimestamptzMicros(0),
            PgType::Timestamptz,
            "'2000-01-01 00:00:00+00'::timestamptz",
        ),
        (
            Value::Cidr {
                family: 2,
                bits: 8,
                addr: vec![10, 0, 0, 0],
            },
            PgType::Cidr,
            "'10.0.0.0/8'::cidr",
        ),
        (
            Value::Cidr {
                family: 3,
                bits: 32,
                addr: std::net::Ipv6Addr::new(0x2001, 0x0db8, 0, 0, 0, 0, 0, 0)
                    .octets()
                    .to_vec(),
            },
            PgType::Cidr,
            "'2001:db8::/32'::cidr",
        ),
        (
            Value::Inet {
                family: 3,
                bits: 128,
                addr: std::net::Ipv6Addr::LOCALHOST.octets().to_vec(),
            },
            PgType::Inet,
            "'::1/128'::inet",
        ),
    ];
    for (value, pg_type, expected) in cases {
        let expr = Expr::Param {
            value: value.clone(),
            pg_type: pg_type.clone(),
        };
        assert_eq!(compile_ddl_expr(&expr).unwrap(), *expected);
    }

    let bad_cidr = Expr::Param {
        value: Value::Cidr {
            family: 9,
            bits: 8,
            addr: vec![1, 2, 3],
        },
        pg_type: PgType::Cidr,
    };
    assert!(matches!(
        compile_ddl_expr(&bad_cidr),
        Err(IrError::InvalidDdlExpression { .. })
    ));
}

#[test]
fn rejects_non_ddl_expressions() {
    let slot = Expr::ParamSlot {
        name: "x".to_string(),
        pg_type: PgType::Int8,
    };
    assert!(matches!(
        compile_ddl_expr(&slot),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let excl = Expr::Excluded("retries".to_string());
    assert!(matches!(
        compile_ddl_expr(&excl),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let nul = text("bad\0str");
    assert!(matches!(
        compile_ddl_expr(&nul),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let win = Expr::Func(Box::new(pgdorm_compiler::FuncExpr {
        name: pgdorm_compiler::FuncName::parse("row_number").unwrap(),
        args: vec![],
        distinct: false,
        order_by: vec![],
        within_group: vec![],
        filter: None,
        over: Some(WindowSpec {
            partition_by: vec![],
            order_by: vec![],
            frame: None,
        }),
    }));
    assert!(matches!(
        compile_ddl_expr(&win),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let sub = Expr::Exists {
        subquery: Box::new(SelectStmt {
            schema: None,
            table: "x".to_string(),
            table_alias: None,
            is_cte_ref: false,
            unnest_from: None,
            from_source: None,
            items: vec![],
            joins: vec![],
            filter: None,
            group_by: vec![],
            having: None,
            order_by: vec![],
            limit: None,
            offset: None,
            for_lock: None,
            tag: None,
        }),
        negated: false,
    };
    assert!(matches!(
        compile_ddl_expr(&sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let in_sub = Expr::InSubquery {
        expr: Box::new(col("page", "page_id")),
        subquery: Box::new(empty_select(Some("wiki"), "page_share")),
        negated: false,
    };
    assert!(matches!(
        compile_ddl_expr(&in_sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));

    let scalar_sub = Expr::ScalarSubquery(Box::new(empty_select(Some("wiki"), "member")));
    assert!(matches!(
        compile_ddl_expr(&scalar_sub),
        Err(IrError::InvalidDdlExpression { .. })
    ));
}

#[test]
fn compiles_like_escape_in_ddl_and_policy_expr() {
    let like_expr = Expr::LikeEscape {
        expr: Box::new(col("guest", "name")),
        pattern: Box::new(text("%100\\%%")),
        escape: Box::new(text("\\")),
        negated: false,
        case_insensitive: false,
    };
    assert_eq!(
        compile_ddl_expr(&like_expr).unwrap(),
        "name LIKE '%100\\%%' ESCAPE '\\'"
    );
    let not_ilike = Expr::LikeEscape {
        expr: Box::new(col("guest", "name")),
        pattern: Box::new(text("adm%")),
        escape: Box::new(text("\\")),
        negated: true,
        case_insensitive: true,
    };
    assert_eq!(
        compile_policy_expr(&not_ilike).unwrap(),
        "name NOT ILIKE 'adm%' ESCAPE '\\'"
    );
}
