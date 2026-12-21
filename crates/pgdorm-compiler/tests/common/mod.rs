//! Shared AST and DDL builder helpers for `pgdorm-compiler` integration tests.
#![allow(dead_code)]

use pgdorm_compiler::{
    BinOp, CteDef, DdlColumn, DdlStmt, DeleteStmt, Expr, FromTable, FuncExpr, FuncName,
    InsertManyStmt, JoinClause, JoinCondition, JoinKind, JoinOrigin, MergeAction, MergeClause,
    MergeMatchKind, MergeSource, MergeStmt, MergeValue, OrderBy, QueryAst, ReturningItem,
    SelectColumn, SelectItem, SelectStmt, UnnestTable, UpdateStmt, UpdateValue,
};
use pgdorm_ir::{ColumnDef, PgType, TableDef, Value};

pub fn col(table: Option<&str>, name: &str) -> Expr {
    Expr::Column {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    }
}

pub fn qcol(table: &str, name: &str) -> Expr {
    col(Some(table), name)
}

pub fn ucol(name: &str) -> Expr {
    col(None, name)
}

pub fn p_i32(v: i32) -> Expr {
    Expr::Param {
        value: Value::Int4(v),
        pg_type: PgType::Int4,
    }
}

pub fn p_i64(v: i64) -> Expr {
    Expr::Param {
        value: Value::Int8(v),
        pg_type: PgType::Int8,
    }
}

pub fn p_bool(v: bool) -> Expr {
    Expr::Param {
        value: Value::Bool(v),
        pg_type: PgType::Bool,
    }
}

pub fn p_text(s: &str) -> Expr {
    Expr::Param {
        value: Value::Text(s.to_owned()),
        pg_type: PgType::Text,
    }
}

pub fn bin(left: Expr, op: BinOp, right: Expr) -> Expr {
    Expr::Binary {
        left: Box::new(left),
        op,
        right: Box::new(right),
    }
}

pub fn fn_name(s: &str) -> FuncName {
    match FuncName::parse(s) {
        Ok(name) => name,
        Err(err) => panic!("invalid test func name {s:?}: {err}"),
    }
}

pub fn func_expr(name: &str, args: Vec<Expr>) -> FuncExpr {
    FuncExpr {
        name: fn_name(name),
        args,
        distinct: false,
        order_by: Vec::new(),
        within_group: Vec::new(),
        filter: None,
        over: None,
    }
}

pub fn func(name: &str, args: Vec<Expr>) -> Expr {
    Expr::Func(Box::new(func_expr(name, args)))
}

pub fn order_col(table: Option<&str>, column: &str, descending: bool) -> OrderBy {
    OrderBy {
        table: table.map(str::to_owned),
        column: column.to_owned(),
        descending,
        nulls_first: false,
        nulls_last: false,
        expr: None,
    }
}

pub fn select_col(table: Option<&str>, name: &str) -> SelectItem {
    SelectItem::Column(SelectColumn {
        table: table.map(str::to_owned),
        name: name.to_owned(),
    })
}

pub fn base_select(schema: Option<&str>, table: &str, cols: &[&str]) -> SelectStmt {
    SelectStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: None,
        is_cte_ref: false,
        unnest_from: None,
        from_source: None,
        items: cols.iter().map(|c| select_col(Some(table), c)).collect(),
        joins: Vec::new(),
        filter: None,
        group_by: Vec::new(),
        having: None,
        order_by: Vec::new(),
        limit: None,
        offset: None,
        for_lock: None,
        tag: None,
    }
}

pub fn unnest_select(unnest: UnnestTable, cols: &[&str]) -> SelectStmt {
    let alias = unnest.alias.clone();
    let mut stmt = base_select(None, "", &[]);
    stmt.unnest_from = Some(unnest);
    stmt.items = cols.iter().map(|c| select_col(Some(&alias), c)).collect();
    stmt
}

pub fn join_table(
    kind: JoinKind,
    schema: Option<&str>,
    table: &str,
    alias: Option<&str>,
    condition: JoinCondition,
) -> JoinClause {
    JoinClause {
        kind,
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        alias: alias.map(str::to_owned),
        condition,
        extra_filter: None,
        lateral_subquery: None,
        unnest: None,
        origin: None,
    }
}

pub fn join_lateral(
    kind: JoinKind,
    alias: &str,
    subquery: QueryAst,
    origin: Option<JoinOrigin>,
) -> JoinClause {
    JoinClause {
        kind,
        schema: None,
        table: String::new(),
        alias: Some(alias.to_owned()),
        condition: JoinCondition::None,
        extra_filter: None,
        lateral_subquery: Some(Box::new(subquery)),
        unnest: None,
        origin,
    }
}

