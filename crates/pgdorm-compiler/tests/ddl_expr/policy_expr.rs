//! RLS policy expression golden snapshots and invalid-construct rejection tests.

use pgdorm_compiler::{compile_policy_expr, BinOp, Expr, SelectColumn, SelectItem};
use pgdorm_ir::{PgType, Value};

use crate::helpers::{call, col, empty_select, text};

#[test]
fn golden_policy_expr_correlated_exists_and_variants() {
    let member_setting = Expr::Cast {
        expr: Box::new(call(
            "current_setting",
            vec![
                text("app.member_id"),
                Expr::Param {
                    value: Value::Bool(false),
                    pg_type: PgType::Bool,
                },
            ],
        )),
        pg_type: PgType::Int4,
    };

    let mut share_sub = empty_select(Some("wiki"), "page_share");
    share_sub.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("wiki.page_share", "page_id")),
            op: BinOp::Eq,
            right: Box::new(col("wiki.page", "page_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Binary {
            left: Box::new(col("wiki.page_share", "member_id")),
            op: BinOp::Eq,
            right: Box::new(member_setting.clone()),
        }),
    });
    let exists_expr = Expr::Exists {
        subquery: Box::new(share_sub),
        negated: false,
    };
    assert_ddl_expr_snapshot!(
        "policy_correlated_exists",
        compile_policy_expr(&exists_expr).unwrap()
    );

    let mut ban_sub = empty_select(Some("wiki"), "page_ban");
    ban_sub.filter = Some(Expr::Binary {
        left: Box::new(col("page_ban", "page_id")),
        op: BinOp::Eq,
        right: Box::new(col("page", "page_id")),
    });
    let combined = Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("page", "owner_id")),
            op: BinOp::Eq,
            right: Box::new(member_setting.clone()),
        }),
        op: BinOp::Or,
        right: Box::new(Expr::Exists {
            subquery: Box::new(ban_sub),
            negated: true,
        }),
    };
    assert_ddl_expr_snapshot!(
        "policy_or_not_exists",
        compile_policy_expr(&combined).unwrap()
    );

    let mut in_sel = empty_select(Some("wiki"), "page_share");
    in_sel.items = vec![SelectItem::Column(SelectColumn {
        table: Some("wiki.page_share".to_owned()),
        name: "page_id".to_owned(),
    })];
    in_sel.filter = Some(Expr::EqAny {
        expr: Box::new(col("wiki.page_share", "role")),
        elem_type: PgType::Text,
        values: vec![
            Value::Text("editor".to_owned()),
            Value::Text("owner".to_owned()),
        ],
    });
    let in_sub = Expr::InSubquery {
        expr: Box::new(col("page", "page_id")),
        subquery: Box::new(in_sel),
        negated: false,
    };
    assert_ddl_expr_snapshot!(
        "policy_in_subquery_eq_any",
        compile_policy_expr(&in_sub).unwrap()
    );

    let mut scalar_sel = empty_select(Some("wiki"), "member");
    scalar_sel.items = vec![SelectItem::Column(SelectColumn {
        table: Some("member".to_owned()),
        name: "tenant_id".to_owned(),
    })];
    scalar_sel.filter = Some(Expr::Binary {
        left: Box::new(col("member", "member_id")),
        op: BinOp::Eq,
        right: Box::new(member_setting),
    });
    scalar_sel.limit = Some(1);
    let scalar_eq = Expr::Binary {
        left: Box::new(col("page", "tenant_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::ScalarSubquery(Box::new(scalar_sel))),
    };
    assert_ddl_expr_snapshot!(
        "policy_scalar_subquery",
        compile_policy_expr(&scalar_eq).unwrap()
    );

    let mut inner_team = empty_select(Some("wiki"), "team_member");
    inner_team.filter = Some(Expr::Binary {
        left: Box::new(col("team_member", "team_id")),
        op: BinOp::Eq,
        right: Box::new(col("team_page", "team_id")),
    });
    let mut outer_team = empty_select(Some("wiki"), "team_page");
    outer_team.filter = Some(Expr::Binary {
        left: Box::new(Expr::Binary {
            left: Box::new(col("team_page", "page_id")),
            op: BinOp::Eq,
            right: Box::new(col("page", "page_id")),
        }),
        op: BinOp::And,
        right: Box::new(Expr::Exists {
            subquery: Box::new(inner_team),
            negated: false,
        }),
    });
    let nested_exists = Expr::Exists {
        subquery: Box::new(outer_team),
        negated: false,
    };
    assert_ddl_expr_snapshot!(
        "policy_nested_exists",
        compile_policy_expr(&nested_exists).unwrap()
    );
}

#[test]
fn policy_expr_rejects_param_slots_and_invalid_subquery_constructs() {
    let top_slot = Expr::ParamSlot {
        name: "tenant".to_owned(),
        pg_type: PgType::Int8,
    };
    let err = compile_policy_expr(&top_slot).unwrap_err();
    assert!(
        err.to_string()
            .contains("parameter slots ($N) are not valid in RLS policy expressions"),
        "unexpected error: {err}"
    );

    let mut sub_with_slot = empty_select(Some("wiki"), "page_share");
    sub_with_slot.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "member_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::ParamSlot {
            name: "uid".to_owned(),
            pg_type: PgType::Int8,
        }),
    });
    let err_sub_slot = compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_slot),
        negated: false,
    })
    .unwrap_err();
    assert!(err_sub_slot
        .to_string()
        .contains("parameter slots ($N) are not valid in RLS policy expressions"));

    let mut sub_with_eq_any_slot = empty_select(Some("wiki"), "page_share");
    sub_with_eq_any_slot.filter = Some(Expr::EqAnySlot {
        expr: Box::new(col("page_share", "role")),
        name: "roles".to_owned(),
        elem_type: PgType::Text,
    });
    let err_eq_slot = compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_eq_any_slot),
        negated: false,
    })
    .unwrap_err();
    assert!(err_eq_slot
        .to_string()
        .contains("parameter slots ($N) are not valid in RLS policy expressions"));

    let mut sub_with_excluded = empty_select(Some("wiki"), "page_share");
    sub_with_excluded.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "page_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Excluded("page_id".to_owned())),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_excluded),
        negated: false,
    })
    .is_err());

    let mut sub_with_currval = empty_select(Some("wiki"), "page_share");
    sub_with_currval.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "page_id")),
        op: BinOp::Eq,
        right: Box::new(Expr::Currval {
            schema: Some("wiki".to_owned()),
            table: "page".to_owned(),
            column: "page_id".to_owned(),
        }),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_currval),
        negated: false,
    })
    .is_err());

    let mut sub_with_nul = empty_select(Some("wiki"), "page_share");
    sub_with_nul.filter = Some(Expr::Binary {
        left: Box::new(col("page_share", "role")),
        op: BinOp::Eq,
        right: Box::new(text("bad\0val")),
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_nul),
        negated: false,
    })
    .is_err());

    let mut sub_with_record = empty_select(Some("wiki"), "page_share");
    sub_with_record.filter = Some(Expr::EqAny {
        expr: Box::new(col("page_share", "role")),
        elem_type: PgType::Text,
        values: vec![Value::Record(vec![])],
    });
    assert!(compile_policy_expr(&Expr::Exists {
        subquery: Box::new(sub_with_record),
        negated: false,
    })
    .is_err());
}