pub fn from_table(table: &str, alias: Option<&str>) -> FromTable {
    FromTable {
        schema: None,
        table: table.to_owned(),
        alias: alias.map(str::to_owned),
        is_cte_ref: false,
        unnest: None,
    }
}

pub fn cte_def(name: &str, base: QueryAst) -> CteDef {
    CteDef {
        name: name.to_owned(),
        columns: Vec::new(),
        recursive: false,
        materialized: None,
        base,
        recursive_step: None,
        search: None,
        cycle: None,
    }
}

pub fn src_col(name: &str) -> (String, MergeValue) {
    (name.to_owned(), MergeValue::SourceCol(name.to_owned()))
}

pub fn merge_clause(
    kind: MergeMatchKind,
    condition: Option<Expr>,
    action: MergeAction,
) -> MergeClause {
    MergeClause {
        kind,
        condition,
        action,
    }
}

pub fn merge_stmt(
    target_schema: Option<&str>,
    target_table: &str,
    source: MergeSource,
    on: &[(&str, &str)],
    clauses: Vec<MergeClause>,
) -> MergeStmt {
    MergeStmt {
        target_schema: target_schema.map(str::to_owned),
        target_table: target_table.to_owned(),
        source,
        on: on
            .iter()
            .map(|(l, r)| ((*l).to_owned(), (*r).to_owned()))
            .collect(),
        on_never: false,
        target_filter: None,
        clauses,
        returning: Vec::new(),
        tag: None,
    }
}

pub fn temp_merge_source(table: &str) -> MergeSource {
    MergeSource::Table {
        schema: None,
        table: table.to_owned(),
        is_temp: true,
    }
}

pub fn update_stmt(
    schema: Option<&str>,
    table: &str,
    sets: Vec<(String, UpdateValue)>,
    filter: Option<Expr>,
    returning: Vec<ReturningItem>,
) -> UpdateStmt {
    UpdateStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: None,
        sets,
        from: Vec::new(),
        filter,
        returning,
        tag: None,
        origin: None,
    }
}

pub fn delete_stmt(
    schema: Option<&str>,
    table: &str,
    filter: Option<Expr>,
    returning: Vec<ReturningItem>,
) -> DeleteStmt {
    DeleteStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        table_alias: None,
        using: Vec::new(),
        filter,
        returning,
        tag: None,
    }
}

pub fn insert_many_stmt(
    schema: Option<&str>,
    table: &str,
    columns: &[&str],
    column_types: Vec<PgType>,
    column_arrays: Vec<Vec<Value>>,
) -> InsertManyStmt {
    InsertManyStmt {
        schema: schema.map(str::to_owned),
        table: table.to_owned(),
        columns: columns.iter().map(|c| (*c).to_owned()).collect(),
        column_types,
        column_arrays,
        column_defaults: Vec::new(),
        on_conflict: None,
        returning: Vec::new(),
        tag: None,
    }
}

pub fn plain_col(name: &str, pg_type: PgType, primary_key: bool, identity: bool) -> ColumnDef {
    ColumnDef {
        name: name.to_owned(),
        pg_type,
        nullable: false,
        primary_key,
        unique: false,
        nulls_not_distinct: false,
        identity,
        is_discriminator: false,
        default_sql: None,
        generated: None,
        collation: None,
        comment: None,
    }
}

pub fn plain_table(schema: Option<&str>, name: &str, columns: Vec<ColumnDef>) -> TableDef {
    TableDef {
        schema: schema.map(str::to_owned),
        name: name.to_owned(),
        columns,
        pk_order: Vec::new(),
        foreign_keys: Vec::new(),
        unique_constraints: Vec::new(),
        indexes: Vec::new(),
        temporal_constraints: Vec::new(),
        excludes: Vec::new(),
        checks: Vec::new(),
        partition_by: None,
        external_partition: false,
        temp_mode: None,
        unlogged: false,
        comment: None,
    }
}

pub fn plain_create_table(
    schema: &str,
    name: &str,
    columns: Vec<DdlColumn>,
    pk_columns: &[&str],
) -> DdlStmt {
    DdlStmt::CreateTable {
        schema: schema.to_owned(),
        name: name.to_owned(),
        columns,
        primary_key_name: None,
        pk_columns: pk_columns.iter().map(|c| (*c).to_owned()).collect(),
        uniques: Vec::new(),
        temporals: Vec::new(),
        excludes: Vec::new(),
        fks: Vec::new(),
        checks: Vec::new(),
        partition_by: None,
        unlogged: false,
    }
}
